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
    """
    用於查詢歷史紀錄的 Repository。
    整合 TranscriptionLog 與 BatchJob 的資料。
    """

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
        """
        分頁查詢 TranscriptionLog，支援篩選。
        回傳 (結果列表, 總筆數)。
        """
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
        """根據 task_uuid 查詢單筆紀錄。"""
        uuid_val = coerce_uuid(task_uuid)
        if uuid_val is None:
            return None
        return db.query(TranscriptionLog).filter(
            TranscriptionLog.task_uuid == uuid_val
        ).first()

    def delete_log(self, db: Session, task_uuid) -> bool:
        """刪除單筆紀錄。"""
        uuid_val = coerce_uuid(task_uuid)
        if uuid_val is None:
            return False
        log = db.query(TranscriptionLog).filter(
            TranscriptionLog.task_uuid == uuid_val
        ).first()
        if log:
            db.delete(log)
            db.commit()
            return True
        return False

    def get_active_single_tasks(
        self,
        db: Session,
        recent_hours: int = 6,
    ) -> List[TranscriptionLog]:
        """
        取得單檔轉錄的「活躍」紀錄，供 Task 頁面顯示：
          - 還沒結束：排隊中與處理中（不限時間）
          - 已完成 / 失敗：結束的時間在 recent_hours 內；#426 之前的失敗沒有記結束的時間，照紀錄的時間

        排除屬於批次的任務 (is_batch=True)，避免與 BatchJob 區段重複。
        以送出的時間倒序排列。
        """
        # 時間都由應用層的 datetime.now() 寫入（本地時間，見 models.py），cutoff 需用本地時間對齊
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
        """取得任務的 LRC 內容；若 log 無資料則從 batch_jobs.results_json 回退。

        只有 #115 之前批次裡的任務會走到回退：之後的任務完成時都存了 LRC，#116 之後的批次也不再寫
        results_json。
        """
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
                # 回寫的是整列 UPDATE：Postgres 附上的那一列有原始檔名與轉錄結果
                logger.warning(f"回寫 lrc_content 失敗 ({task_uuid_str}): {without_db_details(e)}")

        return lrc

    def get_usage(self, db: Session, days: int = 180) -> dict:
        """彙總最近 days 天內的每日與各模型用量，供 Billing 頁與轉錄頁的費用估算使用。

        任務算在開始轉錄的那一天；沒有記下開始時間的舊任務，紀錄是開始時才寫的，照紀錄的時間。

        token 與費用加總每個記了用量的任務，不只完成的：失敗與取消的任務，供應商已經回應的部分
        照樣收費（見 :mod:`app.tasks.lifecycle`）。檔案數只算完成的。沒有完成、也沒記到用量的任務
        （例如開始前就取消、還在處理中）不算，不會多出全是 0 的一天或一個模型；費用由 token 數算出，
        沒有 token 就沒有費用。
        """
        # 兩個時間都由應用層的 datetime.now() 寫入（本地時間；Docker 模式見 docker-compose 的 TZ），
        # 因此窗口計算與 func.date() 分桶都必須用本地時間，不能用 utcnow()。
        since = datetime.now() - timedelta(days=days)
        started_at = func.coalesce(TranscriptionLog.started_at, TranscriptionLog.request_timestamp)
        day = func.date(started_at)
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
            .filter(started_at >= since)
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
            .filter(started_at >= since)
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
        """取得統計總覽。還在排隊的不算進總數，開始轉錄才算。"""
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
        # 成功率只看已經有成敗的任務：處理中與已取消的不算進分母（#18）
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
