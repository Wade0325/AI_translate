from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import Callable, Optional, cast

from fastapi import (
    APIRouter,
    WebSocket,
    WebSocketDisconnect,
    Depends,
    HTTPException,
)
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from app.celery.models import BatchTranscriptionTaskParams, BatchFileItemParams
from app.api.transcription import SUBMISSION_FAILED, SUBMISSION_FAILED_TEXT, TASK_GONE
from app.runtime import run_mode
from app.core.batch_state import IN_PROGRESS, BatchState
from app.core.config import get_settings
from app.core.error_codes import ErrorCode, Failure, describe
from app.core.task_status import TaskStatus
from app.database.models import BatchFile, BatchJob
from app.database.session import SessionLocal, get_db, traceback_without_db_details
from app.provider.registry import UnsupportedModelError, check_request
from app.repositories.batch_job_repository import BatchJobRepository
from app.repositories.model_manager_repository import stored_prompt_template
from app.services import audio_store
from app.services.api_keys import PlaintextApiKeyError, refuse_plaintext_api_keys, resolve_api_key
from app.tasks import batch_core
from app.tasks.lifecycle import ended_status
from app.utils.logger import setup_logger
from app.utils.paths import MissingUploadError, UnsafeUploadFilenameError, existing_upload_path
from app.websocket.manager import manager
from app.schemas.schemas import (
    WebSocketBatchRequest,
    RecoverBatchRequest,
    RecoverFileResult,
    RecoverBatchResponse,
    BatchTaskFile,
    BatchTaskResponse,
)

logger = setup_logger(__name__)

router = APIRouter()

settings = get_settings()
TEMP_UPLOADS_DIR = settings.temp_uploads_path
TEMP_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

batch_repo = BatchJobRepository()


SUBMITTING_TEXT = "提交中"

QUEUED_TEXT = "排隊中"

REATTACHED_TEXT = "處理中"

NOT_SUBMITTED = Failure(
    ErrorCode.SUBMIT_FAILED,
    "伺服器上沒有這個批次，批次沒有送出：可能是送出時連線就中斷了，或應用程式關閉了")


@router.get("/tasks", response_model=list[BatchTaskResponse])
def get_batch_tasks(db: Session = Depends(get_db)):
    """取得所有活躍的批次（Task 頁面用），自動歸檔超過 24 小時的已完成批次。

    每個批次附上任務頁要不要給「恢復」（:func:`~app.tasks.batch_core.recoverable`）。
    """
    archived = batch_repo.archive_old_completed(db)
    if archived > 0:
        logger.info(f"自動歸檔 {archived} 個超過 24 小時的已完成批次")

    jobs = batch_repo.get_active_tasks(db)
    files_of = batch_repo.files_of(db, [job.batch_id for job in jobs])
    results = []
    for job in jobs:
        rows = files_of.get(job.batch_id, [])
        files = [BatchTaskFile(file_uid=row.file_uid, original_filename=row.original_filename)
                 for row in rows]

        elapsed = None
        if job.created_at:
            elapsed = (datetime.now() - job.created_at).total_seconds()

        is_alive = batch_core.watched(job)

        results.append(BatchTaskResponse(
            batch_id=job.batch_id,
            status=job.status,
            file_count=job.file_count or len(files),
            is_alive=is_alive,
            created_at=job.created_at.isoformat() if job.created_at else None,
            elapsed_seconds=elapsed,
            files=files,
            session_id=job.session_id or job.batch_id,
            recoverable=batch_core.recoverable(job, rows, alive=is_alive),
        ))
    return results


@router.post("/{batch_id}/dismiss")
def dismiss_batch_task(batch_id: str, db: Session = Depends(get_db)):
    """用戶手動忽略/歸檔一個批次。"""
    success = batch_repo.mark_as_retrieved(db, batch_id)
    if not success:
        raise HTTPException(status_code=404, detail="找不到這個批次")
    return {"success": True}


