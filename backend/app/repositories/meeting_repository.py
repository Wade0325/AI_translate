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
    @staticmethod
    def get(db: Session, meeting_id: uuid.UUID) -> Optional[Meeting]:
        return db.get(Meeting, meeting_id)

    @staticmethod
    def of_task(db: Session, task_uuid: uuid.UUID) -> Optional[uuid.UUID]:
        return db.scalar(select(MeetingFile.meeting_id).where(MeetingFile.task_uuid == task_uuid))

    @staticmethod
    def logs(db: Session, meeting_id: uuid.UUID) -> List[TranscriptionLog]:
        return list(db.scalars(
            select(TranscriptionLog).join(MeetingFile, MeetingFile.task_uuid == TranscriptionLog.task_uuid)
            .where(MeetingFile.meeting_id == meeting_id).order_by(MeetingFile.seq, MeetingFile.id)))

    @staticmethod
    def create(db: Session, task_uuid: uuid.UUID, title: str,
               held_at: datetime) -> Optional[tuple[uuid.UUID, Optional[uuid.UUID]]]:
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
            return (existing, None) if existing is not None else None
        return meeting_id, minutes_id

    @staticmethod
    def delete(db: Session, meeting_id: uuid.UUID) -> List[uuid.UUID]:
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

    @staticmethod
    def latest(db: Session, meeting_id: uuid.UUID, *,
               status: Optional[MinutesStatus] = None) -> Optional[MeetingMinutes]:
        query = select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
        if status is not None:
            query = query.where(MeetingMinutes.status == status)
        return db.scalar(query.order_by(MeetingMinutes.version.desc()).limit(1))

    @staticmethod
    def add_version(db: Session, meeting_id: uuid.UUID) -> Optional[uuid.UUID]:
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
            if not _exists(db, Meeting.id, meeting_id):
                db.rollback()
                return None
            db.commit()
        except IntegrityError:
            db.rollback()
            return None
        return minutes_id

    @staticmethod
    def start(db: Session, minutes_id: uuid.UUID) -> Optional[Meeting]:
        if not _changed(db, minutes_id, MinutesStatus.WAITING,
                        status=MinutesStatus.ORGANIZING, started_at=datetime.now()):
            return None
        return db.scalar(select(Meeting).join(MeetingMinutes, MeetingMinutes.meeting_id == Meeting.id)
                         .where(MeetingMinutes.id == minutes_id))

    @staticmethod
    def still_organizing(db: Session, minutes_id: uuid.UUID, **values: Any) -> bool:
        """寫會議的內容之前先問，和寫入同一個交易。False 是會議已經刪掉或這一版已經結束，不要再寫；
        True 時，交易結束之前別人刪不掉它。
        """
        return _changed(db, minutes_id, MinutesStatus.ORGANIZING, status=MinutesStatus.ORGANIZING, **values)

    @staticmethod
    def add_sources(db: Session, minutes_id: uuid.UUID, task_uuids: Sequence[uuid.UUID],
                    participants: Sequence[Participant]) -> None:
        db.add_all(MinutesFile(minutes_id=minutes_id, task_uuid=task_uuid, seq=seq)
                   for seq, task_uuid in enumerate(task_uuids))
        db.add_all(MinutesParticipant(minutes_id=minutes_id, code=person.code, task_uuid=person.task_uuid,
                                      speaker=person.speaker) for person in participants)

    @staticmethod
    def complete(db: Session, minutes_id: uuid.UUID, items: Sequence[Item]) -> None:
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
        db.execute(update(MeetingMinutes)
                   .where(MeetingMinutes.id == minutes_id, MeetingMinutes.status.in_(UNFINISHED))
                   .values(status=status, error_code=error_code, ended_at=datetime.now()))
        db.commit()

    @staticmethod
    def end_interrupted(db: Session) -> int:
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
    result = cast(CursorResult, db.execute(
        update(MeetingMinutes).where(MeetingMinutes.id == minutes_id, MeetingMinutes.status == expected)
        .values(**values)))
    return result.rowcount == 1
