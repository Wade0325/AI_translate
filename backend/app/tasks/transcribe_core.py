from typing import Callable, List, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy import Row
from sqlalchemy.orm import Session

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
from app.services import audio_store
from app.tasks import heartbeat
from app.tasks.lifecycle import CANCELLED_TEXT, Task, TaskLifecycle, best_effort
from app.transcription.pipeline import task_prompt, transcribe_audio
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


def queue_transcription(params: TranscriptionTaskParams, task_uuid: str, queue: str) -> None:
    params = params.model_copy(update={"has_record": True})
    TaskLifecycle(task_uuid, _task(params)).queue(
        lambda: run_mode.get().submit_transcription(task_uuid, params.model_dump(), queue))


def run_transcription(task_params_dict: dict, task_uuid: str) -> dict:
    params = TranscriptionTaskParams.model_validate(task_params_dict)
    prompt = task_prompt(params)
    local = _runs_locally(params)
    release = keep_awake.hold() if local else _nothing_held
    try:
        if local:
            try:
                _before_local_task(task_uuid)
            except RunModeClosedError:
                abandon_transcription(task_params_dict, task_uuid, cancelled=False)
                raise
        return TaskLifecycle(task_uuid, _task(params, prompt)).run(
            lambda audio, progress: transcribe_audio(params, task_uuid, audio, progress, prompt))
    finally:
        release()


def _runs_locally(params: TranscriptionTaskParams) -> bool:
    try:
        return model_capabilities(params.provider, params.model).queue == LOCAL_QUEUE
    except UnsupportedModelError:
        return False


def _nothing_held() -> None:
    pass


def _before_local_task(task_uuid: str) -> None:
    try:
        model = language_model.current()
        if model is not None:
            model.release(cancelled=lambda: run_mode.get().is_cancel_requested(task_uuid))
    except RunModeClosedError:
        raise
    except Exception as e:
        reason = str(e) if isinstance(e, LanguageModelNotReleased) else type(e).__name__
        logger.warning(f"任務 {task_uuid}：語言模型沒有讓出顯示卡（{reason}），照樣轉錄")


def abandon_transcription(task_params_dict: dict, task_uuid: str, *, cancelled: bool) -> None:
    params = TranscriptionTaskParams.model_validate(task_params_dict)
    TaskLifecycle(task_uuid, _task(params)).abandon(cancelled=cancelled)


def cancel_task(task_uuid: str) -> bool:
    with SessionLocal() as db:
        cancelled = TranscriptionLogRepository().cancel(db, task_uuid)
    _stop(cancelled)
    return bool(cancelled)


def cancel_queued_tasks() -> List[str]:
    with SessionLocal() as db:
        cancelled = TranscriptionLogRepository().cancel_queued(db)
    _stop(cancelled)
    return [str(task.task_uuid) for task in cancelled]


def _stop(cancelled: Sequence[Row]) -> None:
    mode = run_mode.get()
    for task in cancelled:
        # 全部立好旗標才撤銷：撤銷到一半輪到的那一個，才不會先請語言模型讓出顯示卡
        with best_effort("通知任務停下", task.task_uuid):
            mode.request_cancel(str(task.task_uuid))
    for task in cancelled:
        task_id = str(task.task_uuid)
        alive = mode.is_alive(task_id)
        with best_effort("撤銷任務", task_id):
            mode.revoke(task_id, terminate=_can_terminate(task.provider, task.model_used))
        if alive is False or (alive is None and task.started_at is None):
            with best_effort("收尾取消的任務", task_id):
                _abandon_recorded(task_id, task.upload_filename, cancelled=True)
        publish_status(task.file_uid, task_id, CANCELLED_TEXT,
                       status_code=TaskStatus.CANCELLED, file_uid=task.file_uid)
        logger.info(f"已取消任務 {task_id} (file_uid={task.file_uid})")


def _can_terminate(provider: str, model: str) -> bool:
    try:
        return model_capabilities(provider, model).can_terminate
    except UnsupportedModelError:
        return False


def end_interrupted_tasks() -> int:
    return _end(TranscriptionLogRepository().unfinished_single_tasks)


def end_tasks_left_by_workers() -> int:
    hours = get_settings().stale_processing_max_age_hours
    records = TranscriptionLogRepository()

    def left_by_workers(db: Session) -> List[Tuple[UUID, Optional[str]]]:
        # 先看心跳再讀紀錄：worker 記下結果之後，心跳才停
        running = heartbeat.uploads_being_transcribed()
        return [(task_uuid, upload) for task_uuid, upload in records.overdue_single_tasks(db, hours)
                if upload not in running]

    with SessionLocal() as db:
        cancelled = records.cancelled_single_tasks(db, audio_store.temporary_files())
    for task_uuid, upload_filename in cancelled:
        with best_effort("收尾取消的任務", task_uuid):
            _abandon_recorded(str(task_uuid), upload_filename, cancelled=True)
            run_mode.get().request_cancel(str(task_uuid))  # 收尾清掉了旗標，還在轉的 worker 可能還沒看到
    return _end(left_by_workers, f"超過 {hours} 小時仍在處理中，轉錄途中程式可能關閉或重新啟動了")


def _end(unfinished: Callable[[Session], List[Tuple[UUID, Optional[str]]]], detail: Optional[str] = None) -> int:
    with SessionLocal() as db:
        tasks = unfinished(db)
    for task_uuid, upload_filename in tasks:
        try:
            _abandon_recorded(str(task_uuid), upload_filename, cancelled=False, detail=detail)
        except Exception as e:
            logger.warning(f"收拾上一次沒有結束的任務失敗 (task={task_uuid}): {without_db_details(e)}")
    with SessionLocal() as db:
        return len(set(tasks) - set(unfinished(db)))


def _abandon_recorded(task_uuid: str, upload_filename: Optional[str], *, cancelled: bool,
                      detail: Optional[str] = None) -> None:
    uploads = get_settings().temp_uploads_path
    task = TaskLifecycle.resume(
        task_uuid, file_path=str(uploads / upload_filename) if upload_filename else None, duration=0.0)
    if task is not None:
        task.abandon(cancelled=cancelled, detail=detail)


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
