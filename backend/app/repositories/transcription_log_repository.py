import uuid
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional, Tuple
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.core.error_codes import ErrorCode
from app.core.task_status import UNFINISHED, TaskStatus
from app.database.models import TranscriptionLog
from app.utils.identifiers import coerce_uuid


class TranscriptionLogRepository:
    """
    用於處理 transcription_logs 資料表資料庫操作的 Repository。
    """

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

    def update_log_if_unfinished(
        self, db: Session, task_uuid, update_data: Dict[str, Any]
    ) -> bool:
        """僅當任務還沒結束（排隊中或處理中）時更新，回傳是否有更新。

        已經結束的紀錄不再改寫：例如取消端點已經記成 CANCELLED，任務之後才跑完，
        不能把它蓋回 COMPLETED。
        """
        uuid_val = self._coerce_task_uuid(task_uuid)
        if uuid_val is None:
            return False
        updated = (
            db.query(TranscriptionLog)
            .filter(
                TranscriptionLog.task_uuid == uuid_val,
                TranscriptionLog.status.in_(UNFINISHED),
            )
            .update(update_data, synchronize_session=False)
        )
        if updated:
            db.commit()
        return bool(updated)

    def mark_cancelled_if_unfinished(self, db: Session, task_uuid) -> bool:
        """僅當任務還沒結束（排隊中或處理中）時標記為 CANCELLED，回傳是否有更新。

        供取消端點使用：被 revoke/terminate 掉的任務不會再回報狀態，
        由端點直接補寫；條件式更新避免與剛完成的任務競爭時覆寫結果。
        """
        return self.update_log_if_unfinished(db, task_uuid, {
            "status": TaskStatus.CANCELLED,
            "error_message": "使用者取消任務",
            "completed_at": datetime.now(),
        })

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
                    TranscriptionLog.status: TaskStatus.FAILED,
                    TranscriptionLog.error_code: ErrorCode.INTERRUPTED,
                    TranscriptionLog.error_message: detail,
                    TranscriptionLog.completed_at: datetime.now(),
                },
                synchronize_session=False,
            )
        )
        if updated:
            db.commit()
        return updated
