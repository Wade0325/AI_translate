"""這裡的字串都存進資料庫，不要改既有的值。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import List, Optional

from app.meetings.transcript import Segment


class MinutesStatus(StrEnum):
    """整理一次的狀態。會議現在在等什麼，另外由 ``app.meetings.view`` 算。"""

    WAITING = "waiting"
    ORGANIZING = "organizing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    LANGUAGE_MODEL_NOT_OPEN = "language_model_not_open"
    """不再寫入：以前語言模型沒有開就結束這一版。"""


UNFINISHED = (MinutesStatus.WAITING, MinutesStatus.ORGANIZING)


class Step(StrEnum):
    EXTRACTION = "extraction"
    SUMMARY = "summary"


class Kind(StrEnum):
    SUMMARY = "summary"
    DECISION = "decision"
    ACTION_ITEM = "action_item"
    OPEN_ITEM = "open_item"
    DISCUSSION_POINT = "discussion_point"


class Aspect(StrEnum):
    """說的是那件事的哪一方面。"""

    AMOUNT = "amount"
    DATE = "date"
    PERSON = "person"
    METHOD = "method"
    WHETHER = "whether"


class Settled(StrEnum):
    """說定了沒。"""

    AGREED = "agreed"
    PROPOSED = "proposed"
    UNDECIDED = "undecided"
    UNCLEAR = "unclear"


class AssigneeBasis(StrEnum):
    """為什麼說是這個人負責。"""

    VOLUNTEERED = "volunteered"
    ASSIGNED_ACKNOWLEDGED = "assigned_acknowledged"
    ASSIGNED_UNACKNOWLEDGED = "assigned_unacknowledged"
    INFERRED = "inferred"


class Supports(StrEnum):
    """一個出處撐的是哪一點。"""

    MATTER = "matter"
    ASSIGNEE = "assignee"
    DUE = "due"
    VALUE = "value"
    RETRACTION = "retraction"


class Author(StrEnum):
    LANGUAGE_MODEL = "language_model"
    USER = "user"


@dataclass(frozen=True)
class Citation:
    segment: Segment
    supports: Supports


@dataclass(frozen=True)
class Assignee:
    code: Optional[str] = None
    name: Optional[str] = field(default=None, repr=False)
    basis: Optional[AssigneeBasis] = None


@dataclass
class Item:
    kind: Kind
    text: str = field(repr=False)
    citations: List[Citation] = field(repr=False)
    matter: Optional[str] = field(default=None, repr=False)
    aspect: Optional[Aspect] = None
    value_text: Optional[str] = field(default=None, repr=False)
    value_number: Optional[float] = field(default=None, repr=False)
    value_unit: Optional[str] = None
    settled: Optional[Settled] = None
    assignee: Optional[Assignee] = None
    due_text: Optional[str] = field(default=None, repr=False)
