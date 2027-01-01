from __future__ import annotations

import json
import time
import traceback
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, List, Optional, Sequence, Tuple, TypeVar, Union, cast

from sqlalchemy import Row
from sqlalchemy.orm import Session

from app.celery.models import BatchFileItemParams, BatchTranscriptionTaskParams
from app.core.batch_state import IN_PROGRESS, BatchState
from app.core.config import get_settings
from app.core.default_prompt import Prompt, build_prompt
from app.core.speaker_count import SpeakerCount
from app.core.error_codes import ErrorCode, TaskFailedError
from app.core.task_status import UNFINISHED, TaskStatus
from app.database.models import BatchFile, BatchJob
from app.database.session import SessionLocal, without_db_details
from app.exceptions import TaskDatabaseError, TransientError
from app.provider.base import BatchProvider, BatchStatus
from app.provider.registry import open_batch_provider, provider_info, reopen_batch_provider
from app.repositories.batch_job_repository import BatchJobRepository
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.runtime import run_mode
from app.runtime.run_mode import RunModeClosedError, publish_status
from app.transcription import tail_loss
from app.transcription.silence_removal import (
    Span,
    SpeechTimeline,
    SpeechView,
    silences_from_serialized,
    speech_view,
)
from app.services.transcription.models import TranscriptionTaskResult
from app.tasks import older_batches
from app.tasks.lifecycle import Task, TaskLifecycle, best_effort, completed_result
from app.utils.logger import setup_logger
from app.utils.paths import delete_temp_files

logger = setup_logger(__name__)

T = TypeVar("T")

FIRST_POLL_SECONDS = 10.0
MAX_POLL_SECONDS = 60.0
WATCH_TIMEOUT_SECONDS = 600.0
"""輪詢時每次查詢、每次等著重試之前都會記下心跳，間隔最多是 :data:`MAX_POLL_SECONDS`
或暫時錯誤的等待上限（``TRANSIENT_ERROR_MAX_WAIT_SECONDS``）再加上查詢本身的時間，遠小於它。
"""

Publish = Callable[..., None]

FileOutcome = Union[TranscriptionTaskResult, Exception]


class _BatchError(TaskFailedError):
    pass


class _Interrupted(_BatchError):
    pass


SUBMITTED_TEXT = "等待批次結果"

STOPPED_WHILE_UPLOADING = "上傳時服務停止了，批次沒有送出"

_DB_ERROR_IN_RUN = "資料庫出錯了，批次沒有正常結束；每個檔案有沒有完成，以檔案自己的狀態為準"
_DB_ERROR_IN_RECOVERY = "資料庫出錯了，請稍後再按「恢復」"


def _batch_reason(error: Exception, on_db_error: str) -> str:
    return on_db_error if isinstance(error, TaskDatabaseError) else str(error)


def run_batch(task_params_dict: dict, task_uuid: str) -> None:
    _Run(BatchTranscriptionTaskParams.model_validate(task_params_dict), task_uuid).run()


def recovery_refusal(db: Session, job: BatchJob) -> Optional[str]:
    return _refusal(job, _file_rows(db, job))


def watched(job: BatchJob) -> Optional[bool]:
    """Docker 模式的 worker 被砍掉之後，Celery 仍把它的任務當成執行中，所以再看心跳。"""
    status = cast(str, job.status)
    updated_at = cast(Optional[datetime], job.updated_at)
    if status not in IN_PROGRESS:
        return None
    alive = run_mode.get().is_alive(cast(Optional[str], job.celery_task_id) or "")
    if alive is False:
        return False
    quiet = (updated_at is not None
             and (datetime.now() - updated_at).total_seconds() > WATCH_TIMEOUT_SECONDS)
    if quiet and (alive is None or status != BatchState.UPLOADING):
        return False
    return alive


def recoverable(job: BatchJob, files: Sequence[Union[BatchFile, Row]], *, alive: Optional[bool]) -> bool:
    unwatched = job.status == BatchState.FAILED or (job.status in IN_PROGRESS and alive is False)
    return unwatched and _refusal(job, files) is None


