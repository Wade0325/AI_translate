"""會議紀錄的一項與它的出處。這裡的字串都存進資料庫，不要改既有的值。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import List, Optional

from app.meetings.transcript import Segment


class MinutesStatus(StrEnum):
    """整理一次的狀態；畫面照它寫字（``frontend/src/pages/MeetingPage.jsx``）。"""

    WAITING = "waiting"
    """排在本機轉錄的那條隊伍裡。"""
    ORGANIZING = "organizing"
    COMPLETED = "completed"
    FAILED = "failed"
    LANGUAGE_MODEL_NOT_OPEN = "language_model_not_open"
    """輪到它時語言模型沒有開；不是失敗。"""


UNFINISHED = (MinutesStatus.WAITING, MinutesStatus.ORGANIZING)
"""還在排隊或整理。"""


class Step(StrEnum):
    """整理的一步。"""

    EXTRACTION = "extraction"
    """第一遍抽取，一塊一塊來。"""
    SUMMARY = "summary"


class Kind(StrEnum):
    """五段各一種。"""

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
    """要不要做。"""


class Settled(StrEnum):
    """說定了沒。"""

    AGREED = "agreed"
    PROPOSED = "proposed"
    UNDECIDED = "undecided"
    UNCLEAR = "unclear"


class AssigneeBasis(StrEnum):
    """為什麼說是這個人負責。"""

    VOLUNTEERED = "volunteered"
    """自己答應。"""
    ASSIGNED_ACKNOWLEDGED = "assigned_acknowledged"
    """別人指派，本人回應了。"""
    ASSIGNED_UNACKNOWLEDGED = "assigned_unacknowledged"
    """別人指派，本人沒回應。"""
    INFERRED = "inferred"


class Supports(StrEnum):
    """一個出處撐的是哪一點。"""

    MATTER = "matter"
    ASSIGNEE = "assignee"
    DUE = "due"
    VALUE = "value"
    RETRACTION = "retraction"
    """後來改口。"""


class Author(StrEnum):
    """這一項誰寫的。"""

    LANGUAGE_MODEL = "language_model"
    USER = "user"


@dataclass(frozen=True)
class Citation:
    segment: Segment
    supports: Supports


@dataclass(frozen=True)
class Assignee:
    """待辦事項的負責人：``code`` 與 ``name`` 恰好有一個。"""

    code: Optional[str] = None
    """參加的一位。"""
    name: Optional[str] = field(default=None, repr=False)
    """不在場的人的名字，或不只一位；裡面參加的人是代號，例如 ``[P1]、林志偉``。"""
    basis: Optional[AssigneeBasis] = None


@dataclass
class Item:
    """一項；``text`` 裡參加的人是代號。"""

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
    """待辦事項才有；沒有指名是 None。"""
    due_text: Optional[str] = field(default=None, repr=False)
