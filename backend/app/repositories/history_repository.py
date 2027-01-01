import json
from typing import Optional, List, Tuple
from datetime import datetime, timedelta

from sqlalchemy import case, func, or_, desc
from sqlalchemy.orm import Session

from app.core.task_status import UNFINISHED, TaskStatus
from app.database.models import TranscriptionLog, BatchJob
from app.database.session import without_db_details
from app.utils.identifiers import coerce_uuid
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


class HistoryRepository:
    def get_logs_paginated(
        self,
        db: Session,
        page: int = 1,
        page_size: int = 20,
        status: Optional[str] = None,
        is_batch: Optional[bool] = None,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        keyword: Optional[str] = None,
    ) -> Tuple[List[TranscriptionLog], int]:
        query = db.query(TranscriptionLog)

        if status:
            query = query.filter(TranscriptionLog.status == status)
        if is_batch is not None:
            query = query.filter(TranscriptionLog.is_batch == is_batch)
        if start_date:
            query = query.filter(TranscriptionLog.request_timestamp >= start_date)
        if end_date:
            query = query.filter(TranscriptionLog.request_timestamp <= end_date)
        if keyword:
            query = query.filter(
                or_(
                    TranscriptionLog.original_filename.ilike(f"%{keyword}%"),
                    TranscriptionLog.model_used.ilike(f"%{keyword}%"),
                )
            )

        total = query.count()
        results = (
            query.order_by(desc(TranscriptionLog.request_timestamp))
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return results, total

    def get_log_by_uuid(self, db: Session, task_uuid) -> Optional[TranscriptionLog]:
        uuid_val = coerce_uuid(task_uuid)
        if uuid_val is None:
            return None
        return db.query(TranscriptionLog).filter(
            TranscriptionLog.task_uuid == uuid_val
        ).first()

    def delete_log(self, db: Session, task_uuid, *, commit: bool = True) -> bool:
        uuid_val = coerce_uuid(task_uuid)
        if uuid_val is None:
            return False
        log = db.query(TranscriptionLog).filter(
            TranscriptionLog.task_uuid == uuid_val
        ).first()
        if log:
            db.delete(log)
            if commit:
                db.commit()
            return True
        return False

    def get_active_single_tasks(
        self,
        db: Session,
        recent_hours: int = 6,
    ) -> List[TranscriptionLog]:
        cutoff = datetime.now() - timedelta(hours=recent_hours)
        ended_at = func.coalesce(TranscriptionLog.completed_at, TranscriptionLog.request_timestamp)
        return (
            db.query(TranscriptionLog)
            .filter(TranscriptionLog.is_batch.is_(False))
            .filter(
                or_(
                    TranscriptionLog.status.in_(UNFINISHED),
                    (TranscriptionLog.status.in_([TaskStatus.COMPLETED, TaskStatus.FAILED]))
                    & (ended_at >= cutoff),
                )
            )
            .order_by(desc(TranscriptionLog.request_timestamp))
            .all()
        )

    def resolve_lrc_content(
        self,
        db: Session,
        log: TranscriptionLog,
        *,
        backfill: bool = True,
    ) -> Optional[str]:
        stored = getattr(log, "lrc_content", None)
        if stored and str(stored).strip():
            return str(stored).strip()

        if not log.batch_id:
            return None

        job = db.query(BatchJob).filter(BatchJob.batch_id == log.batch_id).first()
        if not job or not job.results_json:
            return None

        try:
            results = json.loads(job.results_json)
            file_log_uuids = json.loads(job.file_log_uuids_json or "{}")
        except json.JSONDecodeError as e:
            logger.warning(f"解析批次 {log.batch_id} 結果 JSON 失敗: {e}")
            return None

        task_uuid_str = str(log.task_uuid)
        file_uid = None
        for candidate_file_uid, candidate_task_uuid in file_log_uuids.items():
            if str(candidate_task_uuid) == task_uuid_str:
                file_uid = candidate_file_uid
                break

        if not file_uid:
            return None

        result = results.get(file_uid) or {}
        transcripts = result.get("transcripts") or {}
        lrc = (transcripts.get("lrc") or "").strip()
        if not lrc:
            return None

        if backfill and not stored:
            try:
                log.lrc_content = lrc
                db.commit()
                db.refresh(log)
            except Exception as e:
                db.rollback()
                logger.warning(f"回寫 lrc_content 失敗 ({task_uuid_str}): {without_db_details(e)}")

        return lrc

    def get_usage(self, db: Session, days: int = 180) -> dict:
        """失敗與取消的任務，供應商已經回應的部分照樣收費。"""
        since = datetime.now() - timedelta(days=days)
        day = func.date(TranscriptionLog.began_at)
        completed = TranscriptionLog.status == TaskStatus.COMPLETED
        completed_or_with_usage = or_(completed, TranscriptionLog.total_tokens > 0)
        files = func.sum(case((completed, 1), else_=0))

        daily_rows = (
            db.query(
                day.label("date"),
                func.sum(TranscriptionLog.total_tokens),
                func.sum(TranscriptionLog.cost),
                files,
            )
            .filter(completed_or_with_usage)
            .filter(TranscriptionLog.began_at >= since)
            .group_by(day)
            .order_by(day)
            .all()
        )

        model_rows = (
            db.query(
                TranscriptionLog.model_used,
                func.sum(TranscriptionLog.total_tokens),
                func.sum(TranscriptionLog.cost),
                files,
            )
            .filter(completed_or_with_usage)
            .filter(TranscriptionLog.began_at >= since)
            .group_by(TranscriptionLog.model_used)
            .order_by(desc(func.sum(TranscriptionLog.total_tokens)))
            .all()
        )

        return {
            "daily": [
                {
                    "date": str(row[0]),
                    "tokens": int(row[1] or 0),
                    "cost": round(float(row[2] or 0.0), 6),
                    "files": row[3],
                }
                for row in daily_rows
            ],
            "by_model": [
                {
                    "model": row[0] or "unknown",
                    "tokens": int(row[1] or 0),
                    "cost": round(float(row[2] or 0.0), 6),
                    "files": row[3],
                }
                for row in model_rows
            ],
        }

    def get_stats(self, db: Session) -> dict:
        total = db.query(func.count(TranscriptionLog.task_uuid)).filter(
            TranscriptionLog.status.is_distinct_from(TaskStatus.QUEUED)
        ).scalar() or 0
        completed = db.query(func.count(TranscriptionLog.task_uuid)).filter(
            TranscriptionLog.status == TaskStatus.COMPLETED
        ).scalar() or 0
        failed = db.query(func.count(TranscriptionLog.task_uuid)).filter(
            TranscriptionLog.status == TaskStatus.FAILED
        ).scalar() or 0
        total_cost = db.query(func.sum(TranscriptionLog.cost)).scalar() or 0.0
        total_tokens = db.query(func.sum(TranscriptionLog.total_tokens)).scalar() or 0
        total_duration = db.query(func.sum(TranscriptionLog.audio_duration_seconds)).scalar() or 0.0
        avg_processing_time = db.query(func.avg(TranscriptionLog.processing_time_seconds)).filter(
            TranscriptionLog.status == TaskStatus.COMPLETED
        ).scalar() or 0.0
        finished = completed + failed

        return {
            "total_tasks": total,
            "completed_tasks": completed,
            "failed_tasks": failed,
            "success_rate": round(completed / finished * 100, 1) if finished > 0 else 0,
            "total_cost": round(total_cost, 6),
            "total_tokens": total_tokens,
            "total_audio_duration_seconds": round(total_duration, 1),
            "avg_processing_time_seconds": round(avg_processing_time, 1),
        }