def _refusal(job: BatchJob, files: Sequence[Union[BatchFile, Row]]) -> Optional[str]:
    if not job.gemini_job_name:
        return "此任務尚未建立 Gemini batch job，無法恢復"
    if all(row.request_index is None for row in files):
        return "這個批次是舊版送出的，讀不出它的檔案清單，無法恢復"
    return None


def start_recovery(db: Session, batch_id: str, api_key: str) -> bool:
    jobs = BatchJobRepository()
    if not jobs.move(db, batch_id, BatchState.RECOVERING):
        return False
    task_id = run_mode.get().submit_recover(batch_id, api_key)
    jobs.update_job(db, batch_id, {"celery_task_id": task_id})
    return True


def run_recover(batch_id: str, api_key: str) -> None:
    publish = _publisher(batch_id, "")
    jobs = BatchJobRepository()

    def back_to_polling(text: str) -> None:
        try:
            with SessionLocal() as db:
                jobs.move(db, batch_id, BatchState.POLLING, only_from={BatchState.RECOVERING})
        except Exception as e:
            logger.error(f"批次 {batch_id} 無法記回輪詢中: {without_db_details(e)}")
        publish(text, TaskStatus.BATCH_COMPLETED)

    try:
        with SessionLocal() as db:
            job = jobs.get_job(db, batch_id)
            if job is None:
                logger.error(f"復原找不到批次: {batch_id}")
                return
            refusal = recovery_refusal(db, job)
            name = cast(Optional[str], job.gemini_job_name)
            stored = json.loads(job.task_params_json) if job.task_params_json else {}
        if refusal is not None or not name:
            logger.error(f"批次 {batch_id} 不能復原: {refusal}")
            publish(refusal or "批次不能恢復", TaskStatus.BATCH_COMPLETED)
            return
        with SessionLocal() as db:
            if not jobs.move(db, batch_id, BatchState.RECOVERING):
                logger.info(f"批次 {batch_id} 已經完成，不必復原")
                return
    except Exception as e:
        logger.error(f"復原批次 {batch_id} 時讀不到批次: {without_db_details(e)}")
        return

    try:
        publish("取回結果中")
        provider = stored.get("provider", "google")
        try:
            adapter = reopen_batch_provider(provider, stored.get("model", ""), api_key)
        except ValueError as e:
            logger.warning(f"復原批次 {batch_id} 無法建立供應商轉接器: {e}")
            back_to_polling("API Key 無效")
            return
        try:
            watch = _Watch(batch_id, publish, _resumed, started_at=time.time())
            watch.store_results(watch.until_done(adapter, name, provider_info(provider).label))
        except _Interrupted as e:
            logger.warning(f"復原批次 {batch_id} 時輪詢中斷: {e}")
        finally:
            adapter.release()
    except RunModeClosedError:
        logger.info(f"應用程式正在關閉，復原批次 {batch_id} 停在這裡")
    except Exception as e:
        error = without_db_details(e)
        logger.error(f"復原批次 {batch_id} 失敗:\n{''.join(traceback.format_exception(error))}")
        back_to_polling(f"恢復批次失敗: {_batch_reason(error, _DB_ERROR_IN_RECOVERY)}")


def end_stopped_uploads() -> int:
    """只能在執行批次的行程啟動時、開始執行任何批次之前呼叫。Docker 模式只能有一個消費預設佇列的 worker：
    這裡把上傳中的批次全部記成失敗，不看是哪個行程在跑。

    Celery 收到任務就確認（沒有開 ``acks_late``），被砍掉的 worker 在跑的批次不會再派給別人。API 啟動時不收：
    API 單獨重啟（例如 ``--reload``）時 worker 可能還在上傳。
    """
    jobs = BatchJobRepository()
    _end_unrecorded_uploads(jobs)
    with SessionLocal() as db:
        stopped = jobs.batch_ids_in(db, BatchState.UPLOADING)
    ended = 0
    for batch_id in stopped:
        try:
            # 先結束檔案、再記成失敗：中途又停了的話，下次啟動還找得到這個批次與沒結束的檔案
            with SessionLocal() as db:
                unfinished = [row for row in jobs.files(db, batch_id)
                              if row.status == TaskStatus.PROCESSING]
            for row in unfinished:
                _end_stopped_file(batch_id, row)
            with SessionLocal() as db:
                if jobs.move(db, batch_id, BatchState.FAILED, only_from={BatchState.UPLOADING}):
                    ended += 1
                    logger.warning(f"批次 {batch_id} 在上傳時停住了，記成失敗")
        except Exception as e:
            logger.error(f"批次 {batch_id} 無法記成失敗: {without_db_details(e)}")
    return ended


