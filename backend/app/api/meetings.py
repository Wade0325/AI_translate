import uuid
from datetime import datetime
from pathlib import PurePath
from typing import List, Optional, cast

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app import language_model
from app.core.task_status import TaskStatus
from app.core.upload_formats import UPLOAD_FORMATS
from app.database.models import Meeting, TranscriptionLog
from app.database.session import get_db
from app.meetings import organizer, schedule, view
from app.repositories.meeting_repository import MeetingRepository
from app.repositories.transcript_segment_repository import TranscriptSegmentRepository
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.schemas.schemas import DeletionResponse, MeetingRequest, MeetingResponse
from app.services import audio_store, deletion
from app.services.correctability import with_translation


def _require_language_model() -> None:
    if language_model.current() is None:
        raise HTTPException(status_code=404, detail="會議的功能沒有開")


status_router = APIRouter()

router = APIRouter(dependencies=[Depends(_require_language_model)])


@status_router.get("/enabled")
def meetings_enabled():
    """會議的功能有沒有開；沒有開時，畫面上不出現會議的任何東西。"""
    return {"enabled": language_model.current() is not None}


@router.post("", response_model=MeetingResponse)
def add_meeting(request: MeetingRequest, db: Session = Depends(get_db)):
    """把檔案加成會議，轉好之後自動整理；還在排隊或轉錄中的也可以。已經是會議的，回原本的那一場。"""
    log = TranscriptionLogRepository().get(db, request.task_uuid)
    if log is None:
        raise HTTPException(status_code=404, detail="找不到此任務紀錄")
    meeting_id = MeetingRepository.of_task(db, request.task_uuid)
    if meeting_id is None:
        reason = _cannot_be_a_meeting(db, log)
        if reason is not None:
            raise HTTPException(status_code=409, detail=reason)
        meeting_id = MeetingRepository.create(db, request.task_uuid, _title(log), _held_at(log))
    if meeting_id is None:
        raise HTTPException(status_code=404, detail="找不到此任務紀錄")
    schedule.wake()
    return view.for_meeting(db, _meeting(db, meeting_id))


@router.get("/{meeting_id}", response_model=MeetingResponse)
def get_meeting(meeting_id: uuid.UUID, db: Session = Depends(get_db)):
    """一場會議：狀態與會議紀錄。還在整理時，畫面定時來問。"""
    return view.for_meeting(db, _meeting(db, meeting_id))


@router.post("/{meeting_id}/organize", response_model=MeetingResponse)
def organize(meeting_id: uuid.UUID, db: Session = Depends(get_db)):
    """現在整理：正在轉的檔案轉完就做，按過的先做。已經結束的再整理一次，另存一版；正在整理的不多做。"""
    _meeting(db, meeting_id)
    MeetingRepository.request(db, meeting_id)
    MeetingRepository.add_version(db, meeting_id)
    schedule.wake()
    return view.for_meeting(db, _meeting(db, meeting_id))


@router.post("/{meeting_id}/cancel", response_model=MeetingResponse)
def cancel(meeting_id: uuid.UUID, db: Session = Depends(get_db)):
    """取消還沒整理完的；已經結束的不變。"""
    _meeting(db, meeting_id)
    organizer.stop(MeetingRepository.cancel(db, meeting_id))
    return view.for_meeting(db, _meeting(db, meeting_id))


@router.get("/{meeting_id}/deletion", response_model=DeletionResponse)
def what_is_deleted(meeting_id: uuid.UUID, db: Session = Depends(get_db)):
    """刪這場會議會刪掉什麼，刪之前先給使用者看。有檔案還沒轉完時不能刪，和刪除一樣回 409。"""
    return deletion.preview(db, _deletable(db, meeting_id))


@router.delete("/{meeting_id}")
def delete_meeting(meeting_id: uuid.UUID, db: Session = Depends(get_db)):
    """刪掉這場會議，和它的檔案、逐字稿、校正與錄音。"""
    deletion.delete(db, _deletable(db, meeting_id))
    return {"success": True}


@router.delete("/{meeting_id}/audio", response_model=MeetingResponse)
def delete_audio(meeting_id: uuid.UUID, db: Session = Depends(get_db)):
    """只刪掉錄音，文字都留著。"""
    deletion.delete_retained_audio(db, _deletable(db, meeting_id, deletion.refusal_for_retained_audio))
    return view.for_meeting(db, _meeting(db, meeting_id))


@router.post("/{meeting_id}/unmark")
def unmark(meeting_id: uuid.UUID, db: Session = Depends(get_db)):
    """不再當成會議：會議紀錄刪掉，檔案和逐字稿都留著，錄音的保留天數從現在重新起算。還在轉錄時也可以。"""
    _meeting(db, meeting_id)
    for log in MeetingRepository.logs(db, meeting_id):
        audio_store.restart_retention(cast(Optional[str], log.audio_filename))
    organizing = MeetingRepository.delete(db, meeting_id)
    db.commit()
    organizer.stop(organizing)
    return {"success": True}


def _deletable(db: Session, meeting_id: uuid.UUID, refusal=deletion.refusal) -> List[uuid.UUID]:
    _meeting(db, meeting_id)
    task_uuids = MeetingRepository.task_uuids(db, meeting_id)
    reason = refusal(db, task_uuids)
    if reason is not None:
        raise HTTPException(status_code=409, detail=reason)
    return task_uuids


def _meeting(db: Session, meeting_id: uuid.UUID) -> Meeting:
    meeting = MeetingRepository.get(db, meeting_id)
    if meeting is None:
        raise HTTPException(status_code=404, detail="找不到這場會議")
    return meeting


def _cannot_be_a_meeting(db: Session, log: TranscriptionLog) -> Optional[str]:
    status = cast(str, log.status)
    if status == TaskStatus.FAILED:
        return "這個檔案轉錄失敗，不能加成會議"
    if status == TaskStatus.CANCELLED:
        return "這個檔案的轉錄已經取消，不能加成會議"
    if with_translation(cast(Optional[str], log.source_language), cast(Optional[str], log.target_language)):
        return "轉錄並翻譯的檔案不能加成會議"
    if status == TaskStatus.COMPLETED and not TranscriptSegmentRepository.tasks_with_segments(db, [log.task_uuid]):
        return "這個檔案是舊版轉錄的，沒有可以引用的片段，不能加成會議；重新轉錄之後就可以"
    return None


_EXTENSIONS = {upload_format.extension for upload_format in UPLOAD_FORMATS}


def _title(log: TranscriptionLog) -> str:
    name = PurePath(cast(Optional[str], log.original_filename) or "會議")
    return name.stem if name.suffix.lower() in _EXTENSIONS else name.name


def _held_at(log: TranscriptionLog) -> datetime:
    return cast(datetime, log.recorded_at or log.file_modified_at or log.request_timestamp)
