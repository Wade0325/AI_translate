"""單檔轉錄任務的入口（純同步 Python，與任務框架無關）。

Docker 模式由 `app.celery.task.transcribe_media_task` 包裝執行，免安裝模式由
`app.runtime.in_process.InProcessRunMode.submit_transcription` 丟進行程內執行緒池；
兩邊共用這裡的同一份流程。任務的狀態轉換與副作用在 :mod:`app.tasks.lifecycle`，
怎麼轉錄在 :mod:`app.transcription.pipeline`。
"""

from contextlib import contextmanager
from typing import Iterator, List, Optional, Sequence

from sqlalchemy import Row

from app import language_model
from app.celery.models import TranscriptionTaskParams
from app.core.config import get_settings
from app.core.default_prompt import Prompt
from app.core.task_status import TaskStatus
from app.database.session import SessionLocal, without_db_details
from app.language_model import LanguageModelNotReleased
from app.provider.base import LOCAL_QUEUE
from app.provider.registry import UnsupportedModelError, model_capabilities
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.runtime import keep_awake, run_mode
from app.runtime.run_mode import RunModeClosedError, publish_status
from app.tasks.lifecycle import CANCELLED_TEXT, Task, TaskLifecycle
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
                _before_local_task(task_uuid)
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


def _before_local_task(task_uuid: str) -> None:
    """每個本機的任務開始之前要做的事都在這裡，用顯卡與用 CPU 的都一樣：請語言模型讓出顯示卡（ADR 0016）。

    沒有讓出時照樣轉錄，只在日誌寫一行。使用者取消時直接返回，由任務生命週期收尾。

    Raises:
        RunModeClosedError: 等到一半應用程式關閉了。
    """
    try:
        model = language_model.current()
        if model is not None:
            model.release(cancelled=lambda: run_mode.get().is_cancel_requested(task_uuid))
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


def cancel_task(task_uuid: str) -> bool:
    """取消一個還沒結束的單檔任務，回傳有沒有取消；已經結束的（完成、失敗、已經取消）都不動，回 False。

    任務紀錄記成已取消就算數：還在排隊的不會開始，正在轉錄的之後跑完或失敗也不蓋掉它（:mod:`app.tasks.lifecycle`）。

    Raises:
        SQLAlchemyError: 記不下來，任務照樣跑。
    """
    with SessionLocal() as db:
        cancelled = TranscriptionLogRepository().cancel(db, task_uuid)
    _stop(cancelled)
    return bool(cancelled)


def cancel_queued_tasks() -> List[str]:
    """取消全部還在排隊的單檔任務，正在轉錄的照樣轉完。回傳取消了哪幾個（任務 id）。

    Raises:
        SQLAlchemyError: 記不下來，任務都照樣排著。
    """
    with SessionLocal() as db:
        cancelled = TranscriptionLogRepository().cancel_queued(db)
    _stop(cancelled)
    return [str(task.task_uuid) for task in cancelled]


def _stop(cancelled: Sequence[Row]) -> None:
    """已經記成取消的單檔任務：停下來、收好錄音，再告訴畫面。

    每一步出錯時（例如 Docker 模式連不上 Redis）只記 log，已經取消的事實不變：任務最晚在記下結果時停下。
    """
    mode = run_mode.get()
    for task in cancelled:
        # 全部立好旗標才撤銷：撤銷到一半輪到的那一個，才不會先請語言模型讓出顯示卡
        with _logged_only("通知任務停下", task.task_uuid):
            mode.request_cancel(str(task.task_uuid))
    for task in cancelled:
        task_id = str(task.task_uuid)
        # 先問再撤銷：免安裝模式撤銷時就地收尾，之後一定是不在了
        alive = mode.is_alive(task_id)
        with _logged_only("撤銷任務", task_id):
            mode.revoke(task_id, terminate=_can_terminate(task.provider, task.model_used))
        if alive is False or (alive is None and task.started_at is None):
            # 不在執行模式裡，或還在排隊而 Docker 模式答不出來（佇列可能已經不在了，worker 可能沒有開著）：在這裡收尾。
            # 佇列還在時，worker 輪到它會再收一次；錄音已經搬進保留區，再收一次沒有影響
            with _logged_only("收尾取消的任務", task_id):
                _abandon_recorded(task_id, task.upload_filename, cancelled=True)
        publish_status(task.file_uid, task_id, CANCELLED_TEXT,
                       status_code=TaskStatus.CANCELLED, file_uid=task.file_uid)
        logger.info(f"已取消任務 {task_id} (file_uid={task.file_uid})")


@contextmanager
def _logged_only(step: str, task_uuid) -> Iterator[None]:
    """取消的一步：失敗只記 log。"""
    try:
        yield
    except Exception as e:
        logger.warning(f"{step}失敗 (task={task_uuid}): {without_db_details(e)}")


def _can_terminate(provider: str, model: str) -> bool:
    """執行中能不能強制終止。模型不在清單上時當成不能，任務照取消旗標自己停下。"""
    try:
        return model_capabilities(provider, model).can_terminate
    except UnsupportedModelError:
        return False


def end_interrupted_tasks() -> int:
    """上一次執行時沒有結束的單檔任務（排隊中與處理中）記成失敗，錄音搬進保留區，之後可以重新轉錄。回傳收掉了幾個。

    免安裝模式啟動時呼叫：任務跑在同一個行程裡，重新啟動之後一定已經停了；直接關掉啟動器的視窗時，伺服器來不及
    收尾，平常就會走到這裡。一個一個收，某一個出錯、或錄音還搬不走時只記 log：它的紀錄還是沒有結束，下次啟動再收，
    這次不算。
    """
    records = TranscriptionLogRepository()
    with SessionLocal() as db:
        unfinished = records.unfinished_single_tasks(db)
    for task_uuid, upload_filename in unfinished:
        try:
            _abandon_recorded(str(task_uuid), upload_filename, cancelled=False)
        except Exception as e:
            logger.warning(f"收拾上一次沒有結束的任務失敗 (task={task_uuid}): {without_db_details(e)}")
    with SessionLocal() as db:
        return len(unfinished) - len(records.unfinished_single_tasks(db))


def _abandon_recorded(task_uuid: str, upload_filename: Optional[str], *, cancelled: bool) -> None:
    """收尾一個不會再執行、只剩任務紀錄的單檔任務（見 :meth:`TaskLifecycle.abandon`）；``upload_filename`` 是紀錄裡
    上傳檔的檔名。"""
    uploads = get_settings().temp_uploads_path
    task = TaskLifecycle.resume(
        task_uuid, file_path=str(uploads / upload_filename) if upload_filename else None, duration=0.0)
    if task is not None:
        task.abandon(cancelled=cancelled)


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