def _end_unrecorded_uploads(jobs: BatchJobRepository) -> None:
    """上次檔案上傳失敗，連失敗也沒寫進任務紀錄，批次卻已經結束了（#487）。"""
    try:
        with SessionLocal() as db:
            rows = jobs.unfinished_uploads_in_ended_batches(db)
    except Exception as e:
        logger.warning(f"讀不到已結束批次的任務紀錄，下次啟動再試: {without_db_details(e)}")
        return
    for row in rows:
        with best_effort("收拾批次中沒有送出的檔案", row.task_uuid):
            _end_stopped_file(str(row.batch_id), row, detail="批次已結束，這個檔案沒有送出，任務紀錄中斷了")


def _end_stopped_file(batch_id: str, row: BatchFile, *, detail: str = STOPPED_WHILE_UPLOADING) -> None:
    lifecycle = TaskLifecycle.resume(str(row.task_uuid), file_path=row.file_path,
                                     duration=row.audio_duration_seconds or 0.0)
    if lifecycle is None:
        _record_status(batch_id, str(row.task_uuid), TaskStatus.FAILED)
        return
    _end_file(batch_id, lifecycle, _BatchError(ErrorCode.INTERRUPTED, detail))


def abandon_batch(task_params_dict: dict) -> None:
    params = BatchTranscriptionTaskParams.model_validate(task_params_dict)
    files = _files(params)
    try:
        with SessionLocal() as db:
            _create_record(db, params, files, run_id=None, file_status=TaskStatus.FAILED)
            BatchJobRepository().move(db, params.batch_id, BatchState.FAILED)
    except Exception as e:
        logger.error(f"批次 {params.batch_id} 無法建立批次紀錄: {without_db_details(e)}")
    for file in files:
        file.lifecycle.abandon(cancelled=False)


def completed_results(db: Session, job: BatchJob) -> Optional[List[Tuple[BatchFile, dict]]]:
    if job.status not in (BatchState.COMPLETED, BatchState.RETRIEVED):
        return None
    rows = _file_rows(db, job)
    if not rows:
        return None
    if job.status == BatchState.RETRIEVED and any(
            file.status == TaskStatus.PROCESSING for file in _submitted(rows)):
        return None
    completed = []
    for row in rows:
        result = completed_result(db, row.task_uuid)
        if result is not None:
            completed.append((row, result))
    return completed


def _file_rows(db: Session, job: BatchJob) -> List[BatchFile]:
    jobs = BatchJobRepository()
    rows = jobs.files(db, job.batch_id)
    if not rows and older_batches.add_file_rows(db, job.batch_id):
        rows = jobs.files(db, job.batch_id)
    return rows


@dataclass
class _File:
    seq: int
    item: BatchFileItemParams
    prompt: Prompt
    lifecycle: TaskLifecycle
    view: Optional[SpeechView] = None
    handle: Any = None
    ended: bool = False


