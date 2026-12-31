from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import and_, exists, or_
from sqlalchemy.orm import Session

from app.core.batch_state import ALLOWED_FROM, IN_PROGRESS, BatchState
from app.core.task_status import UNFINISHED, TaskStatus
from app.database.models import BatchFile, BatchJob, TranscriptionLog
from app.utils.identifiers import coerce_uuid


class BatchJobRepository:
    def create_job(self, db: Session, job: BatchJob, files: Sequence[BatchFile]) -> None:
        job.status = BatchState.UPLOADING
        db.add(job)
        db.flush()
        db.add_all(files)
        db.commit()

    def update_job(self, db: Session, batch_id: str, update_data: Dict[str, Any], *,
                   commit: bool = True) -> Optional[BatchJob]:
        """狀態改用 :meth:`move`。"""
        job = db.query(BatchJob).filter(BatchJob.batch_id == batch_id).first()
        if job:
            for key, value in update_data.items():
                setattr(job, key, value)
            if commit:
                db.commit()
                db.refresh(job)
            return job
        return None

    def move(self, db: Session, batch_id: str, to: BatchState, *,
             only_from: Optional[Iterable[BatchState]] = None, commit: bool = True) -> bool:
        allowed = ALLOWED_FROM[to]
        if only_from is not None:
            allowed = allowed & frozenset(only_from)
        moved = (
            db.query(BatchJob)
            .filter(BatchJob.batch_id == batch_id, BatchJob.status.in_(allowed))
            .update({BatchJob.status: to}, synchronize_session=False)
        )
        if commit:
            db.commit()
        return bool(moved)

    def touch(self, db: Session, batch_id: str) -> None:
        db.query(BatchJob).filter(
            BatchJob.batch_id == batch_id, BatchJob.status.in_(IN_PROGRESS),
        ).update({BatchJob.updated_at: datetime.now()}, synchronize_session=False)
        db.commit()

    def batch_ids_in(self, db: Session, state: BatchState) -> List[str]:
        return [batch_id for (batch_id,) in
                db.query(BatchJob.batch_id).filter(BatchJob.status == state).all()]

    def get_job(self, db: Session, batch_id: str) -> Optional[BatchJob]:
        return db.query(BatchJob).filter(BatchJob.batch_id == batch_id).first()

    def jobs_of(self, db: Session, batch_ids: Sequence[str]) -> List[BatchJob]:
        if not batch_ids:
            return []
        return db.query(BatchJob).filter(BatchJob.batch_id.in_(batch_ids)).order_by(BatchJob.created_at).all()

    def files(self, db: Session, batch_id: str) -> List[BatchFile]:
        return self.files_of(db, [batch_id]).get(batch_id, [])

    def files_of(self, db: Session, batch_ids: Sequence[str]) -> Dict[str, List[BatchFile]]:
        if not batch_ids:
            return {}
        rows = (
            db.query(BatchFile)
            .filter(BatchFile.batch_id.in_(batch_ids))
            .order_by(BatchFile.batch_id, BatchFile.seq)
            .all()
        )
        grouped: Dict[str, List[BatchFile]] = defaultdict(list)
        for row in rows:
            grouped[row.batch_id].append(row)
        return dict(grouped)

    def update_file(self, db: Session, task_uuid, update_data: Dict[str, Any], *,
                    commit: bool = True) -> bool:
        uuid_val = coerce_uuid(task_uuid)
        if uuid_val is None:
            return False
        updated = (
            db.query(BatchFile)
            .filter(BatchFile.task_uuid == uuid_val)
            .update(update_data, synchronize_session=False)
        )
        if commit:
            db.commit()
        return bool(updated)

    def unfinished_uploads_in_ended_batches(self, db: Session) -> List[BatchFile]:
        """只找沒送出的檔案。供應商那邊有批次的 FAILED 還能按「恢復」，先留給它。"""
        return (
            db.query(BatchFile)
            .join(BatchJob, BatchJob.batch_id == BatchFile.batch_id)
            .join(TranscriptionLog, TranscriptionLog.task_uuid == BatchFile.task_uuid)
            .filter(
                BatchFile.request_index.is_(None),
                TranscriptionLog.status.in_(UNFINISHED),
                or_(
                    BatchJob.status.in_((BatchState.COMPLETED, BatchState.RETRIEVED)),
                    and_(BatchJob.status == BatchState.FAILED, BatchJob.gemini_job_name.is_(None)),
                ),
            )
            .all()
        )

    def get_active_tasks(self, db: Session) -> List[BatchJob]:
        cutoff = datetime.now() - timedelta(hours=24)
        has_result = exists().where(BatchFile.batch_id == BatchJob.batch_id,
                                    BatchFile.status == TaskStatus.COMPLETED)
        return (
            db.query(BatchJob)
            .filter(
                or_(
                    BatchJob.status.in_(IN_PROGRESS | {BatchState.COMPLETED}),
                    and_(BatchJob.status == BatchState.FAILED, BatchJob.updated_at >= cutoff),
                    and_(
                        BatchJob.status == BatchState.RETRIEVED,
                        BatchJob.updated_at >= cutoff,
                        has_result,
                    ),
                )
            )
            .order_by(BatchJob.created_at.desc())
            .all()
        )

    def archive_old_completed(self, db: Session) -> int:
        cutoff = datetime.now() - timedelta(hours=24)
        count = db.query(BatchJob).filter(
            BatchJob.status == BatchState.COMPLETED,
            BatchJob.updated_at < cutoff,
        ).update({BatchJob.status: BatchState.RETRIEVED}, synchronize_session=False)
        db.commit()
        return count

    def mark_as_retrieved(self, db: Session, batch_id: str) -> bool:
        return self.move(db, batch_id, BatchState.RETRIEVED)
