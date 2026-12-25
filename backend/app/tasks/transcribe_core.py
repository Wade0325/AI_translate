"""單檔轉錄任務的入口（純同步 Python，與任務框架無關）。

Docker 模式由 `app.celery.task.transcribe_media_task` 包裝執行，免安裝模式由
`app.runtime.in_process.InProcessRunMode.submit_transcription` 丟進行程內執行緒池；
兩邊共用這裡的同一份流程。任務的狀態轉換與副作用在 :mod:`app.tasks.lifecycle`，
怎麼轉錄在 :mod:`app.transcription.pipeline`。
"""

from typing import Optional

from app import language_model
from app.celery.models import TranscriptionTaskParams
from app.core.config import get_settings
from app.core.default_prompt import Prompt
from app.database.session import SessionLocal, without_db_details
from app.language_model import LanguageModelNotReleased
from app.provider.base import LOCAL_QUEUE
from app.provider.registry import UnsupportedModelError, model_capabilities
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.runtime import keep_awake, run_mode
from app.runtime.run_mode import RunModeClosedError
from app.tasks.lifecycle import Task, TaskLifecycle
from app.transcription.pipeline import task_prompt, transcribe_audio
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


def queue_transcription(params: TranscriptionTaskParams, task_uuid: str, queue: str) -> None:
    """送出一個單檔任務：寫下排隊中的任務紀錄，再交給執行模式的 ``queue`` 佇列（見 :meth:`TaskLifecycle.queue`）。"""
    params = params.model_copy(update={"has_record": True})
    TaskLifecycle(task_uuid, _task(params)).queue(
        lambda: run_mode.get().submit_transcription(task_uuid, params.model_dump(), queue))


def run_transcription(task_params_dict: dict, task_uuid: str) -> dict:
    """單檔轉錄：去靜音 → 轉錄 → 格式轉換 → 計費 → 寫 DB。

    暫時錯誤在分段轉錄裡重試出錯的那一段，執行模式不重試整個任務。本機的任務在跑時不讓電腦自動睡眠
    （:mod:`app.runtime.keep_awake`，#411）：在執行任務的行程向系統要求，結束、失敗或取消之後過了寬限時間才
    撤銷。Gemini 的任務不要求：批次模式可能要等一整天，不該讓電腦一直醒著（#402 Q10）。
    """
    params = TranscriptionTaskParams.model_validate(task_params_dict)
    # 只組一次：送出的和任務紀錄記下的是同一份（#343）
    prompt = task_prompt(params)
    local = _runs_locally(params)
    release = keep_awake.hold() if local else _nothing_held
    try:
        if local:
            try:
                _before_local_task(task_uuid, params.file_uid)
            except RunModeClosedError:
                # 等到一半應用程式關閉了：任務還沒開始，和還在排隊的一樣收尾
                abandon_transcription(task_params_dict, task_uuid, cancelled=False)
                raise
        return TaskLifecycle(task_uuid, _task(params, prompt)).run(
            lambda audio, progress: transcribe_audio(params, task_uuid, audio, progress, prompt))
    finally:
        release()


def _runs_locally(params: TranscriptionTaskParams) -> bool:
    """本機的任務：排在本機的佇列，用這台電腦的顯卡或 CPU 轉錄。模型不在清單上時當成不是，任務會失敗。"""
    try:
        return model_capabilities(params.provider, params.model).queue == LOCAL_QUEUE
    except UnsupportedModelError:
        return False


def _nothing_held() -> None:
    pass


def _before_local_task(task_uuid: str, file_uid: str) -> None:
    """每個本機的任務開始之前要做的事都在這裡，用顯卡與用 CPU 的都一樣：請語言模型讓出顯示卡（ADR 0016）。

    沒有讓出時照樣轉錄，只在日誌寫一行。使用者取消時直接返回，由任務生命週期收尾。

    Raises:
        RunModeClosedError: 等到一半應用程式關閉了。
    """
    try:
        model = language_model.current()
        if model is not None:
            model.release(cancelled=lambda: run_mode.get().is_cancel_requested(file_uid))
    except RunModeClosedError:
        raise
    except Exception as e:
        # 別的例外只寫類型：原文可能帶著會議的內容
        reason = str(e) if isinstance(e, LanguageModelNotReleased) else type(e).__name__
        logger.warning(f"任務 {task_uuid}：語言模型沒有讓出顯示卡（{reason}），照樣轉錄")


def abandon_transcription(task_params_dict: dict, task_uuid: str, *, cancelled: bool) -> None:
    """收尾一個不會再執行的單檔任務（見 :meth:`TaskLifecycle.abandon`）。

    執行模式在任務不會再執行時呼叫：排隊時被撤銷（``cancelled``），或應用程式關閉時還在排隊。關閉時還在等
    語言模型讓出顯示卡的任務也一樣，由 :func:`run_transcription` 呼叫。
    """
    params = TranscriptionTaskParams.model_validate(task_params_dict)
    TaskLifecycle(task_uuid, _task(params)).abandon(cancelled=cancelled)


def end_interrupted_tasks() -> int:
    """上一次執行時沒有結束的單檔任務（排隊中與處理中）記成失敗，錄音搬進保留區，之後可以重新轉錄。回傳收掉了幾個。

    免安裝模式啟動時呼叫：任務跑在同一個行程裡，重新啟動之後一定已經停了；直接關掉啟動器的視窗時，伺服器來不及
    收尾，平常就會走到這裡。一個一個收，某一個出錯、或錄音還搬不走時只記 log：它的紀錄還是沒有結束，下次啟動再收，
    這次不算。
    """
    uploads = get_settings().temp_uploads_path
    records = TranscriptionLogRepository()
    with SessionLocal() as db:
        unfinished = records.unfinished_single_tasks(db)
    for task_uuid, upload_filename in unfinished:
        try:
            task = TaskLifecycle.resume(
                str(task_uuid), file_path=str(uploads / upload_filename) if upload_filename else None, duration=0.0)
            if task is not None:
                task.abandon(cancelled=False)
        except Exception as e:
            logger.warning(f"收拾上一次沒有結束的任務失敗 (task={task_uuid}): {without_db_details(e)}")
    with SessionLocal() as db:
        return len(unfinished) - len(records.unfinished_single_tasks(db))


def _task(params: TranscriptionTaskParams, prompt: Optional[Prompt] = None) -> Task:
    return Task(
        file_path=params.file_path,
        file_uid=params.file_uid,
        client_id=params.client_id,
        original_filename=params.original_filename,
        provider=params.provider,
        model=params.model,
        source_lang=params.source_lang,
        speaker_count=params.speaker_count,
        target_lang=params.target_lang,
        session_id=params.session_id,
        prompt=prompt,
        device=params.device,
        recorded_at=params.recorded_at,
        file_modified_at=params.file_modified_at,
        has_record=params.has_record,
    )