class _Run:
    def __init__(self, params: BatchTranscriptionTaskParams, run_id: str):
        self._params = params
        self._batch_id = params.batch_id
        self._run_id = run_id
        self._publish = _publisher(params.batch_id, run_id)
        self._started_at = time.time()
        self._files = _files(params)
        self._jobs = BatchJobRepository()
        self._created = False

    def run(self) -> None:
        adapter: Optional[BatchProvider] = None
        failure: Optional[Exception] = None
        awaiting_results = False
        try:
            with SessionLocal() as db:
                _create_record(db, self._params, self._files, run_id=self._run_id)
            self._created = True
            self._publish("準備中")
            for file in self._files:
                file.lifecycle.start()
            self._save_durations()
            adapter = open_batch_provider(
                self._params.provider, self._params.model, self._params.api_keys)
            label = provider_info(self._params.provider).label

            uploaded = self._upload(adapter, label)
            if not uploaded:
                self._fail_batch("所有檔案都沒有上傳成功，批次結束")
                return
            name = self._submit(adapter, uploaded)
            self._save_submitted(name, uploaded)
            awaiting_results = True
            self._publish(SUBMITTED_TEXT, TaskStatus.BATCH_SUBMITTED)

            watch = _Watch(self._batch_id, self._publish, self._own_lifecycle,
                           started_at=self._started_at)
            status = watch.until_done(adapter, name, label)
            awaiting_results = False
            watch.store_results(status)
            for file in uploaded:
                self._end(file, _BatchError(
                    ErrorCode.BATCH_FAILED, "批次紀錄裡找不到這個檔案，無法取回結果"))
        except RunModeClosedError:
            logger.info(f"應用程式正在關閉，批次 {self._batch_id} 停在這裡")
        except _Interrupted as e:
            failure = e
            for file in self._files:
                self._end(file, e)
        except Exception as e:
            failure = without_db_details(e)
            # 免安裝模式的執行模式不記往上拋的例外：排查只能靠這一筆 log（ADR-0005）
            logger.error(
                f"批次 {self._batch_id} 失敗:\n{''.join(traceback.format_exception(failure))}")
            for file in self._files:
                self._end(file, failure)
            self._fail_batch(f"批次失敗: {_batch_reason(failure, _DB_ERROR_IN_RUN)}")
        finally:
            # 供應商輪到哪個檔案才讀它，批次結束之前都要留著
            if adapter is not None and not awaiting_results:
                adapter.release()
        if failure is not None:
            raise failure

    def _end(self, file: _File, result: FileOutcome) -> None:
        if not file.ended:
            file.ended = True
            _end_file(self._batch_id, file.lifecycle, result)

    def _own_lifecycle(self, submitted: _Submitted) -> Optional[TaskLifecycle]:
        for file in self._files:
            if file.lifecycle.task_uuid == submitted.task_uuid and not file.ended:
                file.ended = True
                return file.lifecycle
        return None

    def _save_durations(self) -> None:
        with SessionLocal() as db:
            for file in self._files:
                self._jobs.update_file(db, file.lifecycle.task_uuid, {
                    "audio_duration_seconds": file.lifecycle.duration}, commit=False)
            db.commit()

    def _upload(self, adapter: BatchProvider, label: str) -> List[_File]:
        remove_silence = adapter.capabilities()[self._params.model].remove_silence
        temp_dir = get_settings().temp_uploads_path
        uploaded: List[_File] = []
        for number, file in enumerate(self._files, start=1):
            run_mode.raise_if_closing()
            file.lifecycle.progress.report(f"上傳到 {label} 中 {number}/{len(self._files)}")
            try:
                file.view = speech_view(
                    Path(file.item.file_path),
                    file.lifecycle.duration,
                    remove_silence=remove_silence,
                    temp_dir=temp_dir,
                    task_id=file.lifecycle.task_uuid,
                    original_filename=file.item.original_filename,
                )
                file.handle = _retrying(self._publish, f"上傳 ({number}/{len(self._files)}) ",
                                        adapter.upload, file.view.audio)
            except RunModeClosedError:
                raise
            except Exception as e:
                logger.error(f"上傳第 {number} 個檔案失敗 (task={file.lifecycle.task_uuid}): {e}",
                             exc_info=True)
                self._end(file, _BatchError.because("檔案上傳失敗", e))
                continue
            finally:
                if file.view is not None:
                    delete_temp_files(file.view.temp_files)
            uploaded.append(file)
        return uploaded

    def _submit(self, adapter: BatchProvider, uploaded: List[_File]) -> str:
        requests = [(file.handle, file.prompt.text) for file in uploaded]
        try:
            name = _retrying(self._publish, "送出批次", adapter.submit_batch, requests,
                             f"transcription-{self._batch_id[:8]}")
        except RunModeClosedError:
            raise
        except Exception as e:
            raise _BatchError.because("送出批次失敗", e) from e
        logger.info(f"批次已送出: {name}（{len(uploaded)} 個檔案）")
        return name

    def _save_submitted(self, name: str, uploaded: List[_File]) -> None:
        with SessionLocal() as db:
            self._jobs.update_job(db, self._batch_id, {"gemini_job_name": name}, commit=False)
            for index, file in enumerate(uploaded):
                self._jobs.update_file(db, file.lifecycle.task_uuid, {
                    "request_index": index,
                    "speech_view_json": json.dumps(file.view.serialized()),
                    "silences_json": json.dumps(file.view.serialized_silences()) if file.view else None,
                }, commit=False)
            self._jobs.move(db, self._batch_id, BatchState.POLLING, commit=False)
            db.commit()

    def _fail_batch(self, text: str) -> None:
        if self._created and not _any_unfinished([file.lifecycle.task_uuid for file in self._files]):
            try:
                with SessionLocal() as db:
                    self._jobs.move(db, self._batch_id, BatchState.FAILED)
            except Exception as e:
                logger.error(f"批次 {self._batch_id} 無法記成失敗: {without_db_details(e)}")
        self._publish(text, TaskStatus.BATCH_COMPLETED)


