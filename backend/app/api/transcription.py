import uuid
from typing import Callable, Optional

from anyio import from_thread
from fastapi import (
    APIRouter,
    WebSocket,
    WebSocketDisconnect
)
from fastapi.concurrency import run_in_threadpool

from app.celery.models import TranscriptionTaskParams
from app.runtime import run_mode
from app.core.config import get_settings
from app.core.error_codes import ErrorCode, Failure, describe
from app.core.task_status import UNFINISHED, TaskStatus
from app.database.session import SessionLocal, traceback_without_db_details
from app.provider.base import ModelCapabilities
from app.provider.registry import UnsupportedModelError, check_request
from app.repositories.model_manager_repository import stored_prompt_template
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.services import audio_store
from app.services.api_keys import PlaintextApiKeyError, refuse_plaintext_api_keys, resolve_api_key
from app.tasks.lifecycle import ended_status
from app.tasks.transcribe_core import cancel_task, queue_transcription
from app.utils.logger import setup_logger
from app.utils.paths import MissingUploadError, UnsafeUploadFilenameError, existing_upload_path
from app.websocket.manager import manager
from app.schemas.schemas import WebSocketTranscriptionRequest


logger = setup_logger(__name__)

router = APIRouter()

settings = get_settings()
TEMP_UPLOADS_DIR = settings.temp_uploads_path
TEMP_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)


QUEUED_TEXT = "排隊中"

SUBMISSION_FAILED_TEXT = "提交任務失敗，任務沒有開始。請重新轉錄；一直失敗時，請到設定頁回報問題並附上日誌"

SUBMISSION_FAILED = Failure(ErrorCode.SUBMIT_FAILED)

REATTACHED_TEXT = "處理中"

TASK_GONE = Failure(
    ErrorCode.INTERRUPTED, "伺服器上已經沒有這個任務：可能是紀錄已經刪掉，或任務還沒做完應用程式就關閉了")

REFUSALS = (UnsafeUploadFilenameError, MissingUploadError, UnsupportedModelError, PlaintextApiKeyError)


def start_transcription_task_sync(
        payload_str: str, file_uid: str, task_uuid: str, announce_queued: Callable[[], None]) -> None:
    submit_task(WebSocketTranscriptionRequest.model_validate_json(payload_str), file_uid, task_uuid, announce_queued)


def submit_task(request_data: WebSocketTranscriptionRequest, file_uid: str, task_uuid: str,
                announce_queued: Optional[Callable[[], None]] = None) -> None:
    try:
        task_params, capabilities = _task_params(request_data, file_uid)
        if announce_queued is not None:
            announce_queued()
    except BaseException:
        audio_store.discard_upload(request_data.filename, TEMP_UPLOADS_DIR)
        raise
    queue_transcription(task_params, task_uuid, capabilities.queue)
    logger.info(f"已為 file_uid: {file_uid} 啟動轉錄任務（queue={capabilities.queue}）。")


def _task_params(request_data: WebSocketTranscriptionRequest,
                 file_uid: str) -> tuple[TranscriptionTaskParams, ModelCapabilities]:
    refuse_plaintext_api_keys(request_data.api_keys)
    provider, capabilities = check_request(
        request_data.provider, request_data.model,
        prompt=request_data.prompt, user_text=request_data.user_supplied_text,
        service_tier=request_data.service_tier)

    server_file_path = str(existing_upload_path(request_data.filename, TEMP_UPLOADS_DIR))

    with SessionLocal() as db:
        api_key = resolve_api_key(db, provider, request_data.api_keys)
        prompt_template = stored_prompt_template(db, provider)

    return TranscriptionTaskParams(
        file_path=server_file_path,
        provider=provider,
        model=request_data.model,
        api_keys=api_key,
        source_lang=request_data.source_lang,
        target_lang=request_data.target_lang,
        original_filename=request_data.original_filename,
        client_id=file_uid,
        file_uid=file_uid,
        prompt=request_data.prompt,
        prompt_template=prompt_template,
        user_supplied_text=request_data.user_supplied_text,
        speaker_count=request_data.speaker_count,
        service_tier=request_data.service_tier,
        session_id=request_data.session_id,
        device=request_data.device,
        recorded_at=request_data.recorded_at,
        file_modified_at=request_data.file_modified_at,
    ), capabilities


def log_refusal(file_uid: str, error: Exception) -> None:
    if isinstance(error, UnsafeUploadFilenameError):
        logger.warning(f"拒絕不合法的上傳檔名 (file_uid: {file_uid}): {error.filename!r}")
    elif isinstance(error, MissingUploadError):
        logger.error(f"檔案不存在 (file_uid: {file_uid}): {error.filename!r}")
    else:
        logger.warning(f"拒絕轉錄請求 (file_uid: {file_uid}): {error}")


