from __future__ import annotations

import threading
import time
import traceback
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional, Union, cast

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core import speaker_count as speakers
from app.core.config import get_settings
from app.core.default_prompt import Prompt
from app.core.speaker_count import SpeakerCount
from app.core.error_codes import ErrorCode, Failure, TaskFailedError, describe
from app.core.task_status import TaskStatus
from app.database.session import SessionLocal, without_db_details
from app.exceptions import TranscriptionCancelledError
from app.provider.base import ModelCapabilities, ProgressAndCancel
from app.provider.registry import UnsupportedModelError, model_capabilities
from app.repositories.correction_repository import CorrectionRepository
from app.repositories.transcript_segment_repository import TranscriptSegmentRepository
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.runtime import run_mode
from app.runtime.run_mode import publish_status
from app.services import audio_store, environment_manifest, output_format
from app.services.calculator.models import CalculationItem
from app.services.calculator.service import CalculatorService
from app.services.transcription.models import TranscriptionResponse, TranscriptionTaskResult
from app.utils.audio import get_audio_duration
from app.utils.logger import setup_logger
from app.utils.paths import is_temp_upload

logger = setup_logger(__name__)

Transcribe = Callable[[Path, ProgressAndCancel], TranscriptionTaskResult]


@dataclass(frozen=True)
class Task:
    file_path: Optional[str]
    file_uid: str
    client_id: str
    original_filename: str
    provider: str
    model: str
    source_lang: str
    speaker_count: Optional[SpeakerCount]
    target_lang: Optional[str] = None
    session_id: Optional[str] = None
    batch_id: Optional[str] = None
    prompt: Optional[Prompt] = None
    multi_speaker: Optional[bool] = None
    device: Optional[str] = None
    recorded_at: Optional[datetime] = None
    file_modified_at: Optional[datetime] = None
    has_record: bool = False

    @property
    def speaker_labels(self) -> output_format.SpeakerLabels:
        return output_format.speaker_labels_for(self.speaker_count, self.multi_speaker)


@dataclass(frozen=True)
class _Outcome:
    status: TaskStatus
    text: str
    broadcast_result: Optional[dict] = None
    error: Optional[Exception] = None
    return_value: Optional[dict] = None
    failure: Optional[Failure] = None


_COMPLETED_TEXT = "完成"
CANCELLED_TEXT = "已取消"


def _failed_text(detail: Optional[str]) -> str:
    return f"任務失敗: {detail}" if detail else "任務失敗"


def _cancelled() -> _Outcome:
    return _Outcome(TaskStatus.CANCELLED, CANCELLED_TEXT, return_value={"cancelled": True})


def _failed(failure: Failure, error: Exception) -> _Outcome:
    return _Outcome(TaskStatus.FAILED, _failed_text(failure.detail), error=error, failure=failure)


@contextmanager
def best_effort(step: str, task_uuid) -> Iterator[None]:
    try:
        yield
    except Exception as e:
        logger.warning(f"{step}失敗 (task={task_uuid}): {without_db_details(e)}")


class _Submissions:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last = datetime.min

    @contextmanager
    def next(self) -> Iterator[datetime]:
        """Windows 的時鐘一格約 15.6 毫秒，連續送出的任務會讀到同一個時間。"""
        with self._lock:
            self._last = max(datetime.now(), self._last + timedelta(microseconds=1))
            yield self._last


_submissions = _Submissions()


