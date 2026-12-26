from enum import StrEnum
from typing import Optional, cast

from app.core.task_status import TaskStatus
from app.database.models import TranscriptionLog


class Uncorrectable(StrEnum):
    NOT_COMPLETED = "not_completed"
    WITH_TRANSLATION = "with_translation"
    NO_SEGMENTS = "no_segments"


def with_translation(source_language: Optional[str], target_language: Optional[str]) -> bool:
    return bool(target_language) and target_language != source_language


def reason(log: TranscriptionLog, *, has_segments: bool) -> Optional[Uncorrectable]:
    if cast(Optional[str], log.status) != TaskStatus.COMPLETED:
        return Uncorrectable.NOT_COMPLETED
    if with_translation(cast(Optional[str], log.source_language), cast(Optional[str], log.target_language)):
        return Uncorrectable.WITH_TRANSLATION
    if not has_segments:
        return Uncorrectable.NO_SEGMENTS
    return None
