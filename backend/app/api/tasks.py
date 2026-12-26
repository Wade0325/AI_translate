"""用一般的請求送出檔案、問現在的狀況、取消（#428，規格 #422 的決定 26～31）。

哪些檔案在排隊、在轉，只有伺服器一份答案：任務紀錄。換頁、重新整理、換一個瀏覽器，問到的都一樣。畫面每秒問一次
（:func:`current`），成功的那一行不印在主控台（:mod:`app.utils.logger`）。欄位的名稱沿用狀態廣播的，狀態文字也和
廣播的相同。

和轉錄用的 WebSocket（:mod:`app.api.transcription`、:mod:`app.api.batch`）並存：送出與取消走同一份程式，畫面都搬過來
之後才拿掉那邊。
"""

from datetime import datetime
from functools import partial
from typing import Optional, Sequence, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import Row
from sqlalchemy.orm import Session

from app.api import batch
from app.api.transcription import (
    QUEUED_TEXT,
    REATTACHED_TEXT,
    SUBMISSION_FAILED,
    SUBMISSION_FAILED_TEXT,
    log_refusal,
    submit_task,
)
from app.core.error_codes import describe
from app.core.task_status import TaskStatus
from app.database.models import BatchJob, TranscriptionLog
from app.database.session import get_db, traceback_without_db_details
from app.provider.registry import UnsupportedModelError
from app.repositories.batch_job_repository import BatchJobRepository
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.schemas.schemas import (
    BatchRequest,
    CancelledTask,
    CancelledTasks,
    CurrentBatch,
    CurrentBatchFile,
    CurrentTask,
    CurrentTasks,
    DismissedTask,
    RejectedFile,
    SeenTasks,
    SubmittedBatch,
    SubmittedTask,
    TaskRequest,
)
from app.services.api_keys import PlaintextApiKeyError
from app.tasks import batch_core
from app.tasks.lifecycle import failed_status
from app.tasks.transcribe_core import cancel_queued_tasks, cancel_task
from app.utils.identifiers import coerce_uuid
from app.utils.logger import setup_logger
from app.utils.paths import MissingUploadError, UnsafeUploadFilenameError
from app.websocket.manager import manager

logger = setup_logger(__name__)

router = APIRouter()

log_repo = TranscriptionLogRepository()
batch_repo = BatchJobRepository()


@router.post("", response_model=SubmittedTask)
def submit(request: TaskRequest):
    """送出一個已經上傳的檔案和它的設定，拿回任務。

    沒有送出時不留下紀錄與上傳檔，回應是經 WebSocket 送出時收到的那一則：請求被拒絕時 400、給拒絕的原因，非預期的
    錯誤 500、給固定的訊息，原因只記在 log。
    """
    task_uuid = str(uuid4())
    try:
        submit_task(request, request.file_uid, task_uuid)
    except (UnsafeUploadFilenameError, MissingUploadError, UnsupportedModelError, PlaintextApiKeyError) as e:
        log_refusal(request.file_uid, e)
        return _not_submitted(400, str(e), **describe(e).fields())
    except Exception as e:
        logger.error(f"提交轉錄任務失敗 (file_uid: {request.file_uid}):\n{traceback_without_db_details(e)}")
        return _not_submitted(500, SUBMISSION_FAILED_TEXT, **SUBMISSION_FAILED.fields())
    return SubmittedTask(task_uuid=task_uuid, file_uid=request.file_uid)


@router.post("/batches", response_model=SubmittedBatch)
async def submit_batch(request: BatchRequest):
    """送出一個批次：幾個已經上傳的檔案和它們的設定。

    被拒絕的檔案（例如上傳檔已經不在）不送出，原因寫在 ``rejected``，其餘照常。一個都沒有送出時和 :func:`submit`
    一樣是 400，另外附上 ``rejected``；非預期的錯誤是 500。

    這個行程收到了哪些批次（:class:`~app.api.batch.Submissions`）只能在 event loop 裡讀寫，所以是 ``async``，驗證與
    派送由它放進執行緒。
    """
    try:
        dispatched = await batch.submissions.submit(
            request.batch_id, partial(batch.submit_batch, request, request.batch_id))
    except Exception as e:
        logger.error(f"提交批次失敗 (batch_id: {request.batch_id}):\n{traceback_without_db_details(e)}")
        return _not_submitted(500, SUBMISSION_FAILED_TEXT, **SUBMISSION_FAILED.fields())
    rejected = [RejectedFile(**message) for message in dispatched.rejected]
    if dispatched.run_id is None:
        return _not_submitted(400, rejected[0].status_text, error_code=rejected[0].error_code,
                              error_message=rejected[0].error_message,
                              rejected=[file.model_dump() for file in rejected])
    return SubmittedBatch(batch_id=request.batch_id, rejected=rejected)


def _not_submitted(status_code: int, reason: str, **fields) -> JSONResponse:
    """沒有送出的回應：原因（``detail``），以及和失敗的狀態廣播同名的錯誤碼與細節。"""
    return JSONResponse(status_code=status_code, content={"detail": reason, **fields})


