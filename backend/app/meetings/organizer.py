"""整理一次會議紀錄（#443）：第一遍抽取、合併、摘要，存成一版。

排在本機轉錄的同一條隊伍，一次只做一件（ADR 0016）；整理完不請語言模型讓出顯示卡，下一個本機任務開始前自己會請。
等語言模型回覆時不開著資料庫的連線，不然使用者的校正會被卡住。

會議的內容不進日誌：語言模型與資料庫的例外都可能帶著它，日誌只寫錯誤碼與例外的類型。
"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import suppress
from dataclasses import asdict
from datetime import datetime
from typing import Any, List, Optional, Sequence, TypeVar, cast

from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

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
from app.runtime import run_mode
from app.runtime.run_mode import RunModeClosedError
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

Format = TypeVar("Format", bound=BaseModel)


class _Gone(Exception):
    """會議在整理途中刪掉了。"""


def submit(minutes_id: uuid.UUID) -> None:
    """把這一版排進本機轉錄的隊伍。"""
    run_mode.get().submit_minutes(str(minutes_id))


def stop(minutes_ids: Sequence[uuid.UUID]) -> None:
    """這幾版的會議刪掉了：正在整理的馬上停下，還在排隊的輪到時就結束。"""
    for minutes_id in minutes_ids:
        run_mode.get().request_cancel(str(minutes_id))


def organize(minutes_id: str) -> None:
    """整理這一版；不拋例外，結果記在那一版的狀態。"""
    began = time.monotonic()
    status, error_code = MinutesStatus.COMPLETED, None
    try:
        _Organizing(uuid.UUID(minutes_id)).run()
    except (_Gone, LanguageModelCancelled):
        logger.info(f"會議紀錄 {minutes_id}：會議已經刪掉，不整理了")
        return
    except LanguageModelNotOpen:
        status = MinutesStatus.LANGUAGE_MODEL_NOT_OPEN
    except Exception as e:
        status, error_code = MinutesStatus.FAILED, _error_code(e)
        logger.error(f"會議紀錄 {minutes_id}：整理失敗（{error_code}，{type(e).__name__}）")
    finally:
        with suppress(RunModeClosedError):
            run_mode.get().clear_cancel(minutes_id)
    if status is not MinutesStatus.COMPLETED:
        _end(minutes_id, status, error_code)
    logger.info(f"會議紀錄 {minutes_id}：{status}，{time.monotonic() - began:.0f} 秒")


def abandon(minutes_id: str) -> None:
    """應用程式關閉時還在排隊，不會整理了。"""
    _end(minutes_id, MinutesStatus.FAILED, ErrorCode.INTERRUPTED)


def end_interrupted() -> int:
    """上一次執行時沒有整理完的記成失敗，回傳有幾個。免安裝模式啟動時呼叫：整理跑在同一個行程裡，一定已經停了。"""
    with SessionLocal() as db:
        return MeetingRepository.end_interrupted(db)


def _end(minutes_id: str, status: MinutesStatus, error_code: Optional[ErrorCode]) -> None:
    try:
        with SessionLocal() as db:
            MeetingRepository.end(db, uuid.UUID(minutes_id), status, error_code)
    except SQLAlchemyError as e:
        # 狀態停在整理中，下次啟動時記成失敗
        logger.error(f"會議紀錄 {minutes_id}：記不下結果（{type(e).__name__}）")


def _error_code(error: Exception) -> ErrorCode:
    if isinstance(error, TaskFailedError):
        return error.failure.code
    if isinstance(error, RunModeClosedError):
        return ErrorCode.INTERRUPTED
    return ErrorCode.DATABASE if isinstance(error, SQLAlchemyError) else ErrorCode.INTERNAL


class _Organizing:
    """整理一版的過程。"""

    def __init__(self, minutes_id: uuid.UUID):
        self._id = minutes_id

    def run(self) -> None:
        transcript, language = self._start()
        reader = Reader(transcript)
        model = language_model.current()
        if model is None:
            # 排隊時還開著，輪到時設定不見了：只有測試做得到，和沒有開一樣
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
            MeetingRepository.complete(db, self._id, [*sentences, *items])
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
        """問一次，存下它寫的原文。"""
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