@dataclass(frozen=True)
class _Submitted:
    request_index: int
    task_uuid: str
    file_uid: str
    duration: float
    file_path: Optional[str]
    timeline: SpeechTimeline
    silences: Optional[Tuple[Span, ...]]

    def known_silences(self) -> Tuple[Span, ...]:
        if self.silences is None:
            return self.timeline.cut_silences(self.duration)
        return self.silences
    status: str


def _resumed(file: _Submitted) -> Optional[TaskLifecycle]:
    return TaskLifecycle.resume(file.task_uuid, file_path=file.file_path, duration=file.duration)


class _Watch:
    def __init__(self, batch_id: str, publish: Publish,
                 lifecycle_of: Callable[[_Submitted], Optional[TaskLifecycle]], *,
                 started_at: float):
        self._batch_id = batch_id
        self._publish = publish
        self._lifecycle_of = lifecycle_of
        self._started_at = started_at
        self._jobs = BatchJobRepository()

    def until_done(self, adapter: BatchProvider, name: str, label: str) -> BatchStatus:
        try:
            status = self._poll(adapter, name, label)
        except RunModeClosedError:
            raise
        except Exception as e:
            interrupted = _Interrupted.because("查詢批次狀態失敗", e)
            self._end_files(lambda file: interrupted, failure=f"批次失敗: {interrupted}")
            raise interrupted from e
        logger.info(f"批次 {self._batch_id} 結束，狀態: {status.state}")
        return status

    def store_results(self, status: BatchStatus) -> None:
        self._end_files(lambda file: _result_of(status, file),
                        failure=None if status.succeeded else _failed_state(status))

    def _poll(self, adapter: BatchProvider, name: str, label: str) -> BatchStatus:
        interval = FIRST_POLL_SECONDS
        while True:
            status = _retrying(self._report, "查詢批次狀態", adapter.poll_batch, name)
            if status.done:
                return status
            waited = int(time.time() - self._started_at)
            logger.info(f"批次 {self._batch_id} 還在處理，已等待 {waited} 秒，狀態: {status.state}")
            self._report(f"{label} 處理中")
            run_mode.wait(interval)
            interval = min(interval * 1.5, MAX_POLL_SECONDS)

    def _report(self, text: str) -> None:
        self._beat()
        self._publish(text)

    def _beat(self) -> None:
        try:
            with SessionLocal() as db:
                self._jobs.touch(db, self._batch_id)
        except Exception as e:
            logger.error(f"批次 {self._batch_id} 無法記下心跳: {without_db_details(e)}")

    def _end_files(self, outcome_of: Callable[[_Submitted], FileOutcome], *,
                   failure: Optional[str]) -> None:
        with SessionLocal() as db:
            submitted = _submitted(self._jobs.files(db, self._batch_id))
        self._publish(failure or "整理結果中")
        completed, all_recorded = 0, True
        for file in submitted:
            run_mode.raise_if_closing()
            self._beat()
            try:
                lifecycle = self._lifecycle_of(file)
            except Exception as e:
                logger.error(
                    f"批次 {self._batch_id} 的 {file.file_uid} 接不回任務: {without_db_details(e)}")
                all_recorded &= file.status == TaskStatus.COMPLETED
                continue
            if file.status == TaskStatus.COMPLETED:
                completed += 1
                continue
            if lifecycle is None:
                logger.warning(f"批次 {self._batch_id} 的 {file.file_uid} 找不到任務，記成失敗")
                _record_status(self._batch_id, file.task_uuid, TaskStatus.FAILED)
                continue
            try:
                outcome = outcome_of(file)
            except Exception as e:
                outcome = _BatchError.because("取不出這個檔案的結果", e)
            lifecycle.progress.report(f"整理結果中 {file.request_index + 1}/{len(submitted)}")
            if _end_file(self._batch_id, lifecycle, outcome) is not None:
                completed += 1
            all_recorded &= lifecycle.outcome_recorded
        if not all_recorded:
            run_mode.raise_if_closing()
            raise TaskDatabaseError("有檔案的結果沒有寫進任務紀錄")
        with SessionLocal() as db:
            self._jobs.move(db, self._batch_id,
                            BatchState.FAILED if failure else BatchState.COMPLETED)
        logger.info(f"批次 {self._batch_id}: {completed}/{len(submitted)} 個檔案完成，"
                    f"耗時 {time.time() - self._started_at:.1f} 秒")
        self._publish(failure or "完成", TaskStatus.BATCH_COMPLETED)