class TaskLifecycle:
    def __init__(self, task_uuid: str, task: Task, *, duration: float = 0.0,
                 started_at: Optional[float] = None, environment: Optional[Dict[str, Any]] = None):
        self._task_uuid = task_uuid
        self._task = task
        self._input = _resolve_input(task.file_path, task_uuid)
        self._started_at = time.time() if started_at is None else started_at
        self._duration = duration
        self._environment = environment
        self._started: Optional[dict] = None
        self._deleted = False
        self._outcome_recorded = True
        self._records = TranscriptionLogRepository()
        self._status_text = ""
        self._notice: Optional[str] = None
        self._transcribed_seconds: Optional[float] = None
        self._progress = ProgressAndCancel(
            self._report, self._cancel_requested, self._set_notice, self._transcribed_to)

    @classmethod
    def resume(cls, task_uuid: str, *, file_path: Optional[str],
               duration: float) -> Optional[TaskLifecycle]:
        try:
            with SessionLocal() as db:
                record = TranscriptionLogRepository().get(db, task_uuid)
        except SQLAlchemyError as e:
            raise without_db_details(e) from None
        if record is None:
            return None
        task = Task(
            file_path=file_path,
            file_uid=record.file_uid or "",
            client_id=record.batch_id or record.file_uid or "",
            original_filename=record.original_filename or "",
            provider=record.provider or "",
            model=record.model_used or "",
            source_lang=record.source_language or "",
            speaker_count=speakers.from_column(cast(Optional[str], record.speaker_count)),
            target_lang=record.target_language,
            session_id=record.session_id,
            batch_id=record.batch_id,
            multi_speaker=cast(Optional[bool], record.multi_speaker),
            has_record=True,
        )
        return cls(str(task_uuid), task, duration=duration,
                   started_at=record.began_at.timestamp() if record.began_at else None,
                   environment=environment_manifest.from_record(
                       cast(Optional[str], record.transcription_environment)))

    @property
    def task_uuid(self) -> str:
        return self._task_uuid

    @property
    def progress(self) -> ProgressAndCancel:
        return self._progress

    @property
    def duration(self) -> float:
        return self._duration

    @property
    def outcome_recorded(self) -> bool:
        return self._outcome_recorded

    def queue(self, hand_over: Callable[[], None]) -> None:
        try:
            with _submissions.next() as submitted_at:
                with SessionLocal() as db:
                    self._records.insert_log(db, {
                        "task_uuid": self._task_uuid, "status": TaskStatus.QUEUED,
                        "request_timestamp": submitted_at, **self._record_fields()})
                hand_over()
        except BaseException:
            self._withdraw()
            raise

    def run(self, transcribe: Transcribe) -> dict:
        outcome = self._to_the_end(lambda db: self._attempt(db, transcribe))
        if outcome.error is not None:
            raise outcome.error
        return outcome.return_value or {}

    def start(self) -> None:
        try:
            with SessionLocal() as db:
                self._start(db)
        except SQLAlchemyError as e:
            raise without_db_details(e) from None

    def end(self, result: Union[TranscriptionTaskResult, Exception]) -> Optional[dict]:
        if isinstance(result, Exception):
            error = result
            outcome = self._to_the_end(lambda db: self._failed_attempt(db, error))
        else:
            outcome = self._to_the_end(lambda db: self._conclude(db, result))
        return outcome.broadcast_result if outcome.status == TaskStatus.COMPLETED else None

    def abandon(self, *, cancelled: bool, detail: Optional[str] = None) -> None:
        with SessionLocal() as db:
            if not cancelled:
                with best_effort("收拾沒有做完的任務", self._task_uuid):
                    self._interrupt(db, detail)
                return
            try:
                self._cancel_before_start(db)
            except Exception as e:
                logger.error(
                    f"任務 {self._task_uuid} 無法更新任務紀錄: {without_db_details(e)}")
            finally:
                self._finish(db)

    def _to_the_end(self, step: Callable[[Session], _Outcome]) -> _Outcome:
        outcome: Optional[_Outcome] = None
        with SessionLocal() as db:
            try:
                outcome = step(db)
            except Exception as e:
                error = without_db_details(e)
                logger.error(f"任務 {self._task_uuid} 無法更新任務紀錄: {error}")
                outcome = _failed(describe(error), error)
                self._outcome_recorded = False
            finally:
                # Docker 模式的 gevent 丟 GreenletExit，不是 Exception
                self._finish(db)
        if not self._deleted:
            self._announce(outcome)
        return outcome

    def _attempt(self, db: Session, transcribe: Transcribe) -> _Outcome:
        try:
            if self._progress.cancel_requested() or not self._start(db):
                return self._cancel_before_start(db)
            result = transcribe(self._input, self._progress)
        except Exception as e:
            return self._failed_attempt(db, e)
        return self._conclude(db, result)

    def _conclude(self, db: Session, result: TranscriptionTaskResult) -> _Outcome:
        try:
            if self._progress.cancel_requested():
                return self._cancel(db, result)
            if not result.success:
                raise TaskFailedError(result.error_code or ErrorCode.INTERNAL, result.text)
            if not result.segments:
                raise TaskFailedError(result.error_code or ErrorCode.NO_TRANSCRIPT, result.text)
            return self._complete(db, result)
        except Exception as e:
            self._outcome_recorded = not isinstance(e, SQLAlchemyError)
            return self._failed_attempt(db, e, usage=result)

    def _failed_attempt(self, db: Session, error: Exception,
                        usage: Optional[TranscriptionTaskResult] = None) -> _Outcome:
        # 失敗的寫入可能讓 session 停在 pending rollback
        db.rollback()
        if isinstance(error, TranscriptionCancelledError):
            return self._cancel(db, error.billed_usage)
        if self._progress.cancel_requested():
            return self._cancel(db, usage)
        return self._fail(db, without_db_details(error), usage)

    def _start(self, db: Session) -> bool:
        task = self._task
        self._environment = self._describe_environment()
        self._started = self._started_fields()
        kept = CorrectionRepository.touched_by_user(db, self._task_uuid)
        started = self._records.start_log(
            db, self._task_uuid, {"status": TaskStatus.PROCESSING, **({} if kept else self._started)},
            started_at=datetime.now(), new_record=None if task.has_record else self._record_fields())
        if not started:
            return False
        if task.session_id:
            logger.info(
                f"TranscriptionLog started session_id={task.session_id} file_uid={task.file_uid}")
        else:
            logger.warning(f"TranscriptionLog missing session_id file_uid={task.file_uid}")
        logger.info(f"Transcription task started. Task ID: {self._task_uuid}")

        self._progress.report("準備中")
        self._duration = get_audio_duration(self._input) or 0.0
        if self._duration > 0:
            logger.info(
                f"Audio file {self._input.name} for task {self._task_uuid}: "
                f"{self._duration:.2f} seconds")
        else:
            logger.warning(f"Could not read audio duration for {self._input.name}.")
        return True

    def _complete(self, db: Session, result: TranscriptionTaskResult) -> _Outcome:
        logger.info(
            f"Transcription complete. Task ID: {self._task_uuid}. "
            f"Tokens used: {result.total_tokens:,}")
        if result.tail_loss_from is not None:
            logger.warning(f"任務 {self._task_uuid} 可能掉尾：原音檔 {result.tail_loss_from:.1f} 秒"
                           f"之後可能沒有轉錄到（音檔長 {self._duration:.1f} 秒）")

        self._progress.report("整理結果中")
        labels = self._task.speaker_labels
        transcripts = output_format.for_result(result, speaker_labels=labels).model_dump()

        self._progress.report("計算費用中")
        elapsed = self._elapsed()
        tokens, cost = self._price(result, elapsed)

        # 這個 UPDATE 也鎖住任務紀錄到 commit 為止；記校正紀錄之前也鎖同一列
        # （app.repositories.correction_repository 的 _lock_task），下面判斷時才不會漏掉剛記下的校正紀錄。
        # 標確認狀態的寫入也要先鎖這一列，才同樣不會漏掉
        completed = self._records.update_log_unless_cancelled(db, self._task_uuid, {
            **self._records.finished_fields(TaskStatus.COMPLETED),
            "audio_duration_seconds": self._duration,
            "processing_time_seconds": elapsed,
            "total_tokens": tokens,
            "cost": cost,
            "service_tier_used": result.service_tier_used or "standard",
        }, commit=False)
        if not completed and self._is_record_cancelled(db):
            return self._cancel(db, result)
        kept: Optional[dict] = None
        if completed:
            if CorrectionRepository.touched_by_user(db, self._task_uuid):
                kept = self._keep_previous_transcript(db)
            else:
                self._save_transcript(db, result)
            db.commit()
            logger.info(f"Task status updated to COMPLETED. Task ID: {self._task_uuid}")
        else:
            logger.warning(f"找不到任務紀錄（可能在處理中被刪掉了）: {self._task_uuid}")
            self._deleted = self._task.has_record

        response = kept or _completed_response(
            self._task_uuid, transcripts, tokens=tokens, cost=cost, model=self._task.model,
            source_language=self._task.source_lang, duration=self._duration,
            speaker_count=output_format.speakers_in_output(result.segments, labels),
            selected_speaker_count=self._task.speaker_count, tail_loss_from=result.tail_loss_from)
        return _Outcome(TaskStatus.COMPLETED, _COMPLETED_TEXT, broadcast_result=response,
                        return_value={"raw_lrc_text": response["transcripts"]["lrc"]})

    def _cancel(self, db: Session, usage: Optional[TranscriptionTaskResult] = None) -> _Outcome:
        logger.info(f"Transcription task {self._task_uuid} cancelled by user.")
        record = self._records.update_log(
            db, self._task_uuid, {**self._cancelled_fields(), **self._usage(usage)})
        self._deleted = record is None
        return _cancelled()

    def _cancel_before_start(self, db: Session) -> _Outcome:
        logger.info(
            f"任務 {self._task_uuid} 在啟動前已被取消 (file_uid={self._task.file_uid})")
        self._end_abandoned(db, self._cancelled_fields())
        return _cancelled()

    def _interrupt(self, db: Session, detail: Optional[str]) -> None:
        status = self._records.current_status(db, self._task_uuid) if self._task.has_record else TaskStatus.QUEUED
        self._deleted = status is None
        retained = self._finish(db)
        if (self._task.has_record and audio_store.enabled() and not retained
                and self._input is not None and _is_upload(self._input)):
            logger.warning(f"任務 {self._task_uuid} 的錄音沒有保留成，下次啟動再收拾")
            return
        if retained:
            audio_store.restart_retention(retained)
        detail = detail or ("應用程式在轉錄途中關閉或重新啟動了，任務沒有做完" if status == TaskStatus.PROCESSING
                            else "應用程式關閉時任務還在排隊，沒有開始轉錄")
        logger.warning(f"任務 {self._task_uuid} 沒有做完就停了: {detail}")
        self._end_abandoned(db, {
            **self._records.finished_fields(TaskStatus.FAILED),
            **Failure(ErrorCode.INTERRUPTED, detail).fields(),
            **({"audio_filename": retained} if retained else {}),
        })

    def _end_abandoned(self, db: Session, fields: dict) -> None:
        if not self._task.has_record:
            self._records.insert_log(db, {"task_uuid": self._task_uuid, **self._record_fields(), **fields})
        elif not self._records.update_log_unless_cancelled(db, self._task_uuid, fields):
            self._deleted = self._records.current_status(db, self._task_uuid) is None

    def _withdraw(self) -> None:
        withdrawn = False
        with best_effort("收掉排隊中的任務紀錄", self._task_uuid), SessionLocal() as db:
            withdrawn = self._records.withdraw_queued(db, self._task_uuid)
        if withdrawn and self._input is not None:
            with best_effort("清理暫存音檔", self._task_uuid):
                audio_store.delete_temporary_files(self._input.name)

    def _fail(self, db: Session, error: Exception,
              usage: Optional[TranscriptionTaskResult] = None) -> _Outcome:
        logger.error(
            f"Transcription task failed for log ID: {self._task_uuid}\n"
            f"{''.join(traceback.format_exception(error))}")
        failure = describe(error)
        failed = self._records.update_log_unless_cancelled(db, self._task_uuid, {
            **self._records.finished_fields(TaskStatus.FAILED),
            **failure.fields(),
            "processing_time_seconds": self._elapsed(),
            **self._usage(usage),
        })
        if not failed and self._is_record_cancelled(db):
            return self._cancel(db, usage)
        self._deleted = not failed and self._task.has_record
        return _failed(failure, error)

    def _finish(self, db: Session) -> Optional[str]:
        retained = None
        deleted = self._deleted
        if self._input is not None and not deleted:
            with best_effort("保留音檔", self._task_uuid):
                retained = audio_store.retain(self._input, self._task_uuid)
        if retained:
            with best_effort("記下保留音檔", self._task_uuid):
                # 失敗的寫入可能讓 session 停在 pending rollback
                db.rollback()
                record = self._records.update_log(db, self._task_uuid, {"audio_filename": retained})
                had_record = self._task.has_record or self._started is not None
                deleted = had_record and record is None
        if retained and deleted:
            audio_store.delete(retained)
            retained = None

        if self._input is not None:
            not_kept = audio_store.enabled() and not deleted and not retained
            if not_kept:
                logger.warning(
                    f"音檔沒保留成，上傳檔留在暫存區 (task={self._task_uuid}): {self._input}")
            with best_effort("清理暫存音檔", self._task_uuid):
                audio_store.delete_temporary_files(self._input.name, keep_upload=not_kept)
        with best_effort("清除取消旗標", self._task_uuid), suppress(run_mode.RunModeClosedError):
            run_mode.get().clear_cancel(self._task_uuid)
        return retained

    def _report(self, text: str) -> None:
        self._status_text = text
        self._publish(text, TaskStatus.PROCESSING, notice=self._notice)

    def _set_notice(self, text: Optional[str]) -> None:
        self._notice = text

    def _transcribed_to(self, seconds: float) -> None:
        if self._duration <= 0:
            return
        seconds = min(seconds, self._duration)
        before = self._transcribed_seconds
        if before is not None and seconds <= before:
            return
        self._transcribed_seconds = seconds
        if before is None or self._percent(seconds) > self._percent(before):
            self._report(self._status_text)

    def _percent(self, seconds: float) -> int:
        return int(100 * seconds / self._duration)

    def _cancel_requested(self) -> bool:
        return run_mode.get().is_cancel_requested(self._task_uuid)

    def _announce(self, outcome: _Outcome) -> None:
        self._publish(outcome.text, outcome.status, outcome.broadcast_result, outcome.failure)

    def _publish(self, text: str, status: TaskStatus, result: Optional[dict] = None,
                 failure: Optional[Failure] = None, *, notice: Optional[str] = None) -> None:
        task = self._task
        fields: Dict[str, Any] = {"batch_id": task.batch_id} if task.batch_id else {}
        if failure is not None:
            fields.update(failure.fields())
        if status == TaskStatus.PROCESSING:
            fields["progress_notice"] = notice
            fields["progress_seconds"] = self._transcribed_seconds
            fields["progress_total_seconds"] = None if self._transcribed_seconds is None else self._duration
        publish_status(
            task.client_id,
            self._task_uuid,
            text,
            status_code=status,
            file_uid=task.file_uid,
            result_data=result,
            extra=fields or None,
        )

    def _record_fields(self) -> dict:
        task = self._task
        return {
            "original_filename": task.original_filename,
            "model_used": task.model,
            "source_language": task.source_lang,
            "speaker_count": speakers.to_column(task.speaker_count),
            "provider": task.provider,
            "target_language": task.target_lang,
            "is_batch": task.batch_id is not None,
            "batch_id": task.batch_id,
            "session_id": task.session_id,
            "file_uid": task.file_uid,
            "upload_filename": Path(task.file_path).name if task.file_path else None,
            "recorded_at": task.recorded_at,
            "file_modified_at": task.file_modified_at,
        }

    def _started_fields(self) -> dict:
        prompt = self._task.prompt
        capabilities = self._capabilities()
        reads_prompt = capabilities is not None and capabilities.accepts_prompt
        return {
            "transcription_environment": environment_manifest.to_record(self._environment),
            "sent_prompt": prompt.recorded if prompt and reads_prompt else None,
            "user_supplied_text_attached": bool(prompt and prompt.user_text_attached),
        }

    def _describe_environment(self) -> Optional[Dict[str, Any]]:
        task = self._task
        try:
            return environment_manifest.for_task(task.provider, task.model, task.device)
        except Exception as e:
            logger.warning(f"任務 {self._task_uuid} 記不下轉錄環境: {e}")
            return None

    def _transcript_source_fields(self, result: TranscriptionTaskResult) -> dict:
        fields = dict(self._started or {})
        if self._environment is not None and result.model_versions:
            self._environment = environment_manifest.with_model_versions(
                self._environment, result.model_versions)
            fields["transcription_environment"] = environment_manifest.to_record(self._environment)
        return fields

    def _cancelled_fields(self) -> dict:
        return {
            "status": TaskStatus.CANCELLED,
            "error_message": "使用者取消任務",
            "processing_time_seconds": self._elapsed(),
            "completed_at": datetime.now(),
        }

    def _is_record_cancelled(self, db: Session) -> bool:
        return self._records.current_status(db, self._task_uuid) == TaskStatus.CANCELLED

    def _usage(self, result: Optional[TranscriptionTaskResult]) -> dict:
        if result is None or result.total_tokens <= 0:
            return {}
        tokens, cost = self._price(result, self._elapsed())
        return {
            "audio_duration_seconds": self._duration,
            "total_tokens": tokens,
            "cost": cost,
            "service_tier_used": result.service_tier_used or "standard",
        }

    def _price(self, result: TranscriptionTaskResult, elapsed: float) -> tuple[int, float]:
        items = []
        if result.total_tokens > 0:
            items.append(CalculationItem(
                task_name="total_transcription",
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                content_type="audio",
            ))
        metrics = CalculatorService().calculate_metrics(
            items=items,
            model=self._task.model,
            processing_time_seconds=elapsed,
            audio_duration_seconds=self._duration,
        )
        if self._pricing() == "free":
            return metrics.total_tokens, 0.0
        cost = metrics.cost
        discount = _discount(result.service_tier_used)
        if discount is not None:
            cost *= discount
            logger.info(f"處理模式是 {result.service_tier_used}，費用套用 {int(discount * 100)}% 折扣")
        logger.info(f"Metrics calculated. Task ID: {self._task_uuid}. Cost: ${cost:.6f}")
        return metrics.total_tokens, cost

    def _pricing(self) -> str:
        capabilities = self._capabilities()
        return capabilities.pricing if capabilities is not None else "per_token"

    def _capabilities(self) -> Optional[ModelCapabilities]:
        try:
            return model_capabilities(self._task.provider, self._task.model)
        except UnsupportedModelError:
            return None

    def _save_transcript(self, db: Session, result: TranscriptionTaskResult) -> None:
        self._records.update_log_unless_cancelled(db, self._task_uuid, {
            "lrc_content": output_format.frozen_copy(result) or None,
            "tail_loss_from_seconds": result.tail_loss_from,
            **self._transcript_source_fields(result),
        }, commit=False)
        count = TranscriptSegmentRepository.replace_for_task(db, self._task_uuid, result.segments)
        logger.info(f"已寫入 {count} 個轉錄片段 (task={self._task_uuid})")

    def _keep_previous_transcript(self, db: Session) -> dict:
        logger.info(f"任務已有校正紀錄或確認狀態，保留原本的轉錄結果 (task={self._task_uuid})")
        # UPDATE 不更新 session 裡已經載入的物件
        db.expire_all()
        return cast(dict, completed_result(db, self._task_uuid))

    def _elapsed(self) -> float:
        return time.time() - self._started_at


