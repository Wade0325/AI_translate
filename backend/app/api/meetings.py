"""會議（#421）：整理成會議紀錄與提問。設定好語言模型才有這個功能（:func:`app.language_model.current`）。"""

import uuid
from datetime import datetime
from pathlib import PurePath
from typing import Optional, cast

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import language_model
from app.core.upload_formats import UPLOAD_FORMATS
from app.database.models import Meeting, TranscriptionLog
from app.database.session import get_db
from app.meetings import organizer, view
from app.repositories.meeting_repository import MeetingRepository
from app.repositories.transcript_segment_repository import TranscriptSegmentRepository
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.schemas.schemas import MeetingRequest, MeetingResponse
from app.services import correctability
from app.services.correctability import Uncorrectable


def _require_language_model() -> None:
    if language_model.current() is None:
        raise HTTPException(status_code=404, detail="會議的功能沒有開")


status_router = APIRouter()
"""只有「有沒有開」：沒有開時也答得出來。"""

router = APIRouter(dependencies=[Depends(_require_language_model)])
"""會議的端點都加在這裡：功能沒有開時一律 404。"""


@status_router.get("/enabled")
def meetings_enabled():
    """會議的功能有沒有開；沒有開時，畫面上不出現會議的任何東西。"""
    return {"enabled": language_model.current() is not None}


_CANNOT_BE_A_MEETING = {
    Uncorrectable.NOT_COMPLETED: "這個檔案還沒轉錄好，轉好之後才能加成會議",
    Uncorrectable.WITH_TRANSLATION: "轉錄並翻譯的檔案不能加成會議",
    Uncorrectable.NO_SEGMENTS: "這個檔案是舊版轉錄的，沒有可以引用的片段，不能加成會議；重新轉錄之後就可以",
}
"""能加成會議的任務和能校正的相同（:mod:`app.services.correctability`）：都要有片段，而且片段是原話。"""


@router.post("", response_model=MeetingResponse)
def add_meeting(request: MeetingRequest, db: Session = Depends(get_db)):
    """把轉好的檔案加成會議，開始整理；已經是會議的，回原本的那一場。"""
    log = TranscriptionLogRepository().get(db, request.task_uuid)
    if log is None:
        raise HTTPException(status_code=404, detail="找不到此任務紀錄")
    has_segments = bool(TranscriptSegmentRepository.tasks_with_segments(db, [log.task_uuid]))
    blocker = correctability.reason(log, has_segments=has_segments)
    if blocker is not None:
        raise HTTPException(status_code=409, detail=_CANNOT_BE_A_MEETING[blocker])
    created = MeetingRepository.create(db, request.task_uuid, _title(log), _held_at(log))
    if created is None:
        raise HTTPException(status_code=404, detail="找不到此任務紀錄")
    meeting_id, minutes_id = created
    if minutes_id is not None:
        organizer.submit(minutes_id)
    return view.for_meeting(db, _meeting(db, meeting_id))


@router.get("/{meeting_id}", response_model=MeetingResponse)
def get_meeting(meeting_id: uuid.UUID, db: Session = Depends(get_db)):
    """一場會議：狀態與會議紀錄。還在整理時，畫面定時來問。"""
    return view.for_meeting(db, _meeting(db, meeting_id))


@router.post("/{meeting_id}/organize", response_model=MeetingResponse)
def organize_again(meeting_id: uuid.UUID, db: Session = Depends(get_db)):
    """再整理一次，另存一版；已經在排隊或整理時不多做。"""
    _meeting(db, meeting_id)
    minutes_id = MeetingRepository.add_version(db, meeting_id)
    if minutes_id is not None:
        organizer.submit(minutes_id)
    return view.for_meeting(db, _meeting(db, meeting_id))


def _meeting(db: Session, meeting_id: uuid.UUID) -> Meeting:
    meeting = MeetingRepository.get(db, meeting_id)
    if meeting is None:
        raise HTTPException(status_code=404, detail="找不到這場會議")
    return meeting


_EXTENSIONS = {upload_format.extension for upload_format in UPLOAD_FORMATS}


def _title(log: TranscriptionLog) -> str:
    """檔名，去掉音檔的副檔名。"""
    name = PurePath(cast(Optional[str], log.original_filename) or "會議")
    return name.stem if name.suffix.lower() in _EXTENSIONS else name.name


def _held_at(log: TranscriptionLog) -> datetime:
    """開會的時間：檔案裡記的錄音時間，沒有就用檔案的修改時間、送出的時間。"""
    return cast(datetime, log.recorded_at or log.file_modified_at or log.request_timestamp)
