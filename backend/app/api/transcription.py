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
"""任務派送之前送給畫面的狀態文字：任務開始之前一直顯示這句（#24 門檻 4）。

本機一次只轉錄一個檔案，後面的檔案要等前面的轉完；Gemini 也有同時轉錄的上限。"""

SUBMISSION_FAILED_TEXT = "提交任務失敗，任務沒有開始。請重新轉錄；一直失敗時，請到設定頁回報問題並附上日誌"
"""派送前出了非預期的錯誤（例如讀不到設定、應用程式正在關閉）時給使用者看的原因；原因只記在 log。"""

SUBMISSION_FAILED = Failure(ErrorCode.SUBMIT_FAILED)
"""派送前出了非預期的錯誤時的錯誤碼；細節是空的，原因只記在 log。"""

REATTACHED_TEXT = "處理中"
"""接回任務時任務已經開始、還沒結束：給畫面看的狀態文字，之後的進度與結果照樣由任務廣播（#280）。"""

TASK_GONE = Failure(
    ErrorCode.INTERRUPTED, "伺服器上已經沒有這個任務：可能是紀錄已經刪掉，或任務還沒做完應用程式就關閉了")
"""接回任務或批次時，伺服器上已經沒有這個任務（執行模式裡不在了，任務紀錄也沒有結束）時的錯誤碼與細節。"""

REFUSALS = (UnsafeUploadFilenameError, MissingUploadError, UnsupportedModelError, PlaintextApiKeyError)
"""請求被拒絕：:func:`submit_task` 丟出這些例外時，訊息就是給使用者看的原因。其他的例外都是非預期的錯誤，原因只記在 log。"""


def start_transcription_task_sync(
        payload_str: str, file_uid: str, task_uuid: str, announce_queued: Callable[[], None]) -> None:
    """解析 WS 請求並派發轉錄任務（:func:`submit_task`）；在 threadpool 執行以免阻塞事件迴圈。"""
    submit_task(WebSocketTranscriptionRequest.model_validate_json(payload_str), file_uid, task_uuid, announce_queued)


def submit_task(request_data: WebSocketTranscriptionRequest, file_uid: str, task_uuid: str,
                announce_queued: Optional[Callable[[], None]] = None) -> None:
    """送出一個單檔任務；WebSocket 與一般的請求（:mod:`app.api.tasks`）都走這裡。

    ``task_uuid`` 是呼叫端產生的新的任務 id：WebSocket 的連線從一開始就只收這個任務的廣播。

    派送之前先呼叫 ``announce_queued`` 告訴畫面任務排進佇列了：任務一開始就會廣播進度，
    排隊中要比它早送到，才不會蓋掉進度。``announce_queued`` 丟出例外時不派送。

    請求被拒絕或派送前出錯時，任務都沒有派送：上傳檔不會變成任務，刪掉不留在電腦上
    （前端重新送出時會重新上傳）。

    Raises:
        UnsafeUploadFilenameError: filename 不是 temp_uploads 內的單純檔名。
        MissingUploadError: 上傳檔已經不在，例如被清掃掉，或另一個分頁已經送出同一個檔。
        UnsupportedModelError: 模型不屬於所選的供應商、模型不支援請求的處理模式（Flex），
            或填了模型不吃的提示詞或使用者文稿
            （:class:`~app.provider.registry.UnsupportedInputError`）。
        PlaintextApiKeyError: 請求帶了明文金鑰（#16 Q8b）。
    """
    try:
        task_params, capabilities = _task_params(request_data, file_uid)
        if announce_queued is not None:
            announce_queued()
    except BaseException:
        audio_store.discard_upload(request_data.filename, TEMP_UPLOADS_DIR)
        raise
    # 交不出去時它自己收掉紀錄與上傳檔。告訴畫面的那一步在它之前：等瀏覽器收下時，別的檔案照樣送得出去
    queue_transcription(task_params, task_uuid, capabilities.queue)
    logger.info(f"已為 file_uid: {file_uid} 啟動轉錄任務（queue={capabilities.queue}）。")


