"""會議什麼時候整理。該不該一律查資料庫；取消、關掉 app、紀錄被刪都不會有通知，通知只讓下一次檢查早一點。"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app import language_model
from app.database.session import SessionLocal, describe_db_error
from app.language_model import LanguageModelNotOpen
from app.meetings import organizer
from app.provider.registry import runs_locally
from app.repositories.meeting_repository import MeetingRepository, ReadyMinutes
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.runtime import run_mode
from app.runtime.run_mode import RunModeClosedError
from app.schemas.schemas import MeetingStatus
from app.services import incoming_uploads
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

CHECK_SECONDS = 15

LONGEST_WAIT = timedelta(minutes=30)

clock = datetime.now


class _Checks:
    def __init__(self) -> None:
        self._woken = threading.Event()
        self._stopped = False
        self._thread = threading.Thread(target=self._run, name="meetings", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._woken.set()

    def stop(self) -> None:
        self._stopped = True
        self._woken.set()
        self._thread.join()

    def _run(self) -> None:
        while True:
            self._woken.clear()
            if self._stopped:
                return
            try:
                _check()
            except RunModeClosedError:
                pass
            except Exception as e:
                logger.warning(f"檢查有沒有該整理的會議時出錯，{CHECK_SECONDS} 秒後再試：{describe_db_error(e)}")
            self._woken.wait(CHECK_SECONDS)


_checks: Optional[_Checks] = None
_lock = threading.Lock()
_organizing = False
_not_open = False


def resume() -> None:
    with SessionLocal() as db:
        resumed = MeetingRepository.resume(db)
    if resumed:
        logger.info(f"上一次沒有整理完的 {resumed} 份會議紀錄，從頭再整理")


def wake() -> None:
    global _checks
    if language_model.current() is None:
        return
    with _lock:
        if _checks is None:
            _checks = _Checks()
        _checks.wake()


def stop() -> None:
    global _checks, _not_open
    with _lock:
        checks, _checks = _checks, None
    if checks is not None:
        checks.stop()
    _not_open = False


def _check() -> None:
    if not _organizing and _due_and_open():
        run_mode.get().submit_minutes()


def _due_and_open() -> bool:
    global _not_open
    model = language_model.current()
    if model is None:
        return False
    with SessionLocal() as db:
        due = _due(db)
    _not_open = due and not model.is_open()
    return due and not _not_open


def _due(db: Session) -> bool:
    ready = MeetingRepository.ready(db)
    if not ready:
        return False
    now = clock()
    return (any(minutes.requested_at or now - minutes.waiting_since >= LONGEST_WAIT for minutes in ready)
            or not _files_left(db))


def _files_left(db: Session) -> bool:
    """先看上傳、再看任務：檔案剛好從上傳變成任務時，才不會兩邊都沒看到。

    結果寫不進資料庫的任務，紀錄會一直停在「處理中」，所以再問執行模式它還在不在；剛收完的可能還沒排進隊伍，不問。
    """
    records = TranscriptionLogRepository()
    receiving, received = incoming_uploads.incoming(clock())
    if receiving or received - records.recorded_uploads(db, received):
        return True
    mode = run_mode.get()
    return any(runs_locally(task.provider, task.model_used)
               and (task.upload_filename in received or mode.is_alive(str(task.task_uuid)) is not False)
               for task in records.unfinished_with_models(db))


def organize_due() -> None:
    """只在本機的隊伍裡呼叫：那裡一次只做一件，不會同時整理兩場，也不會和轉錄搶顯示卡。"""
    global _organizing, _not_open
    try:
        if _due_and_open():
            _organizing = True
            _organize_all()
    except LanguageModelNotOpen:
        _not_open = True
    except RunModeClosedError:
        raise
    except Exception as e:
        logger.error(f"整理等著的會議時出錯，下一次檢查再試：{describe_db_error(e)}")
    finally:
        _organizing = False


def _organize_all() -> None:
    tried: set[uuid.UUID] = set()
    while True:
        with SessionLocal() as db:
            ready = [minutes for minutes in MeetingRepository.ready(db) if minutes.id not in tried]
        if not ready:
            return
        first = min(ready, key=_turn)
        tried.add(first.id)
        organizer.organize(first.id)


def _turn(minutes: ReadyMinutes) -> tuple[bool, datetime]:
    return minutes.requested_at is None, minutes.requested_at or minutes.waiting_since


def waiting_status(db: Session) -> MeetingStatus:
    if not (_organizing or _due(db)):
        return MeetingStatus.WAITING_FOR_FILES
    return MeetingStatus.LANGUAGE_MODEL_NOT_OPEN if _not_open else MeetingStatus.WAITING