@router.get("", response_model=CurrentTasks)
def current(db: Session = Depends(get_db)):
    """現在的狀況：還沒結束的任務、還沒處理的失敗、還在進行的批次，以及轉好了還沒看過的有幾個。"""
    now = log_repo.current(db)
    return CurrentTasks(
        processing=[_task(row) for row in now.tasks if row.status == TaskStatus.PROCESSING],
        queued=[_task(row) for row in now.tasks if row.status == TaskStatus.QUEUED],
        failed=[_task(row) for row in now.tasks if row.status == TaskStatus.FAILED],
        batches=[_batch(job, now.batch_files[cast(str, job.batch_id)])
                 for job in batch_repo.jobs_of(db, list(now.batch_files))],
        unseen_completed=now.unseen_completed,
    )


@router.post("/seen", response_model=SeenTasks)
def seen(db: Session = Depends(get_db)):
    """使用者看到了「已完成」的清單：轉好的都記成看過。"""
    return SeenTasks(seen=log_repo.mark_seen(db))


@router.post("/cancel-queued", response_model=CancelledTasks)
def cancel_queued():
    """取消全部排隊中的，正在轉錄的不停（:func:`~app.tasks.transcribe_core.cancel_queued_tasks`）。"""
    return CancelledTasks(cancelled=cancel_queued_tasks())


@router.post("/{task_uuid}/cancel", response_model=CancelledTask, response_model_exclude_none=True)
def cancel(task_uuid: str, db: Session = Depends(get_db)):
    """取消一個排隊中或轉錄中的任務（:func:`~app.tasks.transcribe_core.cancel_task`）。已經轉好或失敗時來不及了；
    批次整批一起送給供應商，裡面的檔案不能單獨取消。"""
    if cast(Optional[bool], _found(db, task_uuid).is_batch):
        raise HTTPException(status_code=409, detail="批次裡的檔案不能單獨取消")
    cancelled = cancel_task(task_uuid) or log_repo.current_status(db, task_uuid) == TaskStatus.CANCELLED
    return CancelledTask(task_uuid=str(coerce_uuid(task_uuid)), cancelled=cancelled,
                         reason=None if cancelled else "finished")


@router.post("/{task_uuid}/dismiss", response_model=DismissedTask)
def dismiss(task_uuid: str, db: Session = Depends(get_db)):
    """移除一個失敗：從還沒處理的失敗裡拿掉，紀錄照樣留著。"""
    if not log_repo.dismiss_failed(db, task_uuid):
        _found(db, task_uuid)
        raise HTTPException(status_code=409, detail="只有失敗的任務可以移除")
    return DismissedTask(task_uuid=str(coerce_uuid(task_uuid)))


def _found(db: Session, task_uuid: str) -> TranscriptionLog:
    """這個任務的紀錄；沒有時回 404。"""
    log = log_repo.get(db, task_uuid)
    if log is None:
        raise HTTPException(status_code=404, detail="找不到這個任務")
    return log


def _task(row: Row) -> CurrentTask:
    return CurrentTask(
        task_uuid=str(row.task_uuid), file_uid=row.file_uid, batch_id=row.batch_id, **_status(row),
        original_filename=row.original_filename, provider=row.provider, model_used=row.model_used,
        request_timestamp=row.request_timestamp, completed_at=row.completed_at)


def _status(row: Row) -> dict:
    """這個任務現在的狀態，文字和它的狀態廣播相同。

    在哪一組看任務紀錄，失敗的原因也是；處理中的文字與提示在最近的一則狀態廣播裡，還沒有（剛開始，或 API 重新啟動過）
    時和接回任務時送的那一則相同。
    """
    if row.status == TaskStatus.QUEUED:
        return {"status_code": row.status, "status_text": QUEUED_TEXT}
    if row.status == TaskStatus.FAILED:
        return failed_status(row.error_code, row.error_message)
    latest = manager.latest.of(str(row.task_uuid)) or {"status_text": REATTACHED_TEXT}
    return {"status_code": row.status, "status_text": latest["status_text"],
            "progress_notice": latest.get("progress_notice")}


def _batch(job: BatchJob, files: Sequence[Row]) -> CurrentBatch:
    """還在進行的一個批次。文字是批次層級最近的一則狀態廣播，還沒有時和接回批次時送的那一則相同。"""
    batch_id = cast(str, job.batch_id)
    alive = batch_core.watched(job)
    latest = manager.latest.of(batch_id) or (
        {"status_code": TaskStatus.BATCH_SUBMITTED, "status_text": batch.SUBMITTED_TEXT}
        if cast(Optional[str], job.gemini_job_name)
        else {"status_code": TaskStatus.PROCESSING, "status_text": batch.REATTACHED_TEXT})
    return CurrentBatch(
        batch_id=batch_id, status_code=latest["status_code"], status_text=latest["status_text"],
        is_alive=alive, recoverable=batch_core.recoverable(job, files, alive=alive),
        created_at=cast(Optional[datetime], job.created_at),
        files=[CurrentBatchFile(task_uuid=str(file.task_uuid), file_uid=file.file_uid,
                                original_filename=file.original_filename, status_code=file.status)
               for file in files])
