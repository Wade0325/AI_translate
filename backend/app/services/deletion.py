"""刪一場會議就是刪它全部的檔案，所以刪任務和刪會議走同一條路。"""

from __future__ import annotations

import uuid
from typing import Collection, Optional, Sequence, Set, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.task_status import UNFINISHED, TaskStatus
from app.database.models import TranscriptionLog
from app.meetings import organizer, schedule
from app.meetings.items import MinutesStatus
from app.repositories.correction_repository import CorrectionRepository
from app.repositories.history_repository import HistoryRepository
from app.repositories.meeting_repository import MeetingRepository
from app.repositories.transcript_segment_repository import TranscriptSegmentRepository
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.runtime import run_mode
from app.schemas.schemas import DeletionResponse
from app.services import audio_store, retained_audio

_NOT_ENDED = "任務還沒結束，結束或取消之後才能刪除"


def refusal(db: Session, task_uuids: Collection[uuid.UUID]) -> Optional[str]:
    """還沒結束的單檔任務要先取消：先刪了紀錄，之後轉錄的結果沒有地方記。"""
    return _NOT_ENDED if any(
        cast(str, log.status) in UNFINISHED and not cast(Optional[bool], log.is_batch)
        and run_mode.get().is_alive(str(log.task_uuid)) is not False for log in _logs(db, task_uuids)) else None


def refusal_for_retained_audio(db: Session, task_uuids: Collection[uuid.UUID]) -> Optional[str]:
    """錄音在任務結束時才搬進保留音檔，所以批次的檔案也要等。"""
    return _NOT_ENDED if any(cast(str, log.status) in UNFINISHED for log in _logs(db, task_uuids)) else None


def preview(db: Session, task_uuids: Collection[uuid.UUID]) -> DeletionResponse:
    logs = _logs(db, task_uuids)
    minutes, items = False, 0
    for meeting_id in MeetingRepository.of_tasks(db, task_uuids):
        shown = MeetingRepository.latest(db, meeting_id, status=MinutesStatus.COMPLETED)
        if shown is None:
            continue
        if MeetingRepository.has_other_files(db, meeting_id, task_uuids):
            items += len(MeetingRepository.resting_only_on(db, cast(uuid.UUID, shown.id), task_uuids))
        else:
            minutes = True
    return DeletionResponse(
        retained_audio=sum(audio_store.resolve(cast(Optional[str], log.audio_filename)) is not None for log in logs),
        transcripts=sum(cast(str, log.status) == TaskStatus.COMPLETED for log in logs),
        corrected_segments=sum(segment["corrected"] for log in logs
                               for segment in CorrectionRepository.corrected_version(db, log.task_uuid)),
        minutes=minutes,
        minutes_items=items,
    )


def delete(db: Session, task_uuids: Collection[uuid.UUID]) -> bool:
    """False 是紀錄已經不在了。"""
    retained = TranscriptionLogRepository().lock(db, task_uuids)
    audio_names = _audio_names(db, task_uuids)
    speaker_names = {task_uuid: CorrectionRepository.speaker_names(db, task_uuid) for task_uuid in task_uuids}
    organizing = []
    for meeting_id in MeetingRepository.of_tasks(db, task_uuids):
        organizing += (MeetingRepository.remove_files(db, meeting_id, task_uuids, speaker_names)
                       if MeetingRepository.has_other_files(db, meeting_id, task_uuids)
                       else MeetingRepository.delete(db, meeting_id))
    found = False
    for task_uuid in task_uuids:
        CorrectionRepository.delete_for_task(db, task_uuid, commit=False)
        TranscriptSegmentRepository.delete_for_task(db, task_uuid, commit=False)
        found = HistoryRepository().delete_log(db, task_uuid) or found
    retained_audio.mark_for_deletion(db, retained.values())
    db.commit()
    organizer.stop(organizing)
    _delete_audio(db, audio_names)
    schedule.wake()
    return found


def delete_retained_audio(db: Session, task_uuids: Collection[uuid.UUID]) -> None:
    records = TranscriptionLogRepository()
    retained = records.lock(db, task_uuids)
    audio_names = _audio_names(db, task_uuids)
    records.forget_audio(db, task_uuids)
    retained_audio.mark_for_deletion(db, retained.values())
    db.commit()
    _delete_audio(db, audio_names)


def _audio_names(db: Session, task_uuids: Collection[uuid.UUID]) -> Set[str]:
    records = TranscriptionLogRepository()
    return {name for task_uuid in task_uuids for name in records.audio_names_of(db, task_uuid)}


def _delete_audio(db: Session, audio_names: Collection[str]) -> None:
    retained_audio.delete_marked(db)
    for name in audio_names:
        audio_store.delete_temporary_files(name)


def _logs(db: Session, task_uuids: Collection[uuid.UUID]) -> Sequence[TranscriptionLog]:
    return db.scalars(select(TranscriptionLog).where(TranscriptionLog.task_uuid.in_(task_uuids))).all()
