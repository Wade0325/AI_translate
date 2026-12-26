"""要整理的逐字稿：校正後版本，一個片段一行，刪掉的片段不算（#421 決定 26）。"""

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
    """在會議裡說過話的一位：哪個任務的哪個說話者編號。說話者編號只在一個任務裡有效。"""

    code: str
    """語言模型看到的、項目的文字裡存的代號，例如 P1。"""
    task_uuid: UUID
    speaker: str
    name: Optional[str] = field(repr=False)
    """說話者名稱；還沒取名是 None。"""


@dataclass(frozen=True)
class Segment:
    """一個片段。"""

    number: int
    """片段編號：從 1 開始，整場連續。語言模型寫的出處就是它。"""
    file_number: int
    """會議的第幾個檔案（1 起算）。"""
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
    """校正後版本裡沒有刪掉的片段，與說它的人；``one_speaker``（整份當成同一位說話者）時都不知道是誰。"""
    for segment in corrected:
        if not segment["deleted"]:
            yield segment, None if one_speaker else segment["speaker"]


def read(db: Session, held_at: datetime, logs: Sequence[TranscriptionLog]) -> Transcript:
    """這些任務的逐字稿，照會議裡檔案的先後接起來。整份當成同一位說話者的任務，每一個片段都沒有說話者。"""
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


# ── 用什麼語言寫 ──────────────────────────────────────────────────────────

class Language(StrEnum):
    """會議紀錄用什麼語言寫；存進資料庫，不要改既有的值。"""

    JAPANESE = "ja"
    CHINESE = "zh-TW"
    ORIGINAL = "original"
    """其他語言：照原文。"""


_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\uff66-\uff9d]")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_OTHER_WORDS = re.compile(r"[^\W\d_\u3041-\u3096\u30a1-\u30ff\uff66-\uff9f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")

_KANA_SHARE = 0.15
"""假名占假名加漢字的比例，超過就是日文。日文的對話大多在五成以上，中文裡夾幾個日文名字遠低於它。"""


def written_language(texts: Iterable[str]) -> Language:
    """看逐字稿實際的文字，不看使用者選的語言（#421 決定 36）。其他文字的字一個詞算一個，中文會議夾英文術語照樣是中文。"""
    kana = han = others = 0
    for text in texts:
        kana += len(_KANA.findall(text))
        han += len(_HAN.findall(text))
        others += len(_OTHER_WORDS.findall(text))
    if kana + han <= others:
        return Language.ORIGINAL
    return Language.JAPANESE if kana > _KANA_SHARE * (kana + han) else Language.CHINESE


# ── 切成一塊一塊 ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Chunking:
    """一塊最多幾個字、和前一塊重疊幾個字。"""

    characters: int
    overlap: int


FIRST_PASS = Chunking(characters=12_000, overlap=1_000)


def chunks(segments: Sequence[Segment], chunking: Chunking) -> List[Sequence[Segment]]:
    """切在片段之間；前後兩塊重疊幾個片段，切口附近的話才有前後文。比一塊還長的片段自己一塊。"""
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
        # 往回數重疊的片段，至少比這一塊的開頭往前進一個
        following, overlap = end, 0
        while following - 1 > start and overlap + len(segments[following - 1].text) <= chunking.overlap:
            following -= 1
            overlap += len(segments[following].text)
        start = following
    return result
