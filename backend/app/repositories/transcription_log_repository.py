import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Collection, Dict, Any, Iterable, List, Literal, NamedTuple, Optional, Set
from sqlalchemy import ColumnElement, Row, and_, func, null, or_, select, true, union_all, update
from sqlalchemy.orm import Session
from app.core.batch_state import IN_PROGRESS, BatchState
from app.core.task_status import UNFINISHED, TaskStatus
from app.database.models import BatchFile, BatchJob, TranscriptionLog
from app.utils.identifiers import coerce_uuid


class Current(NamedTuple):
    tasks: List[Row]
    batch_files: Dict[str, List[Row]]
    unseen_completed: int


class SingleTask(NamedTuple):
    task_uuid: uuid.UUID
    upload_filename: Optional[str]


class TranscriptionLogRepository:
    @staticmethod
    def _coerce_task_uuid(task_uuid) -> Optional[uuid.UUID]:
        return coerce_uuid(task_uuid)

    def insert_log(self, db: Session, initial_data: Dict[str, Any]) -> TranscriptionLog:
        """同 task_uuid 已存在時改為覆寫（upsert）。"""
        data = dict(initial_data)
        if "task_uuid" in data:
            coerced = self._coerce_task_uuid(data["task_uuid"])
            if coerced is not None:
                data["task_uuid"] = coerced

        existing = None
        if data.get("task_uuid") is not None:
            existing = db.query(TranscriptionLog).filter(
                TranscriptionLog.task_uuid == data["task_uuid"]).first()

        if existing:
            for key, value in data.items():
                setattr(existing, key, value)
            log = existing
        else:
            log = TranscriptionLog(**data)
            db.add(log)
        db.commit()
        db.refresh(log)
        return log

    def update_log(self, db: Session, task_uuid: uuid.UUID, update_data: Dict[str, Any]) -> Optional[TranscriptionLog]:
        log_to_update = self.get(db, task_uuid)
        if log_to_update:
            for key, value in update_data.items():
                setattr(log_to_update, key, value)
            db.commit()
            db.refresh(log_to_update)
            return log_to_update
        return None

    def start_log(self, db: Session, task_uuid, fields: Dict[str, Any], *,
                  started_at: datetime, new_record: Optional[Dict[str, Any]]) -> bool:
        first_start = func.coalesce(TranscriptionLog.started_at, started_at)
        if self.update_log_unless_cancelled(db, task_uuid, {**fields, "started_at": first_start}):
            return True
        if new_record is None or self.current_status(db, task_uuid) is not None:
            return False
        self.insert_log(db, {"task_uuid": task_uuid, "started_at": started_at, **new_record, **fields})
        return True

    def withdraw_queued(self, db: Session, task_uuid) -> bool:
        db.query(TranscriptionLog).filter(
            TranscriptionLog.task_uuid == self._coerce_task_uuid(task_uuid),
            TranscriptionLog.status == TaskStatus.QUEUED,
        ).delete(synchronize_session=False)
        db.commit()
        return self.current_status(db, task_uuid) is None

    def unfinished_single_tasks(self, db: Session) -> List[SingleTask]:
        return self._single_tasks(db, TranscriptionLog.status.in_(UNFINISHED))

    def overdue_single_tasks(self, db: Session, max_age_hours: int) -> List[SingleTask]:
        return self._single_tasks(db, TranscriptionLog.status == TaskStatus.PROCESSING,
                                  TranscriptionLog.began_at < datetime.now() - timedelta(hours=max_age_hours))

    def cancelled_single_tasks(self, db: Session, uploads: Iterable[str]) -> List[SingleTask]:
        return self._single_tasks(db, TranscriptionLog.status == TaskStatus.CANCELLED,
                                  TranscriptionLog.upload_filename.in_(uploads))

    def recorded_uploads(self, db: Session, filenames: Collection[str]) -> Set[str]:
        name = TranscriptionLog.upload_filename
        return set(db.scalars(select(name).where(name.in_(filenames))))

    def unfinished_with_models(self, db: Session) -> List[Row]:
        log = TranscriptionLog
        return list(db.execute(select(log.task_uuid, log.upload_filename, log.provider, log.model_used)
                               .where(log.is_batch.isnot(True), log.status.in_(UNFINISHED))))

    @staticmethod
    def _single_tasks(db: Session, *conditions: ColumnElement[bool]) -> List[SingleTask]:
        rows = (
            db.query(TranscriptionLog.task_uuid, TranscriptionLog.upload_filename)
            .filter(TranscriptionLog.is_batch.isnot(True), *conditions)
            .order_by(TranscriptionLog.request_timestamp)
            .all()
        )
        return [SingleTask(row.task_uuid, row.upload_filename) for row in rows]

    def lock(self, db: Session, task_uuids: Collection[uuid.UUID]) -> Dict[uuid.UUID, Optional[str]]:
        """先鎖再讀：不改任何值的 UPDATE，SQLite 從這裡拿到寫入鎖，Postgres 鎖住這幾列，都到交易結束為止。"""
        log = TranscriptionLog
        locked = db.execute(
            update(log).where(log.task_uuid.in_(task_uuids)).values(status=log.status)
            .returning(log.task_uuid, log.audio_filename).execution_options(synchronize_session=False))
        return {row.task_uuid: row.audio_filename for row in locked}

    def forget_audio(self, db: Session, task_uuids: Collection[uuid.UUID]) -> None:
        db.execute(update(TranscriptionLog).where(TranscriptionLog.task_uuid.in_(task_uuids))
                   .values(audio_filename=None).execution_options(synchronize_session=False))

    def audio_names_in_use(self, db: Session) -> Set[str]:
        return self._audio_names(db, TranscriptionLog.status.in_(UNFINISHED),
                                 BatchJob.status.is_distinct_from(BatchState.RETRIEVED))

    def audio_names_of(self, db: Session, task_uuid: uuid.UUID) -> Set[str]:
        return self._audio_names(db, TranscriptionLog.task_uuid == task_uuid)

    @staticmethod
    def _audio_names(db: Session, *conditions: ColumnElement[bool]) -> Set[str]:
        """上傳檔的檔名，和保留音檔的主檔名（任務 id）：Celery 重派的任務從保留音檔轉錄。
        v0.1.0 送出的批次，上傳檔只記在 ``batch_files.file_path``。
        """
        log, job, file = TranscriptionLog, BatchJob, BatchFile
        rows = db.execute(
            select(log.upload_filename, file.file_path, log.task_uuid)
            .outerjoin(file, file.task_uuid == log.task_uuid)
            .outerjoin(job, job.batch_id == log.batch_id)
            .where(*conditions))
        return {Path(str(name)).name for row in rows for name in row if name}

    def current(self, db: Session) -> Current:
        log, job, file = TranscriptionLog, BatchJob, BatchFile
        counted = (select(func.count().label("unseen_completed"))
                   .where(log.needs_attention.is_(True), log.status == TaskStatus.COMPLETED).subquery())
        recorded = (log.error_code, log.error_message, log.provider, log.model_used, log.request_timestamp,
                    log.completed_at)
        batch_files = (
            select(job.batch_id.label("batch_in_progress"), file.seq, file.request_index, file.task_uuid,
                   file.file_uid, file.batch_id, file.original_filename,
                   func.coalesce(log.status, file.status).label("status"), *recorded)
            .select_from(job)
            .outerjoin(file, file.batch_id == job.batch_id)
            .outerjoin(log, log.task_uuid == file.task_uuid)
            .where(job.status.in_(IN_PROGRESS)))
        tasks = (
            select(null(), null(), null(), log.task_uuid, log.file_uid, log.batch_id, log.original_filename,
                   log.status, *recorded)
            .where(or_(and_(log.is_batch.isnot(True), log.status.in_(UNFINISHED)),
                       and_(log.needs_attention.is_(True), log.status == TaskStatus.FAILED))))
        listed = union_all(batch_files, tasks).subquery()
        rows = db.execute(
            select(counted, listed)
            .select_from(counted.outerjoin(listed, true()))
            .order_by(listed.c.seq, listed.c.request_timestamp)).all()

        now = Current(tasks=[], batch_files={}, unseen_completed=rows[0].unseen_completed)
        for row in rows:
            group = (now.tasks if row.batch_in_progress is None
                     else now.batch_files.setdefault(row.batch_in_progress, []))
            if row.task_uuid is not None:
                group.append(row)
        return now

    def latest_single_task(self, db: Session, file_uid: str) -> Optional[uuid.UUID]:
        return (
            db.query(TranscriptionLog.task_uuid)
            .filter(TranscriptionLog.file_uid == file_uid, TranscriptionLog.is_batch.isnot(True))
            .order_by(TranscriptionLog.request_timestamp.desc())
            .limit(1)
            .scalar()
        )

    def cancel(self, db: Session, task_uuid) -> List[Row]:
        return self._cancel(db, TranscriptionLog.task_uuid == self._coerce_task_uuid(task_uuid),
                            TranscriptionLog.status.in_(UNFINISHED))

    def cancel_queued(self, db: Session) -> List[Row]:
        return self._cancel(db, TranscriptionLog.status == TaskStatus.QUEUED)

    @staticmethod
    def _cancel(db: Session, *conditions: ColumnElement[bool]) -> List[Row]:
        log = TranscriptionLog
        cancelled = db.execute(
            update(log)
            .where(log.is_batch.isnot(True), *conditions)
            .values(status=TaskStatus.CANCELLED, error_message="使用者取消任務", completed_at=datetime.now())
            .returning(log.task_uuid, log.file_uid, log.upload_filename, log.provider, log.model_used,
                       log.started_at)
            .execution_options(synchronize_session=False)).all()
        db.commit()
        return list(cancelled)

    @staticmethod
    def finished_fields(status: Literal[TaskStatus.COMPLETED, TaskStatus.FAILED]) -> Dict[str, Any]:
        return {"status": status, "needs_attention": True, "completed_at": datetime.now()}

    def mark_seen(self, db: Session) -> int:
        seen = db.query(TranscriptionLog).filter(
            TranscriptionLog.needs_attention.is_(True), TranscriptionLog.status == TaskStatus.COMPLETED,
        ).update({TranscriptionLog.needs_attention: False}, synchronize_session=False)
        db.commit()
        return seen

    def dismiss_failed(self, db: Session, task_uuid) -> bool:
        dismissed = db.query(TranscriptionLog).filter(
            TranscriptionLog.task_uuid == self._coerce_task_uuid(task_uuid),
            TranscriptionLog.status == TaskStatus.FAILED,
        ).update({TranscriptionLog.needs_attention: False}, synchronize_session=False)
        db.commit()
        return bool(dismissed)

    def get(self, db: Session, task_uuid) -> Optional[TranscriptionLog]:
        uuid_val = self._coerce_task_uuid(task_uuid)
        if uuid_val is None:
            return None
        return db.query(TranscriptionLog).filter(
            TranscriptionLog.task_uuid == uuid_val).first()

    def current_status(self, db: Session, task_uuid) -> Optional[str]:
        """直接查欄位，不經過 session 裡已經載入的物件：別的 session（例如取消端點）改了狀態，
        已經載入的物件不會自己更新。
        """
        uuid_val = self._coerce_task_uuid(task_uuid)
        if uuid_val is None:
            return None
        return db.query(TranscriptionLog.status).filter(
            TranscriptionLog.task_uuid == uuid_val).scalar()

    def update_log_unless_cancelled(
        self, db: Session, task_uuid, update_data: Dict[str, Any], *, commit: bool = True
    ) -> bool:
        uuid_val = self._coerce_task_uuid(task_uuid)
        if uuid_val is None:
            return False
        updated = (
            db.query(TranscriptionLog)
            .filter(
                TranscriptionLog.task_uuid == uuid_val,
                TranscriptionLog.status.is_distinct_from(TaskStatus.CANCELLED),
            )
            .update(update_data, synchronize_session=False)
        )
        if updated and commit:
            db.commit()
        return bool(updated)