def completed_result(db: Session, task_uuid) -> Optional[dict]:
    record = TranscriptionLogRepository().get(db, task_uuid)
    if record is None or record.status != TaskStatus.COMPLETED:
        return None
    version = output_format.Version.CORRECTED
    transcripts = {fmt.value: output_format.for_task(db, record, fmt, version) or ""
                   for fmt in output_format.OutputFormat}
    return _completed_response(
        record.task_uuid, transcripts, tokens=record.total_tokens or 0, cost=record.cost or 0.0,
        model=record.model_used or "", source_language=record.source_language or "",
        duration=record.audio_duration_seconds or 0.0,
        speaker_count=output_format.speakers_in_task(db, record, version),
        selected_speaker_count=speakers.from_column(cast(Optional[str], record.speaker_count)),
        tail_loss_from=cast(Optional[float], record.tail_loss_from_seconds))


def ended_status(db: Session, task_uuid) -> Optional[dict]:
    record = TranscriptionLogRepository().get(db, task_uuid)
    if record is None:
        return None
    status = cast(str, record.status)
    if status == TaskStatus.COMPLETED:
        return {"status_code": TaskStatus.COMPLETED, "status_text": _COMPLETED_TEXT,
                "result": completed_result(db, task_uuid)}
    if status == TaskStatus.FAILED:
        return failed_status(cast(Optional[str], record.error_code), cast(Optional[str], record.error_message))
    if status == TaskStatus.CANCELLED:
        return {"status_code": TaskStatus.CANCELLED, "status_text": CANCELLED_TEXT}
    return None