def _end_file(batch_id: str, lifecycle: TaskLifecycle, outcome: FileOutcome) -> Optional[dict]:
    result = lifecycle.end(outcome)
    if result is not None or not _any_unfinished([lifecycle.task_uuid]):
        _record_status(batch_id, lifecycle.task_uuid,
                       TaskStatus.COMPLETED if result is not None else TaskStatus.FAILED)
    return result


def _any_unfinished(task_uuids: Sequence[str]) -> bool:
    records = TranscriptionLogRepository()
    try:
        with SessionLocal() as db:
            return any(records.current_status(db, task_uuid) in UNFINISHED for task_uuid in task_uuids)
    except Exception as e:
        logger.error(f"讀不到任務紀錄，當成還沒結束: {without_db_details(e)}")
        return True


def _record_status(batch_id: str, task_uuid: str, status: TaskStatus) -> None:
    try:
        with SessionLocal() as db:
            BatchJobRepository().update_file(db, task_uuid, {"status": status})
    except Exception as e:
        logger.error(f"批次 {batch_id} 無法記下任務 {task_uuid} 的結果狀態: {without_db_details(e)}")


def _submitted(rows: Sequence[BatchFile]) -> List[_Submitted]:
    sent = sorted((row for row in rows if row.request_index is not None),
                  key=lambda row: row.request_index)
    return [_Submitted(
        request_index=row.request_index,
        task_uuid=str(row.task_uuid),
        file_uid=row.file_uid,
        duration=row.audio_duration_seconds or 0.0,
        file_path=row.file_path,
        timeline=SpeechTimeline.from_serialized(json.loads(row.speech_view_json or "[]")),
        silences=_stored_silences(row),
        status=row.status,
    ) for row in sent]


def _stored_silences(row: BatchFile) -> Optional[Tuple[Span, ...]]:
    stored = cast(Optional[str], row.silences_json)
    return None if stored is None else silences_from_serialized(json.loads(stored))


def _result_of(status: BatchStatus, file: _Submitted) -> FileOutcome:
    if not status.succeeded:
        return _BatchError(ErrorCode.BATCH_FAILED, _failed_state(status))
    if file.request_index >= len(status.results):
        return _BatchError(ErrorCode.BATCH_FAILED, "供應商沒有回傳這個檔案的結果")
    result = status.results[file.request_index]
    if not result.success:
        return result
    try:
        segments = file.timeline.in_original_order(result.segments)
    except Exception as e:
        return result.model_copy(update={
            "success": False, "segments": [], "text": f"結果放不回原音檔的時間軸: {e}"})
    tail = tail_loss.tail_loss_from(segments, start=0.0, end=file.duration,
                                    silences=file.known_silences())
    return result.model_copy(update={"segments": segments, "tail_loss_from": tail})