def _task_params(request_data: WebSocketTranscriptionRequest,
                 file_uid: str) -> tuple[TranscriptionTaskParams, ModelCapabilities]:
    """驗證請求、組出任務；回傳任務的參數與模型能力。"""
    # 先驗證再碰檔案：不符的組合不能默默跑到別的供應商，模型不吃的輸入也不能默默丟掉
    refuse_plaintext_api_keys(request_data.api_keys)
    provider, capabilities = check_request(
        request_data.provider, request_data.model,
        prompt=request_data.prompt, user_text=request_data.user_supplied_text,
        service_tier=request_data.service_tier)

    server_file_path = str(existing_upload_path(request_data.filename, TEMP_UPLOADS_DIR))

    # 請求不帶金鑰或只帶遮罩值（明文在上面已經拒收）：用資料庫裡的金鑰
    with SessionLocal() as db:
        api_key = resolve_api_key(db, provider, request_data.api_keys)
        # 提示詞範本也從設定讀（#144）：用派送這個檔案時設定頁存的範本，接上請求帶的補充說明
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
    """記下一個被拒絕的檔案。檔名的錯誤訊息是固定的：檔名要另外記，排查只能靠使用者附上的 log（ADR-0005）。用 repr，
    換行等控制字元才不會在 log 裡偽造出別的行。"""
    if isinstance(error, UnsafeUploadFilenameError):
        logger.warning(f"拒絕不合法的上傳檔名 (file_uid: {file_uid}): {error.filename!r}")
    elif isinstance(error, MissingUploadError):
        logger.error(f"檔案不存在 (file_uid: {file_uid}): {error.filename!r}")
    else:  # 訊息固定，不含金鑰或檔名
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
    """
    為每個轉錄任務建立一個獨立的 WebSocket 連線，提供即時進度更新。

    收到請求之後，畫面一定會收到下面其中一則，不會停在「提交中」：

    - 排隊中（PROCESSING，帶 task_uuid）：任務派送了，之後的進度與結果由任務廣播。
    - 失敗（FAILED）之後關閉連線：任務沒有派送。請求被拒絕時給拒絕的原因（1008），
      派送前出了非預期的錯誤時給固定的訊息（1011），原因只記在 log。
    """
    task_uuid = str(uuid.uuid4())
    await manager.connect(websocket, file_uid, task_uuid)
    try:
        payload_str = await websocket.receive_text()

        def announce_queued() -> None:
            # 在 threadpool 裡呼叫：交回事件迴圈送出，送完才派送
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
            # 例外不轉述（資料庫例外帶著 SQL 原文）：log 只記類型與原因，traceback 留著出錯的位置
            logger.error(f"提交轉錄任務失敗 (file_uid: {file_uid}):\n"
                         f"{traceback_without_db_details(e)}")
            await _not_submitted(
                websocket, file_uid, SUBMISSION_FAILED_TEXT, SUBMISSION_FAILED, code=1011)
            return

        # 保持連線開啟以接收來自客戶端的訊息
        while True:
            await websocket.receive_text()

    except WebSocketDisconnect:
        logger.info(f"WebSocket 連線由客戶端或伺服器關閉: {file_uid}")
        manager.disconnect(file_uid, websocket)
    except Exception as e:
        logger.error(f"WebSocket 端點發生錯誤 (file_uid: {file_uid}):\n"
                     f"{traceback_without_db_details(e)}")
        # 只關、只移除這條連線：重新轉錄的新連線可能已經登記在同一個 file_uid 底下（#203）
        await manager.close(file_uid, websocket)


@router.websocket("/ws/{file_uid}/tasks/{task_uuid}", name="WebSocket Reattach Transcription")
async def reattach_endpoint(websocket: WebSocket, file_uid: str, task_uuid: str):
    """連線中斷之後，接回這個檔案已經送出的單檔任務（#280）。

    連線斷了不會停止任務：任務照樣在伺服器上跑，結果寫進任務紀錄。畫面重新連上這裡，先收到一則任務現在
    的狀態（:func:`task_state`），之後和送出任務的那條連線一樣收這個任務的廣播。

    連線先登記、再查狀態：查完之後才宣告的結束一定送得到這條連線。查狀態時出錯就以 1011 關閉，
    畫面稍後再連一次。
    """
    await manager.connect(websocket, file_uid, task_uuid)
    try:
        await websocket.send_json(await run_in_threadpool(task_state, file_uid, task_uuid))
        # 保持連線開啟，收任務之後的廣播；畫面送來的只有心跳
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        logger.info(f"接回任務的 WebSocket 連線關閉: {file_uid}")
        manager.disconnect(file_uid, websocket)
    except Exception as e:
        logger.error(f"接回任務時發生錯誤 (file_uid: {file_uid}):\n"
                     f"{traceback_without_db_details(e)}")
        # 只關、只移除這條連線：同一個檔案可能已經有新的連線登記上來（#203）
        await manager.close(file_uid, websocket, code=1011)


def task_state(file_uid: str, task_uuid: str) -> dict:
    """這個檔案送出的單檔任務現在的狀態，寫成和任務廣播一樣的狀態訊息；接回任務時第一則送給畫面。照任務紀錄：

    - 還沒結束：處理中。還沒開始（紀錄是排隊中）時，文字和派送前送的那一則相同。Docker 模式的 Celery 回
      不知道（None）時，當成任務還在。
    - 已經結束：補上結束時的宣告（完成帶結果，失敗帶錯誤碼與細節，見
      :func:`~app.tasks.lifecycle.ended_status`）。
    - 都不是：伺服器上已經沒有這個任務，例如紀錄已經刪掉了，或還沒結束、執行模式卻說它不在了。說成失敗，
      錯誤碼是 INTERRUPTED，畫面請使用者重新轉錄。

    執行模式說不在了之後再讀一次紀錄：任務可能剛好在這之間結束，紀錄在它離開執行模式之前就寫好了。

    排隊中的任務從 #426 起才有紀錄。升級之前就排在 Docker 模式的佇列裡的沒有，接回時也說伺服器上已經沒有它；worker
    輪到它時照樣轉完、寫進歷史紀錄。免安裝模式不會有這種任務：佇列跟著行程一起沒了。
    """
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
    """端點自己送給畫面的狀態訊息，欄位和任務的狀態廣播（:func:`publish_status`）相同；失敗時一樣
    帶錯誤碼與細節。"""
    message = {"client_id": file_uid, "file_uid": file_uid,
               "status_code": status_code, "status_text": status_text}
    if task_uuid:
        message["task_uuid"] = task_uuid
    if failure is not None:
        message.update(failure.fields())
    return message


async def _not_submitted(websocket: WebSocket, file_uid: str, reason: str, failure: Failure, *,
                         code: int) -> None:
    """告訴畫面任務沒有送出與原因（``reason`` 是狀態文字，``failure`` 是錯誤碼與細節），再關掉這條
    連線。"""
    await websocket.send_json(_status(file_uid, TaskStatus.FAILED, reason, failure=failure))
    # 只關、只移除這條連線：重新轉錄的新連線可能已經登記在同一個 file_uid 底下（#203）
    await manager.close(file_uid, websocket, code=code)