@router.post("/{batch_id}/recover", response_model=RecoverBatchResponse)
def recover_batch(batch_id: str, body: RecoverBatchRequest, db: Session = Depends(get_db)):
    """
    恢復指定批次的結果。

    - 批次已經結束：回傳完成的檔案的結果，從任務紀錄與片段讀出
    - 其他情況：派送復原入口接手批次（batches.get 只能在 worker 中運行），接著輪詢到批次結束
    """
    job = batch_repo.get_job(db, batch_id)
    if not job:
        raise HTTPException(status_code=404, detail="找不到這個批次")

    completed = batch_core.completed_results(db, job)
    if completed is not None:
        logger.info(f"恢復批次 {batch_id}: 從 DB 讀取完成的結果 (status={job.status})")
        file_results = [RecoverFileResult(
            file_uid=row.file_uid,
            original_filename=row.original_filename,
            status=TaskStatus.COMPLETED,
            result=result,
        ) for row, result in completed]
        batch_repo.mark_as_retrieved(db, batch_id)
        return RecoverBatchResponse(batch_id=batch_id, files=file_results)

    refusal = batch_core.recovery_refusal(db, job)
    if refusal is not None:
        raise HTTPException(status_code=400, detail=refusal)

    try:
        api_key = resolve_api_key(db, "Google", body.api_keys)
    except PlaintextApiKeyError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail="需要 Gemini 的 API 金鑰才能查詢批次的結果，請先到 Settings 設定",
        )

    logger.info(f"恢復批次 {batch_id}: 派送背景任務從 Gemini 取得結果 (當前狀態={job.status})")
    batch_core.start_recovery(db, batch_id, api_key)

    return RecoverBatchResponse(batch_id=batch_id, files=[])


@dataclass(frozen=True)
class Dispatched:
    run_id: Optional[str]
    rejected: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Submission:
    run_id: Optional[str] = None


class Submissions:
    """只在 event loop 裡讀寫，不必上鎖。"""

    LIMIT = 256

    def __init__(self) -> None:
        self._submissions: OrderedDict[str, Submission] = OrderedDict()

    def submitting(self, batch_id: str) -> None:
        self._remember(batch_id, Submission())

    def dispatched(self, batch_id: str, run_id: Optional[str]) -> None:
        if run_id is None:
            self._submissions.pop(batch_id, None)
        else:
            self._remember(batch_id, Submission(run_id))

    async def submit(self, batch_id: str, start: Callable[[], Dispatched]) -> Dispatched:
        self.submitting(batch_id)
        run_id = None
        try:
            dispatched = await run_in_threadpool(start)
            run_id = dispatched.run_id
            return dispatched
        finally:
            self.dispatched(batch_id, run_id)

    def get(self, batch_id: str) -> Optional[Submission]:
        return self._submissions.get(batch_id)

    def _remember(self, batch_id: str, submission: Submission) -> None:
        self._submissions[batch_id] = submission
        self._submissions.move_to_end(batch_id)
        while len(self._submissions) > self.LIMIT:
            self._submissions.popitem(last=False)


submissions = Submissions()


def start_batch_task_sync(payload_str: str, batch_id: str) -> Dispatched:
    return submit_batch(WebSocketBatchRequest.model_validate_json(payload_str), batch_id)


def submit_batch(request_data: WebSocketBatchRequest, batch_id: str) -> Dispatched:
    try:
        return _submit_batch(request_data, batch_id)
    except BaseException:
        for f in request_data.files:
            audio_store.discard_upload(f.filename, TEMP_UPLOADS_DIR)
        raise


