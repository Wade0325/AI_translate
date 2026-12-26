import uuid
from datetime import datetime, timedelta
from typing import Dict, Any, List, Literal, NamedTuple, Optional, Tuple
from sqlalchemy import ColumnElement, Row, and_, func, null, or_, select, true, union_all, update
from sqlalchemy.orm import Session
from app.core.batch_state import IN_PROGRESS
from app.core.error_codes import ErrorCode
from app.core.task_status import UNFINISHED, TaskStatus
from app.database.models import BatchFile, BatchJob, TranscriptionLog
from app.utils.identifiers import coerce_uuid


class Current(NamedTuple):
    """現在的狀況（:meth:`TranscriptionLogRepository.current`），都是同一刻的。"""

    tasks: List[Row]
    """還沒結束的單檔任務，以及還沒處理的失敗（批次的檔案也在內），照送出的先後。"""
    batch_files: Dict[str, List[Row]]
    """還在進行的每個批次，以及它的每個檔案，照在批次裡的順序。舊版留下的批次讀不出檔案時是空的。"""
    unseen_completed: int
    """轉好了還沒看過的有幾個，批次的檔案也算。"""


class TranscriptionLogRepository:
    """讀寫任務紀錄（``transcription_logs``）。現在的狀況（:meth:`current`）另外讀批次的兩張表（``batch_jobs``、
    ``batch_files``）：任務與批次要是同一刻的。"""

    @staticmethod
    def _coerce_task_uuid(task_uuid) -> Optional[uuid.UUID]:
        return coerce_uuid(task_uuid)

    def insert_log(self, db: Session, initial_data: Dict[str, Any]) -> TranscriptionLog:
        """建立轉錄日誌；同 task_uuid 已存在時改為覆寫（upsert）。

        任務開始轉錄走 :meth:`start_log`，Docker 模式重派時也由它改原本的那一筆。會在這裡碰到已經有紀錄的，只剩 #426
        之前就排進 Docker 佇列的任務：送出時沒有寫紀錄，開始過一次、取消之後又重派；單純 insert 會撞主鍵。
        """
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
        """
        根據 ID 更新一筆現有的轉錄日誌。

        :param db: SQLAlchemy Session.
        :param task_uuid: 要更新的日誌的 UUID。
        :param update_data: 包含要更新欄位和值的字典。
        :return: 更新後的 TranscriptionLog ORM 物件，如果找不到則返回 None。
        """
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
        """任務開始轉錄：紀錄改成 ``fields``，回傳任務能不能開始。已經取消的不改，回 False。

        還沒有紀錄的任務這時新增一筆，``new_record`` 是它其他的欄位；送出時就寫過紀錄的給 None，紀錄不在就是被刪掉了，
        回 False。其他狀態照改：Docker 模式重派時，同一個任務會再開始一次，``started_at`` 留著第一次的。
        """
        first_start = func.coalesce(TranscriptionLog.started_at, started_at)
        if self.update_log_unless_cancelled(db, task_uuid, {**fields, "started_at": first_start}):
            return True
        if new_record is None or self.current_status(db, task_uuid) is not None:
            return False
        self.insert_log(db, {"task_uuid": task_uuid, "started_at": started_at, **new_record, **fields})
        return True

    def withdraw_queued(self, db: Session, task_uuid) -> bool:
        """收掉一筆還在排隊的紀錄，回傳這個任務現在是不是沒有紀錄了。已經開始或結束的不動，回 False。"""
        db.query(TranscriptionLog).filter(
            TranscriptionLog.task_uuid == self._coerce_task_uuid(task_uuid),
            TranscriptionLog.status == TaskStatus.QUEUED,
        ).delete(synchronize_session=False)
        db.commit()
        return self.current_status(db, task_uuid) is None

    def unfinished_single_tasks(self, db: Session) -> List[Tuple[uuid.UUID, Optional[str]]]:
        """還沒結束（排隊中或處理中）的單檔任務，照送出的先後：任務 id 與上傳檔的檔名（#426 之前的任務沒有
        記，是 None）。批次有自己的 recover 機制，不在此列。"""
        rows = (
            db.query(TranscriptionLog.task_uuid, TranscriptionLog.upload_filename)
            .filter(
                TranscriptionLog.is_batch.isnot(True),
                TranscriptionLog.status.in_(UNFINISHED),
            )
            .order_by(TranscriptionLog.request_timestamp)
            .all()
        )
        return [(row.task_uuid, row.upload_filename) for row in rows]

    def current(self, db: Session) -> Current:
        """現在的狀況：還沒結束的單檔任務、還沒處理的失敗、還在進行的批次裡的每個檔案，以及轉好了還沒看過的有幾個。

        同一句 SQL 讀，剛結束的任務才不會兩邊都有、或兩邊都沒有。畫面每秒問一次：只讀用得到的欄位，不碰轉錄結果與
        提示詞這些大的。
        """
        log, job, file = TranscriptionLog, BatchJob, BatchFile
        counted = (select(func.count().label("unseen_completed"))
                   .where(log.unseen.is_(True), log.status == TaskStatus.COMPLETED).subquery())
        recorded = (log.error_code, log.error_message, log.provider, log.model_used, log.request_timestamp,
                    log.completed_at)
        # 批次開始之後、輪到檔案之前，檔案還沒有任務紀錄：狀態看它在批次裡的列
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
                       and_(log.unseen.is_(True), log.status == TaskStatus.FAILED))))
        listed = union_all(batch_files, tasks).subquery()
        rows = db.execute(
            select(counted, listed)
            # 什麼都沒有時照樣有一列，只有數字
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
        """這個檔案最近一次送出的單檔任務；沒有送出過時是 None。"""
        return (
            db.query(TranscriptionLog.task_uuid)
            .filter(TranscriptionLog.file_uid == file_uid, TranscriptionLog.is_batch.isnot(True))
            .order_by(TranscriptionLog.request_timestamp.desc())
            .limit(1)
            .scalar()
        )

    def cancel(self, db: Session, task_uuid) -> List[Row]:
        """這個單檔任務還沒結束（排隊中或處理中）時記成已取消，回傳它，停下它要用的欄位都在；已經結束的不動，回空的。

        判斷與改寫是同一句 SQL：任務同時記下結果時只有一邊成，先記下完成或失敗的就來不及取消了。
        """
        return self._cancel(db, TranscriptionLog.task_uuid == self._coerce_task_uuid(task_uuid),
                            TranscriptionLog.status.in_(UNFINISHED))

    def cancel_queued(self, db: Session) -> List[Row]:
        """還在排隊的單檔任務都記成已取消，回傳它們（和 :meth:`cancel` 一樣）。

        同一句 SQL 一次記完：一個一個記的話，前面的剛好轉完時，還沒記到的那一個會開始。
        """
        return self._cancel(db, TranscriptionLog.status == TaskStatus.QUEUED)

    @staticmethod
    def _cancel(db: Session, *conditions: ColumnElement[bool]) -> List[Row]:
        log = TranscriptionLog
        cancelled = db.execute(
            update(log)
            .where(log.is_batch.isnot(True), *conditions)
            .values(status=TaskStatus.CANCELLED, error_message="使用者取消任務", completed_at=datetime.now())
            # 沒有開始轉錄的時間（started_at）的，取消時還在排隊
            .returning(log.task_uuid, log.file_uid, log.upload_filename, log.provider, log.model_used,
                       log.started_at)
            .execution_options(synchronize_session=False)).all()
        db.commit()
        return list(cancelled)

    @staticmethod
    def finished_fields(status: Literal[TaskStatus.COMPLETED, TaskStatus.FAILED]) -> Dict[str, Any]:
        """任務完成或失敗時一起寫的欄位：狀態、結束的時間，以及還沒看過（失敗的是還沒處理）。

        記下完成或失敗的地方都從這裡拿：少了 ``unseen``，那個任務不會出現在現在的狀況裡（:meth:`current`）。取消的不必看過，
        不用這個。
        """
        return {"status": status, "unseen": True, "completed_at": datetime.now()}

    def mark_seen(self, db: Session) -> int:
        """轉好了還沒看過的都記成看過，回傳有幾個。"""
        seen = db.query(TranscriptionLog).filter(
            TranscriptionLog.unseen.is_(True), TranscriptionLog.status == TaskStatus.COMPLETED,
        ).update({TranscriptionLog.unseen: False}, synchronize_session=False)
        db.commit()
        return seen

    def dismiss_failed(self, db: Session, task_uuid) -> bool:
        """移除一個失敗：記成處理過了，紀錄照樣留著。已經處理過的照樣回 True，不是失敗的（或沒有紀錄）回 False。"""
        dismissed = db.query(TranscriptionLog).filter(
            TranscriptionLog.task_uuid == self._coerce_task_uuid(task_uuid),
            TranscriptionLog.status == TaskStatus.FAILED,
        ).update({TranscriptionLog.unseen: False}, synchronize_session=False)
        db.commit()
        return bool(dismissed)

    def get(self, db: Session, task_uuid) -> Optional[TranscriptionLog]:
        uuid_val = self._coerce_task_uuid(task_uuid)
        if uuid_val is None:
            return None
        return db.query(TranscriptionLog).filter(
            TranscriptionLog.task_uuid == uuid_val).first()

    def current_status(self, db: Session, task_uuid) -> Optional[str]:
        """這筆紀錄在資料庫裡現在的狀態；沒有紀錄時回 None。

        直接查欄位，不經過 session 裡已經載入的物件：別的 session（例如取消端點）
        改了狀態，已經載入的物件不會自己更新。
        """
        uuid_val = self._coerce_task_uuid(task_uuid)
        if uuid_val is None:
            return None
        return db.query(TranscriptionLog.status).filter(
            TranscriptionLog.task_uuid == uuid_val).scalar()

    def update_log_unless_cancelled(
        self, db: Session, task_uuid, update_data: Dict[str, Any], *, commit: bool = True
    ) -> bool:
        """紀錄不是已取消時更新，回傳是否有更新（沒有紀錄或已取消時回 False）。

        任務記下結果用：使用者取消之後（取消端點已經記成 CANCELLED），任務才跑完或失敗，
        不能把取消蓋掉；其他狀態照實改寫，例如啟動清掃把還在跑的任務當成中斷、記成
        FAILED，任務之後跑完就記成完成。

        ``commit=False`` 時只寫進目前的交易，由呼叫端連同其他寫入一起提交。
        """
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

    def mark_stale_processing_failed(self, db: Session, max_age_hours: int) -> int:
        """把開始轉錄超過 max_age_hours、還卡在 PROCESSING 的單檔紀錄標記為 FAILED，回傳筆數。

        worker 行程中途被終止（斷電、手動砍掉）不會回來更新狀態，這類紀錄
        會永遠顯示「處理中」。還在排隊的不動：Docker 模式的佇列在 Redis，輪到時照樣轉錄。
        批次有自己的 recover 機制，不在此處理。
        """
        cutoff = datetime.now() - timedelta(hours=max_age_hours)
        detail = f"超過 {max_age_hours} 小時仍在處理中，轉錄途中程式可能關閉或重新啟動了"
        updated = (
            db.query(TranscriptionLog)
            .filter(
                TranscriptionLog.is_batch.isnot(True),
                TranscriptionLog.status == TaskStatus.PROCESSING,
                TranscriptionLog.began_at < cutoff,
            )
            .update(
                {
                    **self.finished_fields(TaskStatus.FAILED),
                    "error_code": ErrorCode.INTERRUPTED,
                    "error_message": detail,
                },
                synchronize_session=False,
            )
        )
        if updated:
            db.commit()
        return updated