@router.post("/transcription/{file_uid}/cancel", name="Cancel Transcription")
def cancel_transcription(file_uid: str):
    """取消這個檔案最近一次送出的單檔任務（:func:`~app.tasks.transcribe_core.cancel_task`）。沒有取消時說明原因：

    - finished：任務已經記下完成或失敗、正在收尾，來不及取消。
    - not-started：沒有可以取消的任務，前端稍後重試。多半是新的還在上傳、還沒派送；這個檔案上一次的任務
      可能已經結束或取消了，和這一次無關。
    """
    records = TranscriptionLogRepository()
    with SessionLocal() as db:
        latest = records.latest_single_task(db, file_uid)
    if latest is None:
        return {"file_uid": file_uid, "cancelled": False, "reason": "not-started"}
    task_uuid = str(latest)
    if cancel_task(task_uuid):
        return {"file_uid": file_uid, "cancelled": True}
    with SessionLocal() as db:
        status = records.current_status(db, task_uuid)
    finishing = status in (TaskStatus.COMPLETED, TaskStatus.FAILED) and run_mode.get().is_alive(task_uuid)
    return {"file_uid": file_uid, "cancelled": False, "reason": "finished" if finishing else "not-started"}


@router.websocket("/ws/{file_uid}", name="WebSocket Transcription")
async def websocket_endpoint(
    websocket: WebSocket,
    file_uid: str
):
    task_uuid = str(uuid.uuid4())
    await manager.connect(websocket, file_uid, task_uuid)
    try:
        payload_str = await websocket.receive_text()

        def announce_queued() -> None:
            from_thread.run(websocket.send_json, _status(
                file_uid, TaskStatus.PROCESSING, QUEUED_TEXT, task_uuid=task_uuid))

        try:
            await run_in_threadpool(start_transcription_task_sync, payload_str=payload_str, file_uid=file_uid,
                                    task_uuid=task_uuid, announce_queued=announce_queued)
        except REFUSALS as e:
            log_refusal(file_uid, e)
            await _not_submitted(websocket, file_uid, str(e), describe(e), code=1008)
            return
        except WebSocketDisconnect:
            raise
        except Exception as e:
            logger.error(f"提交轉錄任務失敗 (file_uid: {file_uid}):\n"
                         f"{traceback_without_db_details(e)}")
            await _not_submitted(
                websocket, file_uid, SUBMISSION_FAILED_TEXT, SUBMISSION_FAILED, code=1011)
            return

        while True:
            await websocket.receive_text()

    except WebSocketDisconnect:
        logger.info(f"WebSocket 連線由客戶端或伺服器關閉: {file_uid}")
        manager.disconnect(file_uid, websocket)
    except Exception as e:
        logger.error(f"WebSocket 端點發生錯誤 (file_uid: {file_uid}):\n"
                     f"{traceback_without_db_details(e)}")
        await manager.close(file_uid, websocket)


@router.websocket("/ws/{file_uid}/tasks/{task_uuid}", name="WebSocket Reattach Transcription")
async def reattach_endpoint(websocket: WebSocket, file_uid: str, task_uuid: str):
    """連線先登記、再查狀態：查完之後才宣告的結束一定送得到這條連線。"""
    await manager.connect(websocket, file_uid, task_uuid)
    try:
        await websocket.send_json(await run_in_threadpool(task_state, file_uid, task_uuid))
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        logger.info(f"接回任務的 WebSocket 連線關閉: {file_uid}")
        manager.disconnect(file_uid, websocket)
    except Exception as e:
        logger.error(f"接回任務時發生錯誤 (file_uid: {file_uid}):\n"
                     f"{traceback_without_db_details(e)}")
        await manager.close(file_uid, websocket, code=1011)


def task_state(file_uid: str, task_uuid: str) -> dict:
    """執行模式說不在了之後再讀一次紀錄：任務可能剛好在這之間結束，紀錄在它離開執行模式之前就寫好了。"""
    with SessionLocal() as db:
        recorded = TranscriptionLogRepository().current_status(db, task_uuid)
        if recorded in UNFINISHED and run_mode.get().is_alive(task_uuid) is not False:
            return _status(file_uid, TaskStatus.PROCESSING,
                           QUEUED_TEXT if recorded == TaskStatus.QUEUED else REATTACHED_TEXT, task_uuid=task_uuid)
        ended = ended_status(db, task_uuid)
    if ended is None:
        return _status(file_uid, TaskStatus.FAILED, f"任務失敗: {TASK_GONE.detail}",
                       task_uuid=task_uuid, failure=TASK_GONE)
    return {**_status(file_uid, ended["status_code"], ended["status_text"], task_uuid=task_uuid),
            **ended}


def _status(file_uid: str, status_code: TaskStatus, status_text: str, *,
            task_uuid: str | None = None, failure: Failure | None = None) -> dict:
    message = {"client_id": file_uid, "file_uid": file_uid,
               "status_code": status_code, "status_text": status_text}
    if task_uuid:
        message["task_uuid"] = task_uuid
    if failure is not None:
        message.update(failure.fields())
    return message


async def _not_submitted(websocket: WebSocket, file_uid: str, reason: str, failure: Failure, *,
                         code: int) -> None:
    await websocket.send_json(_status(file_uid, TaskStatus.FAILED, reason, failure=failure))
    await manager.close(file_uid, websocket, code=code)