def _failed_state(status: BatchStatus) -> str:
    return f"批次失敗，狀態: {status.state}"


def _retrying(publish: Publish, step: str, call: Callable[..., T], *args: Any) -> T:
    retries = get_settings().transient_error_retries
    retry = 0
    while True:
        run_mode.raise_if_closing()
        try:
            return call(*args)
        except TransientError as error:
            if retry >= retries:
                raise
            retry += 1
            seconds = error.wait_seconds(retry)
            logger.warning(f"{step}遇到暫時錯誤（{error.reason or error}），{seconds:g} 秒後第 "
                           f"{retry} 次重試（最多 {retries} 次）: {error}")
            publish(error.retry_text(retry))
            run_mode.wait(seconds)


def _files(params: BatchTranscriptionTaskParams) -> List[_File]:
    files = []
    for seq, item in enumerate(params.files):
        prompt = _prompt(item, params)
        files.append(_File(seq, item, prompt,
                           TaskLifecycle(str(uuid.uuid4()), _task(item, params, prompt))))
    return files


def _prompt(item: BatchFileItemParams, params: BatchTranscriptionTaskParams) -> Prompt:
    return Prompt.plain(build_prompt(
        source_lang=item.source_lang or params.source_lang,
        target_lang=item.target_lang or params.target_lang,
        speaker_count=_speaker_count(item, params),
        template=params.prompt_template,
        supplement=item.prompt or params.prompt,
    ))


def _task(item: BatchFileItemParams, params: BatchTranscriptionTaskParams, prompt: Prompt) -> Task:
    return Task(
        file_path=item.file_path,
        file_uid=item.file_uid,
        client_id=params.batch_id,
        original_filename=item.original_filename,
        provider=params.provider,
        model=params.model,
        source_lang=item.source_lang or params.source_lang,
        speaker_count=_speaker_count(item, params),
        target_lang=item.target_lang or params.target_lang,
        session_id=params.session_id or params.batch_id,
        batch_id=params.batch_id,
        prompt=prompt,
        recorded_at=item.recorded_at,
        file_modified_at=item.file_modified_at,
    )


def _speaker_count(item: BatchFileItemParams, params: BatchTranscriptionTaskParams) -> SpeakerCount:
    return params.speaker_count if item.speaker_count is None else item.speaker_count


def _create_record(db: Session, params: BatchTranscriptionTaskParams, files: Sequence[_File], *,
                   run_id: Optional[str], file_status: TaskStatus = TaskStatus.PROCESSING) -> None:
    job = BatchJob(
        batch_id=params.batch_id,
        task_params_json=json.dumps({
            "model": params.model,
            "provider": params.provider,
            "source_lang": params.source_lang,
            "target_lang": params.target_lang,
            "prompt": build_prompt(
                source_lang=params.source_lang,
                target_lang=params.target_lang,
                speaker_count=params.speaker_count,
                template=params.prompt_template,
                supplement=params.prompt,
            ),
        }),
        celery_task_id=run_id,
        file_count=len(files),
        session_id=params.session_id or params.batch_id,
    )
    BatchJobRepository().create_job(db, job, [BatchFile(
        task_uuid=uuid.UUID(file.lifecycle.task_uuid),
        batch_id=params.batch_id,
        seq=file.seq,
        file_uid=file.item.file_uid,
        original_filename=file.item.original_filename,
        file_path=file.item.file_path,
        status=file_status,
    ) for file in files])


def _publisher(batch_id: str, run_id: str) -> Publish:
    def publish(text: str, status_code: TaskStatus = TaskStatus.PROCESSING) -> None:
        publish_status(batch_id, run_id, text, status_code=status_code,
                       extra={"batch_id": batch_id})
    return publish