def _submit_batch(request_data: WebSocketBatchRequest, batch_id: str) -> Dispatched:
    try:
        refuse_plaintext_api_keys(request_data.api_keys)
        all_prompts = "".join(p or "" for p in (
            request_data.prompt, *(f.prompt for f in request_data.files)))
        provider, _ = check_request(request_data.provider, request_data.model,
                                    prompt=all_prompts, batch=True)
    except (PlaintextApiKeyError, UnsupportedModelError) as e:
        logger.warning(f"批次 {batch_id} 被拒: {e}")
        for f in request_data.files:
            audio_store.discard_upload(f.filename, TEMP_UPLOADS_DIR)
        return Dispatched(None, [{
            "client_id": batch_id,
            "file_uid": f.file_uid,
            "status_code": TaskStatus.FAILED,
            "status_text": str(e),
            **describe(e).fields(),
        } for f in request_data.files])

    file_items = []
    rejected = []
    for f in request_data.files:
        try:
            temp_file_path = existing_upload_path(f.filename, TEMP_UPLOADS_DIR)
        except (UnsafeUploadFilenameError, MissingUploadError) as e:
            if isinstance(e, UnsafeUploadFilenameError):
                logger.warning(f"批次拒絕不合法的上傳檔名 (file_uid: {f.file_uid}): {f.filename!r}")
            else:
                logger.error(f"批次的檔案不存在 (file_uid: {f.file_uid}): {f.filename!r}")
            rejected.append({
                "client_id": batch_id,
                "file_uid": f.file_uid,
                "status_code": TaskStatus.FAILED,
                "status_text": str(e),
                **describe(e).fields(),
            })
            continue

        file_items.append(BatchFileItemParams(
            file_path=str(temp_file_path),
            original_filename=f.original_filename,
            file_uid=f.file_uid,
            source_lang=f.source_lang,
            target_lang=f.target_lang,
            prompt=f.prompt,
            speaker_count=f.speaker_count,
            recorded_at=f.recorded_at,
            file_modified_at=f.file_modified_at,
        ))

    if not file_items:
        logger.error(f"批次 {batch_id} 沒有有效的檔案，不派送")
        return Dispatched(None, rejected)

    with SessionLocal() as db:
        api_key = resolve_api_key(db, provider, request_data.api_keys)
        prompt_template = stored_prompt_template(db, provider)

    task_params = BatchTranscriptionTaskParams(
        files=file_items,
        provider=provider,
        model=request_data.model,
        api_keys=api_key,
        source_lang=request_data.source_lang,
        target_lang=request_data.target_lang,
        prompt=request_data.prompt,
        prompt_template=prompt_template,
        speaker_count=request_data.speaker_count,
        client_id=batch_id,
        batch_id=batch_id,
        session_id=request_data.session_id or batch_id,
    )

    run_id = run_mode.get().submit_batch(task_params.model_dump())
    logger.info(f"已為 batch_id: {batch_id} 啟動批次轉錄任務 ({len(file_items)} 個檔案)。")
    return Dispatched(run_id, rejected)


@router.websocket("/ws/{batch_id}", name="WebSocket Batch Transcription")
async def batch_websocket_endpoint(
    websocket: WebSocket,
    batch_id: str,
):
    await manager.connect(websocket, batch_id)
    try:
        payload_str = await websocket.receive_text()

        try:
            dispatched = await submissions.submit(
                batch_id, partial(start_batch_task_sync, payload_str=payload_str, batch_id=batch_id))
        except Exception as e:
            logger.error(f"提交批次失敗 (batch_id: {batch_id}):\n"
                         f"{traceback_without_db_details(e)}")
            await manager.send_personal_message(_batch_status(
                batch_id, TaskStatus.FAILED, SUBMISSION_FAILED_TEXT, failure=SUBMISSION_FAILED),
                batch_id)
            await manager.close(batch_id, websocket, code=1011)
            return
        for message in dispatched.rejected:
            await manager.send_personal_message(message, batch_id)

        while True:
            await websocket.receive_text()

    except WebSocketDisconnect:
        logger.info(f"批次 WebSocket 連線由客戶端關閉: {batch_id}")
        manager.disconnect(batch_id, websocket)
    except Exception as e:
        logger.error(f"批次 WebSocket 端點發生錯誤 (batch_id: {batch_id}):\n"
                     f"{traceback_without_db_details(e)}")
        await manager.close(batch_id, websocket)


