from typing import Annotated, Final, Literal, Optional, Union, cast

from pydantic import Field

AUTO: Final = "auto"

MAX: Final = 8

SpeakerCount = Union[Literal["auto"], Annotated[int, Field(strict=True, ge=1, le=MAX)]]
"""``"2"`` 這種字串與 ``true`` 都不收：嚴格的整數才不會把 ``true`` 當成 1 人。"""

DEFAULT: Final[SpeakerCount] = AUTO


def is_single(speaker_count: SpeakerCount) -> bool:
    return speaker_count == 1


def several_count(speaker_count: SpeakerCount) -> Optional[int]:
    return speaker_count if isinstance(speaker_count, int) and speaker_count >= 2 else None


def to_column(speaker_count: Optional[SpeakerCount]) -> Optional[str]:
    return None if speaker_count is None else str(speaker_count)


def from_column(value: Optional[str]) -> Optional[SpeakerCount]:
    if value is None:
        return None
    if value.isdigit() and 1 <= int(value) <= MAX:
        return int(value)
    return cast(SpeakerCount, AUTO)
