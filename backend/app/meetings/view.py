from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple, cast

from sqlalchemy.orm import Session

from app.core.task_status import UNFINISHED, TaskStatus
from app.database.models import Meeting, MeetingMinutes, MinutesCitation, MinutesItem, TranscriptionLog
from app.meetings import schedule
from app.meetings.items import Kind, MinutesStatus
from app.meetings.merging import with_names
from app.meetings.transcript import spoken
from app.repositories.correction_repository import CorrectionRepository
from app.repositories.meeting_repository import MeetingRepository
from app.schemas.schemas import (
    MeetingFileResponse, MeetingResponse, MeetingStatus, MinutesCitationResponse, MinutesItemResponse, MinutesResponse)
from app.services import audio_store
from app.services.output_format import SpeakerLabels, task_speaker_labels


@dataclass(frozen=True)
class _File:
    log: TranscriptionLog
    segments: List[Dict[str, Any]]
    names: Dict[str, str]
    one_speaker: bool

    def speaker(self, number: Optional[str]) -> Optional[str]:
        return None if number is None or self.one_speaker else self.name(number)

    def name(self, number: str) -> str:
        return self.names.get(number, number)

    def end(self, index: int) -> Optional[float]:
        segment = self.segments[index]
        if segment["end"] is not None:
            return segment["end"]
        return next((later["start"] for later in self.segments[index + 1:] if later["start"] > segment["start"]), None)


def for_meeting(db: Session, meeting: Meeting) -> MeetingResponse:
    meeting_id = cast(uuid.UUID, meeting.id)
    files = {cast(uuid.UUID, log.task_uuid): _file(db, log) for log in MeetingRepository.logs(db, meeting_id)}
    latest = MeetingRepository.latest(db, meeting_id)
    completed = MeetingRepository.latest(db, meeting_id, status=MinutesStatus.COMPLETED)
    durations = [cast(Optional[float], file.log.audio_duration_seconds) for file in files.values()]
    return MeetingResponse(
        id=meeting_id,
        title=cast(str, meeting.title),
        held_at=cast(Any, meeting.held_at),
        duration_seconds=sum(d for d in durations if d is not None) or None,
        status=_status(db, latest, [file.log for file in files.values()]),
        error_code=cast(Optional[str], latest.error_code) if latest is not None else None,
        files=[MeetingFileResponse(task_uuid=task_uuid, audio_available=audio_store.resolve(
            cast(Optional[str], file.log.audio_filename)) is not None) for task_uuid, file in files.items()],
        participants=_participants(files.values()),
        minutes=_minutes(db, completed, files) if completed is not None else None,
    )


def _status(db: Session, latest: Optional[MeetingMinutes], logs: Sequence[TranscriptionLog]) -> MeetingStatus:
    if latest is not None and cast(str, latest.status) != MinutesStatus.WAITING:
        return MeetingStatus(cast(str, latest.status))
    files = {cast(str, log.status) for log in logs}
    if files.intersection(UNFINISHED):
        return MeetingStatus.TRANSCRIBING
    if files != {TaskStatus.COMPLETED}:
        return MeetingStatus.TRANSCRIPTION_FAILED
    return schedule.waiting_status(db)


def _file(db: Session, log: TranscriptionLog) -> _File:
    return _File(log, CorrectionRepository.corrected_version(db, log.task_uuid),
                 CorrectionRepository.speaker_names(db, log.task_uuid),
                 task_speaker_labels(log) is SpeakerLabels.NONE)


def _participants(files) -> List[str]:
    found = {(file.log.task_uuid, speaker): file.name(speaker) for file in files
             for _, speaker in spoken(file.segments, one_speaker=file.one_speaker) if speaker is not None}
    return list(found.values())


def _minutes(db: Session, minutes: MeetingMinutes, files: Dict[uuid.UUID, _File]) -> MinutesResponse:
    minutes_id = cast(uuid.UUID, minutes.id)
    names = {}
    for person in MeetingRepository.participants(db, minutes_id):
        file = files.get(cast(uuid.UUID, person.task_uuid))
        speaker = cast(str, person.speaker)
        names[cast(str, person.code)] = file.name(speaker) if file is not None else speaker
    where = {(task_uuid, segment["seg_key"]): (file, index)
             for task_uuid, file in files.items() for index, segment in enumerate(file.segments)}
    citations = MeetingRepository.citations(db, minutes_id)
    sections: Dict[str, List[MinutesItemResponse]] = {kind: [] for kind in Kind}
    for row in MeetingRepository.items(db, minutes_id):
        sections[cast(str, row.kind)].append(_item(row, citations.get(cast(int, row.id), []), names, where))
    return MinutesResponse(
        summary=sections[Kind.SUMMARY], decisions=sections[Kind.DECISION], action_items=sections[Kind.ACTION_ITEM],
        open_items=sections[Kind.OPEN_ITEM], discussion_points=sections[Kind.DISCUSSION_POINT])


_Where = Dict[Tuple[uuid.UUID, str], Tuple[_File, int]]


def _item(row: MinutesItem, citations: Sequence[MinutesCitation], names: Dict[str, str],
          where: _Where) -> MinutesItemResponse:
    def shown(written: Any) -> Optional[str]:
        return None if written is None else with_names(cast(str, written), names)

    code = cast(Optional[str], row.assignee_code)
    cited = {(citation.task_uuid, citation.seg_key): citation for citation in reversed(citations)}
    return MinutesItemResponse(
        id=cast(int, row.id),
        text=with_names(cast(str, row.text), names),
        matter=shown(row.matter),
        assignee=names.get(code) if code is not None else shown(row.assignee_name),
        due=shown(row.due_text),
        citations=[_citation(citation, where) for citation in reversed(cited.values())],
    )


def _citation(row: MinutesCitation, where: _Where) -> MinutesCitationResponse:
    task_uuid, seg_key = cast(uuid.UUID, row.task_uuid), cast(str, row.seg_key)
    file, index = where.get((task_uuid, seg_key), (None, 0))
    if file is None:
        return MinutesCitationResponse(task_uuid=task_uuid, seg_key=seg_key, speaker=cast(Optional[str], row.speaker),
                                       text=cast(str, row.quote))
    segment = file.segments[index]
    return MinutesCitationResponse(
        task_uuid=task_uuid, seg_key=seg_key, start=segment["start"], end=file.end(index),
        speaker=file.speaker(segment["speaker"]),
        text=cast(str, row.quote) if segment["deleted"] else segment["text"])
