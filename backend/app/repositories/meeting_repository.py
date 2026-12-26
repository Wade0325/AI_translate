"""會議與會議紀錄的資料庫操作（#443）。

整理在另一條執行緒，要好幾分鐘，中間使用者可能刪掉會議：整理的每一次寫入都先確認那一版還在整理
（:meth:`MeetingRepository.still_organizing`），和寫入在同一個交易裡，刪掉之後不會再留下會議的內容。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, cast

from sqlalchemy import delete, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.error_codes import ErrorCode
from app.database.models import (
    Meeting, MeetingFile, MeetingMinutes, MinutesCitation, MinutesFile, MinutesItem, MinutesOutput,
    MinutesParticipant, TranscriptionLog)
from app.meetings.items import UNFINISHED, Assignee, Author, Item, MinutesStatus
from app.meetings.transcript import Participant


class MeetingRepository:
    # ── 會議 ──────────────────────────────────────────────────────
    @staticmethod
    def get(db: Session, meeting_id: uuid.UUID) -> Optional[Meeting]:
        return db.get(Meeting, meeting_id)

    @staticmethod
    def of_task(db: Session, task_uuid: uuid.UUID) -> Optional[uuid.UUID]:
        """採用這個任務的會議。"""
        return db.scalar(select(MeetingFile.meeting_id).where(MeetingFile.task_uuid == task_uuid))

    @staticmethod
    def logs(db: Session, meeting_id: uuid.UUID) -> List[TranscriptionLog]:
        """會議的檔案採用的任務，照先後。"""
        return list(db.scalars(
            select(TranscriptionLog).join(MeetingFile, MeetingFile.task_uuid == TranscriptionLog.task_uuid)
            .where(MeetingFile.meeting_id == meeting_id).order_by(MeetingFile.seq, MeetingFile.id)))

    @staticmethod
    def create(db: Session, task_uuid: uuid.UUID, title: str,
               held_at: datetime) -> Optional[tuple[uuid.UUID, Optional[uuid.UUID]]]:
        """用一個任務建立會議，連同要整理的第一版。回傳會議與那一版的 id；這個任務已經有會議時是原本的那一場，
        沒有要整理的；任務剛剛刪掉了是 None。"""
        meeting = Meeting(id=uuid.uuid4(), title=title, held_at=held_at)
        minutes = MeetingMinutes(id=uuid.uuid4(), meeting_id=meeting.id, version=1, status=MinutesStatus.WAITING)
        meeting_id, minutes_id = cast(uuid.UUID, meeting.id), cast(uuid.UUID, minutes.id)
        try:
            db.add(meeting)
            db.flush()
            # 寫了第一列之後才看：從這裡到交易結束，別人刪不掉它
            if not _exists(db, TranscriptionLog.task_uuid, task_uuid):
                db.rollback()
                return None
            db.add_all([MeetingFile(meeting_id=meeting_id, task_uuid=task_uuid, seq=0), minutes])
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = MeetingRepository.of_task(db, task_uuid)
            # 沒有會議卻寫不進去：Postgres 的外鍵發現任務剛剛刪掉了
            return (existing, None) if existing is not None else None
        return meeting_id, minutes_id

    @staticmethod
    def delete(db: Session, meeting_id: uuid.UUID) -> List[uuid.UUID]:
        """刪掉一場會議的每一張表，語言模型寫的原文也是；檔案的任務不動。只寫進目前的交易。

        回傳還在排隊或整理的那幾版，呼叫端要停下它們。
        """
        minutes = select(MeetingMinutes.id).where(MeetingMinutes.meeting_id == meeting_id)
        items = select(MinutesItem.id).where(MinutesItem.minutes_id.in_(minutes))
        db.execute(delete(MinutesCitation).where(MinutesCitation.item_id.in_(items)))
        for table in (MinutesItem, MinutesOutput, MinutesParticipant, MinutesFile):
            db.execute(delete(table).where(table.minutes_id.in_(minutes)))
        unfinished = list(db.scalars(minutes.where(MeetingMinutes.status.in_(UNFINISHED))))
        db.execute(delete(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id))
        db.execute(delete(MeetingFile).where(MeetingFile.meeting_id == meeting_id))
        db.execute(delete(Meeting).where(Meeting.id == meeting_id))
        return unfinished

    # ── 每一版 ────────────────────────────────────────────────────
    @staticmethod
    def latest(db: Session, meeting_id: uuid.UUID, *,
               status: Optional[MinutesStatus] = None) -> Optional[MeetingMinutes]:
        """最新的一版；給 ``status`` 時只看那個狀態的。"""
        query = select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
        if status is not None:
            query = query.where(MeetingMinutes.status == status)
        return db.scalar(query.order_by(MeetingMinutes.version.desc()).limit(1))

    @staticmethod
    def add_version(db: Session, meeting_id: uuid.UUID) -> Optional[uuid.UUID]:
        """要整理的新的一版；已經有一版在排隊或整理、會議剛剛刪掉了都是 None。"""
        latest = MeetingRepository.latest(db, meeting_id)
        if latest is not None and cast(str, latest.status) in UNFINISHED:
            return None
        version = cast(int, latest.version) + 1 if latest is not None else 1
        minutes = MeetingMinutes(id=uuid.uuid4(), meeting_id=meeting_id, version=version,
                                 status=MinutesStatus.WAITING)
        minutes_id = cast(uuid.UUID, minutes.id)
        try:
            db.add(minutes)
            db.flush()
            # 寫了之後才看，理由同 create
            if not _exists(db, Meeting.id, meeting_id):
                db.rollback()
                return None
            db.commit()
        except IntegrityError:
            # 同時按了兩次：另一次已經建好這一版；Postgres 也可能是會議剛剛刪掉了
            db.rollback()
            return None
        return minutes_id

    @staticmethod
    def start(db: Session, minutes_id: uuid.UUID) -> Optional[Meeting]:
        """排到了：標成整理中，回傳它的會議；會議已經刪掉時是 None。"""
        if not _changed(db, minutes_id, MinutesStatus.WAITING,
                        status=MinutesStatus.ORGANIZING, started_at=datetime.now()):
            return None
        return db.scalar(select(Meeting).join(MeetingMinutes, MeetingMinutes.meeting_id == Meeting.id)
                         .where(MeetingMinutes.id == minutes_id))

    @staticmethod
    def still_organizing(db: Session, minutes_id: uuid.UUID, **values: Any) -> bool:
        """這一版還在整理時順便記下 ``values``；不在了是 False。寫入之前先問，交易結束之前別人刪不掉它。"""
        return _changed(db, minutes_id, MinutesStatus.ORGANIZING, status=MinutesStatus.ORGANIZING, **values)

    @staticmethod
    def add_sources(db: Session, minutes_id: uuid.UUID, task_uuids: Sequence[uuid.UUID],
                    participants: Sequence[Participant]) -> None:
        """這一版整理了哪些檔案，以及參加的人的代號。"""
        db.add_all(MinutesFile(minutes_id=minutes_id, task_uuid=task_uuid, seq=seq)
                   for seq, task_uuid in enumerate(task_uuids))
        db.add_all(MinutesParticipant(minutes_id=minutes_id, code=person.code, task_uuid=person.task_uuid,
                                      speaker=person.speaker) for person in participants)

    @staticmethod
    def complete(db: Session, minutes_id: uuid.UUID, items: Sequence[Item]) -> None:
        """整理好了：存下每一項與出處。會議已經刪掉時什麼都不存。"""
        if not _changed(db, minutes_id, MinutesStatus.ORGANIZING,
                        status=MinutesStatus.COMPLETED, ended_at=datetime.now()):
            db.rollback()
            return
        for seq, item in enumerate(items):
            assignee = item.assignee or Assignee()
            row = MinutesItem(
                minutes_id=minutes_id, seq=seq, kind=item.kind, text=item.text, matter=item.matter,
                aspect=item.aspect, value_text=item.value_text, value_number=item.value_number,
                value_unit=item.value_unit, settled=item.settled, assignee_code=assignee.code,
                assignee_name=assignee.name, assignee_basis=assignee.basis, due_text=item.due_text,
                author=Author.LANGUAGE_MODEL)
            db.add(row)
            db.flush()
            db.add_all(MinutesCitation(
                item_id=row.id, seq=order, task_uuid=cited.segment.task_uuid, seg_key=cited.segment.seg_key,
                supports=cited.supports, quote=cited.segment.text, speaker=cited.segment.speaker)
                for order, cited in enumerate(item.citations))
        db.commit()

    @staticmethod
    def end(db: Session, minutes_id: uuid.UUID, status: MinutesStatus, error_code: Optional[ErrorCode] = None) -> None:
        """沒有整理好就停下來了。"""
        db.execute(update(MeetingMinutes)
                   .where(MeetingMinutes.id == minutes_id, MeetingMinutes.status.in_(UNFINISHED))
                   .values(status=status, error_code=error_code, ended_at=datetime.now()))
        db.commit()

    @staticmethod
    def end_interrupted(db: Session) -> int:
        """上一次執行時還在排隊或整理的記成失敗，回傳有幾個。"""
        ended = cast(CursorResult, db.execute(
            update(MeetingMinutes).where(MeetingMinutes.status.in_(UNFINISHED))
            .values(status=MinutesStatus.FAILED, error_code=ErrorCode.INTERRUPTED, ended_at=datetime.now()))).rowcount
        db.commit()
        return ended

    @staticmethod
    def items(db: Session, minutes_id: uuid.UUID) -> List[MinutesItem]:
        return list(db.scalars(select(MinutesItem).where(MinutesItem.minutes_id == minutes_id)
                               .order_by(MinutesItem.seq)))

    @staticmethod
    def citations(db: Session, minutes_id: uuid.UUID) -> Dict[int, List[MinutesCitation]]:
        """每一項的出處，照先後。"""
        found: Dict[int, List[MinutesCitation]] = {}
        for row in db.scalars(
                select(MinutesCitation).join(MinutesItem, MinutesItem.id == MinutesCitation.item_id)
                .where(MinutesItem.minutes_id == minutes_id).order_by(MinutesCitation.seq)):
            found.setdefault(cast(int, row.item_id), []).append(row)
        return found

    @staticmethod
    def participants(db: Session, minutes_id: uuid.UUID) -> List[MinutesParticipant]:
        return list(db.scalars(select(MinutesParticipant).where(MinutesParticipant.minutes_id == minutes_id)
                               .order_by(MinutesParticipant.id)))


def _exists(db: Session, key: Any, value: uuid.UUID) -> bool:
    return db.scalar(select(key).where(key == value)) is not None


def _changed(db: Session, minutes_id: uuid.UUID, expected: MinutesStatus, **values: Any) -> bool:
    """那一版還在 ``expected`` 時才改；只寫進目前的交易。"""
    result = cast(CursorResult, db.execute(
        update(MeetingMinutes).where(MeetingMinutes.id == minutes_id, MeetingMinutes.status == expected)
        .values(**values)))
    return result.rowcount == 1