def failed_status(error_code: Optional[str], detail: Optional[str]) -> dict:
    return {"status_code": TaskStatus.FAILED, "status_text": _failed_text(detail),
            "error_code": error_code, "error_message": detail}


def _completed_response(task_uuid, transcripts: dict, *, tokens: int, cost: float, model: str,
                        source_language: str, duration: float, speaker_count: int,
                        selected_speaker_count: Optional[SpeakerCount],
                        tail_loss_from: Optional[float]) -> dict:
    response = TranscriptionResponse(
        task_uuid=task_uuid,
        transcripts=transcripts,
        tokens_used=tokens,
        cost=cost,
        model=model,
        source_language=source_language,
        audio_duration_seconds=duration,
        speaker_count=speaker_count,
        selected_speaker_count=selected_speaker_count,
        tail_loss_from_seconds=tail_loss_from,
    ).model_dump()
    response["task_uuid"] = response["task_uuid"].hex
    return response


def _discount(service_tier: Optional[str]) -> Optional[float]:
    settings = get_settings()
    return {"flex": settings.flex_cost_discount,
            "batch": settings.batch_cost_discount}.get(service_tier or "")


def _resolve_input(file_path: Optional[str], task_uuid: str) -> Optional[Path]:
    if not file_path:
        return None
    # 升級時 data 會複製到新的資料夾，批次記的是舊資料夾的路徑，舊資料夾通常還在
    path = get_settings().temp_uploads_path / Path(file_path).name
    if path.exists():
        return path
    retained = audio_store.resolve(f"{task_uuid}{path.suffix.lower()}")
    if retained:
        logger.info(f"輸入檔已不在 temp_uploads，改用保留的音檔: {retained.name}")
        return retained
    return Path(file_path)


def _is_upload(path: Path) -> bool:
    return path.exists() and is_temp_upload(path)
