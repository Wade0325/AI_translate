from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app import language_model
from app.core.config import get_settings
from app.database.session import get_db
from app.schemas.schemas import (
    DeleteRetainedAudioResponse,
    LocalDataResponse,
    MeetingAudioResponse,
    RetainedAudioResponse,
)
from app.services import audio_store, retained_audio

router = APIRouter()


@router.get("", response_model=LocalDataResponse)
def local_data(db: Session = Depends(get_db)):
    settings = get_settings()
    usage = retained_audio.usage(db)
    has_meetings = language_model.current() is not None or usage.of_meetings.file_count > 0
    return LocalDataResponse(
        data_folder=str(settings.data_path.resolve()) if settings.is_standalone else None,
        retained_audio=RetainedAudioResponse(
            enabled=settings.retain_audio,
            retention_days=settings.audio_retention_days,
            folder=str(audio_store.store_path().resolve()),
            file_count=usage.others.file_count,
            total_bytes=usage.others.total_bytes,
        ),
        meeting_audio=MeetingAudioResponse(
            file_count=usage.of_meetings.file_count,
            total_bytes=usage.of_meetings.total_bytes) if has_meetings else None,
    )


@router.delete("/retained-audio", response_model=DeleteRetainedAudioResponse)
def delete_retained_audio(db: Session = Depends(get_db)):
    result = retained_audio.delete_all(db)
    return DeleteRetainedAudioResponse(deleted=result.deleted, failed=result.failed)
