from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple, cast
from uuid import UUID

from sqlalchemy.orm import Session

from app.database.models import TranscriptionLog
from app.repositories.correction_repository import CorrectionRepository
from app.services.output_format import SpeakerLabels, task_speaker_labels


@dataclass(frozen=True)
class Participant:
    code: str
    task_uuid: UUID
    speaker: str
    name: Optional[str] = field(repr=False)


@dataclass(frozen=True)
class Segment:
    number: int
    file_number: int
    task_uuid: UUID
    seg_key: str
    start: float
    speaker: Optional[str]
    code: Optional[str]
    text: str = field(repr=False)


@dataclass(frozen=True)
class Transcript:
    held_at: datetime
    task_uuids: Sequence[UUID]
    segments: Sequence[Segment] = field(repr=False)
    participants: Sequence[Participant] = field(repr=False)


def spoken(corrected: Iterable[Dict[str, Any]], *, one_speaker: bool) -> Iterator[Tuple[Dict[str, Any], Optional[str]]]:
    for segment in corrected:
        if not segment["deleted"]:
            yield segment, None if one_speaker else segment["speaker"]


def read(db: Session, held_at: datetime, logs: Sequence[TranscriptionLog]) -> Transcript:
    segments: List[Segment] = []
    participants: Dict[Tuple[UUID, str], Participant] = {}
    for file_number, log in enumerate(logs, start=1):
        task_uuid = cast(UUID, log.task_uuid)
        one_speaker = task_speaker_labels(log) is SpeakerLabels.NONE
        names = CorrectionRepository.speaker_names(db, task_uuid)
        for row, speaker in spoken(CorrectionRepository.corrected_version(db, task_uuid), one_speaker=one_speaker):
            code = None
            if speaker is not None:
                person = participants.setdefault((task_uuid, speaker), Participant(
                    f"P{len(participants) + 1}", task_uuid, speaker, names.get(speaker)))
                code = person.code
            segments.append(Segment(len(segments) + 1, file_number, task_uuid, row["seg_key"], row["start"],
                                    speaker, code, row["text"]))
    return Transcript(held_at, [cast(UUID, log.task_uuid) for log in logs], segments, list(participants.values()))


class Language(StrEnum):
    """存進資料庫，不要改既有的值。"""

    JAPANESE = "ja"
    CHINESE = "zh-TW"
    ORIGINAL = "original"


_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\uff66-\uff9d]")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_OTHER_WORDS = re.compile(r"[^\W\d_\u3041-\u3096\u30a1-\u30ff\uff66-\uff9f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")

_KANA_SHARE = 0.15


def written_language(texts: Iterable[str]) -> Language:
    kana = han = others = 0
    for text in texts:
        kana += len(_KANA.findall(text))
        han += len(_HAN.findall(text))
        others += len(_OTHER_WORDS.findall(text))
    if kana + han <= others:
        return Language.ORIGINAL
    return Language.JAPANESE if kana > _KANA_SHARE * (kana + han) else Language.CHINESE


@dataclass(frozen=True)
class Chunking:
    characters: int
    overlap: int


FIRST_PASS = Chunking(characters=12_000, overlap=1_000)


def chunks(segments: Sequence[Segment], chunking: Chunking) -> List[Sequence[Segment]]:
    result: List[Sequence[Segment]] = []
    start = 0
    while start < len(segments):
        end, size = start + 1, len(segments[start].text)
        while end < len(segments) and size + len(segments[end].text) <= chunking.characters:
            size += len(segments[end].text)
            end += 1
        result.append(segments[start:end])
        if end == len(segments):
            break
        following, overlap = end, 0
        while following - 1 > start and overlap + len(segments[following - 1].text) <= chunking.overlap:
            following -= 1
            overlap += len(segments[following].text)
        start = following
    return result
