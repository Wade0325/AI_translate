"""等語言模型回覆時不開著資料庫的連線，不然使用者的校正會被卡住。"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import suppress
from dataclasses import asdict
from datetime import datetime
from typing import Any, Callable, List, Optional, Sequence, TypeVar, cast

from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import language_model
from app.core.error_codes import ErrorCode, TaskFailedError
from app.database.models import MinutesOutput
from app.database.session import SessionLocal
from app.language_model import LanguageModel, LanguageModelCancelled, LanguageModelNotOpen, Message
from app.meetings import prompts
from app.meetings.items import MinutesStatus, Step
from app.meetings.merging import Reader, merged
from app.meetings.transcript import FIRST_PASS, Language, Segment, Transcript, chunks, read, written_language
from app.repositories.meeting_repository import MeetingRepository
from app.runtime import keep_awake, run_mode
from app.runtime.run_mode import RunModeClosedError
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

Format = TypeVar("Format", bound=BaseModel)


class _Gone(Exception):
    pass


def stop(minutes_ids: Sequence[uuid.UUID]) -> None:
    for minutes_id in minutes_ids:
        run_mode.get().request_cancel(str(minutes_id))


def organize(minutes_id: uuid.UUID) -> None:
    """語言模型沒有開時改回等著，把例外往外拋：後面的也整理不了。刪掉其中一個檔案時，同一版會停下再重做，
    叫停的可能晚一步、停到重做的那一次，所以停下時還是「整理中」的也改回等著。
    """
    began = time.monotonic()
    result = MinutesStatus.COMPLETED
    release = keep_awake.hold()
    try:
        _try_twice(minutes_id)
    except (_Gone, LanguageModelCancelled):
        _record(minutes_id, lambda db: MeetingRepository.wait_again(db, minutes_id))
        logger.info(f"會議紀錄 {minutes_id}：取消了，或檔案、會議刪掉了，停下")
        return
    except LanguageModelNotOpen:
        _record(minutes_id, lambda db: MeetingRepository.wait_again(db, minutes_id))
        logger.info(f"會議紀錄 {minutes_id}：語言模型沒有開，等它打開再從頭整理")
        raise
    except RunModeClosedError:
        raise
    except Exception as e:
        result, error_code = MinutesStatus.FAILED, _error_code(e)
        logger.error(f"會議紀錄 {minutes_id}：整理失敗（{error_code}，{type(e).__name__}）")
        _record(minutes_id, lambda db: MeetingRepository.fail(db, minutes_id, error_code))
    finally:
        release()
        with suppress(RunModeClosedError):
            run_mode.get().clear_cancel(str(minutes_id))
    logger.info(f"會議紀錄 {minutes_id}：{result}，{time.monotonic() - began:.0f} 秒")


def _try_twice(minutes_id: uuid.UUID) -> None:
    try:
        return _Organizing(minutes_id).run()
    except (_Gone, LanguageModelCancelled, LanguageModelNotOpen, RunModeClosedError):
        raise
    except Exception as e:
        logger.warning(f"會議紀錄 {minutes_id}：第一次沒有整理成（{_error_code(e)}，{type(e).__name__}），再試一次")
    _Organizing(minutes_id).run()


def _record(minutes_id: uuid.UUID, write: Callable[[Session], None]) -> None:
    try:
        with SessionLocal() as db:
            write(db)
    except SQLAlchemyError as e:
        logger.error(f"會議紀錄 {minutes_id}：記不下結果（{type(e).__name__}）")


def _error_code(error: Exception) -> ErrorCode:
    if isinstance(error, TaskFailedError):
        return error.failure.code
    return ErrorCode.DATABASE if isinstance(error, SQLAlchemyError) else ErrorCode.INTERNAL


class _Organizing:
    def __init__(self, minutes_id: uuid.UUID):
        self._id = minutes_id

    def run(self) -> None:
        transcript, language = self._start()
        reader = Reader(transcript)
        model = language_model.current()
        if model is None:
            raise LanguageModelNotOpen()
        found = []
        parts = chunks(transcript.segments, FIRST_PASS)
        for seq, chunk in enumerate(parts):
            reply = self._ask(model, Step.EXTRACTION, prompts.extraction(transcript, chunk, language),
                              prompts.Extraction, seq=seq, chunk=chunk)
            found.append(reader.items(reply, chunk))
        items = merged(found)
        sentences = []
        if items:
            reply = self._ask(model, Step.SUMMARY, prompts.summary(items, language), prompts.Summary)
            sentences = reader.summary(reply, items)
        with SessionLocal() as db:
            if not MeetingRepository.complete(db, self._id, [*sentences, *items]):
                raise _Gone()
        logger.info(f"會議紀錄 {self._id}：{len(transcript.segments)} 個片段分 {len(parts)} 塊，整理出 {len(items)} 項")

    def _start(self) -> tuple[Transcript, Language]:
        with SessionLocal() as db:
            meeting = MeetingRepository.start(db, self._id)
            if meeting is None:
                raise _Gone()
            transcript = read(db, cast(datetime, meeting.held_at),
                              MeetingRepository.logs(db, cast(uuid.UUID, meeting.id)))
            language = written_language(segment.text for segment in transcript.segments)
            MeetingRepository.still_organizing(
                db, self._id, prompt_version=prompts.PROMPT_VERSION, language=language,
                chunking=json.dumps({Step.EXTRACTION: asdict(FIRST_PASS)}))
            MeetingRepository.add_sources(db, self._id, transcript.task_uuids, transcript.participants)
            db.commit()
        return transcript, language

    def _ask(self, model: LanguageModel, step: Step, messages: List[Message], reply_format: type[Format], *,
             seq: int = 0, chunk: Optional[Sequence[Segment]] = None) -> Format:
        reply = model.ask(messages, reply_format, cancelled=self._cancelled)
        span: dict[str, Any] = {} if not chunk else {
            "first_task_uuid": chunk[0].task_uuid, "first_seg_key": chunk[0].seg_key,
            "last_task_uuid": chunk[-1].task_uuid, "last_seg_key": chunk[-1].seg_key}
        with SessionLocal() as db:
            if not MeetingRepository.still_organizing(db, self._id, language_model=reply.model):
                raise _Gone()
            db.add(MinutesOutput(minutes_id=self._id, step=step, seq=seq, raw=reply.raw, **span))
            db.commit()
        return reply.value

    def _cancelled(self) -> bool:
        return run_mode.get().is_cancel_requested(str(self._id))