@router.websocket("/ws/{batch_id}/reattach", name="WebSocket Reattach Batch")
async def batch_reattach_endpoint(websocket: WebSocket, batch_id: str):
    """連線先登記、再查狀態：查完之後才宣告的進度、檔案的結束與送出給供應商，一定送得到這條連線。"""
    await manager.connect(websocket, batch_id)
    try:
        submission = submissions.get(batch_id)
        for message in await run_in_threadpool(batch_state, batch_id, submission):
            await websocket.send_json(message)
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        logger.info(f"接回批次的 WebSocket 連線關閉: {batch_id}")
        manager.disconnect(batch_id, websocket)
    except Exception as e:
        logger.error(f"接回批次時發生錯誤 (batch_id: {batch_id}):\n"
                     f"{traceback_without_db_details(e)}")
        await manager.close(batch_id, websocket, code=1011)


def batch_state(batch_id: str, submission: Optional[Submission]) -> list[dict]:
    with SessionLocal() as db:
        job = batch_repo.get_job(db, batch_id)
        if job is None:
            return [_unrecorded(batch_id, submission)]
        rows = batch_repo.files(db, batch_id)
        ended = [(row, ended_status(db, row.task_uuid)) for row in rows]
        status = cast(str, job.status)
        now = reattached_status(job)
        alive = (batch_core.watched(job) if status in IN_PROGRESS
                 else run_mode.get().is_alive(cast(Optional[str], job.celery_task_id) or ""))
    messages = [_file_status(batch_id, row, status) for row, status in ended if status is not None]
    remaining = [row for row, status in ended if status is None]
    if not remaining:
        return messages
    stopped = alive is False or status == BatchState.FAILED
    if stopped and now["status_code"] != TaskStatus.BATCH_SUBMITTED:
        return [*messages, *(_file_status(batch_id, row, {
            "status_code": TaskStatus.FAILED, "status_text": f"任務失敗: {TASK_GONE.detail}",
            **TASK_GONE.fields()}) for row in remaining)]
    return [*messages, _batch_status(batch_id, **now)]


def reattached_status(job: BatchJob) -> dict:
    if cast(Optional[str], job.gemini_job_name):
        return {"status_code": TaskStatus.BATCH_SUBMITTED, "status_text": batch_core.SUBMITTED_TEXT}
    return {"status_code": TaskStatus.PROCESSING, "status_text": REATTACHED_TEXT}


def _unrecorded(batch_id: str, submission: Optional[Submission]) -> dict:
    if submission is not None:
        if submission.run_id is None:
            return _batch_status(batch_id, TaskStatus.PROCESSING, SUBMITTING_TEXT)
        # Docker 模式的 Celery 在任務排隊時回不知道（None），當成還在
        if run_mode.get().is_alive(submission.run_id) is not False:
            return _batch_status(batch_id, TaskStatus.PROCESSING, QUEUED_TEXT)
    return _batch_status(batch_id, TaskStatus.FAILED, f"批次沒有送出: {NOT_SUBMITTED.detail}",
                         failure=NOT_SUBMITTED)


def _file_status(batch_id: str, row: BatchFile, status: dict) -> dict:
    return {"client_id": batch_id, "batch_id": batch_id, "file_uid": cast(str, row.file_uid),
            "task_uuid": str(row.task_uuid), **status}


def _batch_status(batch_id: str, status_code: TaskStatus, status_text: str, *,
                  failure: Optional[Failure] = None) -> dict:
    message = {"client_id": batch_id, "status_code": status_code, "status_text": status_text}
    if failure is not None:
        message.update(failure.fields())
    return message
