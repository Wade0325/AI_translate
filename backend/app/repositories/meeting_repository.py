from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Collection, Dict, List, Mapping, NamedTuple, Optional, Sequence, cast

from sqlalchemy import case, delete, exists, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.core.error_codes import ErrorCode
from app.core.task_status import TaskStatus
from app.database.models import (
    Meeting, MeetingFile, MeetingMinutes, MinutesCitation, MinutesFile, MinutesItem, MinutesOutput,
    MinutesParticipant, TranscriptionLog)
from app.meetings.items import UNFINISHED, Assignee, Author, Item, MinutesStatus
from app.meetings.merging import with_names
from app.meetings.transcript import Participant


class ReadyMinutes(NamedTuple):
    id: uuid.UUID
    requested_at: Optional[datetime]
    waiting_since: datetime


class MeetingRepository:
    @staticmethod
    def get(db: Session, meeting_id: uuid.UUID) -> Optional[Meeting]:
        return db.get(Meeting, meeting_id)

    @staticmethod
    def of_task(db: Session, task_uuid: uuid.UUID) -> Optional[uuid.UUID]:
        return db.scalar(select(MeetingFile.meeting_id).where(MeetingFile.task_uuid == task_uuid))

    @staticmethod
    def of_tasks(db: Session, task_uuids: Collection[uuid.UUID]) -> Dict[uuid.UUID, bool]:
        """採用這些任務的會議，和它的檔案是不是全部都在裡面。"""
        meetings = db.scalars(select(MeetingFile.meeting_id).where(MeetingFile.task_uuid.in_(task_uuids)).distinct())
        return {meeting_id: set(MeetingRepository.task_uuids(db, meeting_id)) <= set(task_uuids)
                for meeting_id in meetings.all()}

    @staticmethod
    def task_uuids(db: Session, meeting_id: uuid.UUID) -> List[uuid.UUID]:
        return list(db.scalars(select(MeetingFile.task_uuid).where(MeetingFile.meeting_id == meeting_id)))

    @staticmethod
    def logs(db: Session, meeting_id: uuid.UUID) -> List[TranscriptionLog]:
        return list(db.scalars(
            select(TranscriptionLog).join(MeetingFile, MeetingFile.task_uuid == TranscriptionLog.task_uuid)
            .where(MeetingFile.meeting_id == meeting_id).order_by(MeetingFile.seq, MeetingFile.id)))

    @staticmethod
    def create(db: Session, task_uuid: uuid.UUID, title: str,
               held_at: datetime) -> Optional[uuid.UUID]:
        meeting = Meeting(id=uuid.uuid4(), title=title, held_at=held_at)
        minutes = MeetingMinutes(meeting_id=meeting.id, version=1, status=MinutesStatus.WAITING)
        meeting_id = cast(uuid.UUID, meeting.id)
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
            return MeetingRepository.of_task(db, task_uuid)
        return meeting_id

    @staticmethod
    def delete(db: Session, meeting_id: uuid.UUID) -> List[uuid.UUID]:
        """回正在整理的那一版，commit 之後由呼叫的人停下。"""
        minutes = select(MeetingMinutes.id).where(MeetingMinutes.meeting_id == meeting_id)
        items = select(MinutesItem.id).where(MinutesItem.minutes_id.in_(minutes))
        db.execute(delete(MinutesCitation).where(MinutesCitation.item_id.in_(items)))
        for table in (MinutesItem, MinutesOutput, MinutesParticipant, MinutesFile):
            db.execute(delete(table).where(table.minutes_id.in_(minutes)))
        organizing = list(db.scalars(minutes.where(MeetingMinutes.status == MinutesStatus.ORGANIZING)))
        db.execute(delete(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id))
        db.execute(delete(MeetingFile).where(MeetingFile.meeting_id == meeting_id))
        db.execute(delete(Meeting).where(Meeting.id == meeting_id))
        return organizing

    @staticmethod
    def remove_files(db: Session, meeting_id: uuid.UUID, task_uuids: Collection[uuid.UUID],
                     speaker_names: Mapping[uuid.UUID, Mapping[str, str]]) -> List[uuid.UUID]:
        """會議還有別的檔案時。正在整理的那一版改回等著，用剩下的檔案重做；回那一版，commit 之後由呼叫的人停下。"""
        used = select(MinutesFile.minutes_id).join(MeetingMinutes, MeetingMinutes.id == MinutesFile.minutes_id).where(
            MeetingMinutes.meeting_id == meeting_id, MinutesFile.task_uuid.in_(task_uuids)).distinct()
        for minutes_id in db.scalars(used).all():
            _forget_files(db, minutes_id, task_uuids, speaker_names)
        db.execute(delete(MeetingFile).where(
            MeetingFile.meeting_id == meeting_id, MeetingFile.task_uuid.in_(task_uuids)))
        return list(db.scalars(
            update(MeetingMinutes)
            .where(MeetingMinutes.meeting_id == meeting_id, MeetingMinutes.status == MinutesStatus.ORGANIZING)
            .values(status=MinutesStatus.WAITING)
            .returning(MeetingMinutes.id).execution_options(synchronize_session=False)))

    @staticmethod
    def resting_only_on(db: Session, minutes_id: uuid.UUID, task_uuids: Collection[uuid.UUID]) -> List[int]:
        """只根據這些檔案的項目；使用者自己加的沒有出處，不在裡面。"""
        on_others = func.count(case((MinutesCitation.task_uuid.not_in(task_uuids), 1)))
        return list(db.scalars(
            select(MinutesCitation.item_id).join(MinutesItem, MinutesItem.id == MinutesCitation.item_id)
            .where(MinutesItem.minutes_id == minutes_id)
            .group_by(MinutesCitation.item_id).having(on_others == 0)))

    @staticmethod
    def latest(db: Session, meeting_id: uuid.UUID, *,
               status: Optional[MinutesStatus] = None) -> Optional[MeetingMinutes]:
        query = select(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id)
        if status is not None:
            query = query.where(MeetingMinutes.status == status)
        return db.scalar(query.order_by(MeetingMinutes.version.desc()).limit(1))

    @staticmethod
    def ready(db: Session) -> List[ReadyMinutes]:
        minutes, log = MeetingMinutes, TranscriptionLog
        transcribed = func.count(case((log.status == TaskStatus.COMPLETED, 1)))
        rows = db.execute(
            select(minutes.id, minutes.requested_at, minutes.created_at, func.max(log.completed_at))
            .join(MeetingFile, MeetingFile.meeting_id == minutes.meeting_id)
            .outerjoin(log, log.task_uuid == MeetingFile.task_uuid)
            .where(minutes.status == MinutesStatus.WAITING)
            .group_by(minutes.id).having(transcribed == func.count(MeetingFile.id)))
        return [ReadyMinutes(minutes_id, requested_at, max(added_at, transcribed_at or added_at))
                for minutes_id, requested_at, added_at, transcribed_at in rows]

    @staticmethod
    def request(db: Session, meeting_id: uuid.UUID) -> None:
        db.execute(update(MeetingMinutes)
                   .where(MeetingMinutes.meeting_id == meeting_id, MeetingMinutes.status == MinutesStatus.WAITING,
                          MeetingMinutes.requested_at.is_(None))
                   .values(requested_at=datetime.now()))
        db.commit()

    @staticmethod
    def cancel(db: Session, meeting_id: uuid.UUID) -> List[uuid.UUID]:
        """回正在整理的那一版，由呼叫的人停下。"""
        def cancelled(status: MinutesStatus) -> List[uuid.UUID]:
            return list(db.scalars(
                update(MeetingMinutes).where(MeetingMinutes.meeting_id == meeting_id, MeetingMinutes.status == status)
                .values(status=MinutesStatus.CANCELLED, ended_at=datetime.now())
                .returning(MeetingMinutes.id).execution_options(synchronize_session=False)))

        cancelled(MinutesStatus.WAITING)
        organizing = cancelled(MinutesStatus.ORGANIZING)
        db.commit()
        return organizing

    @staticmethod
    def add_version(db: Session, meeting_id: uuid.UUID) -> None:
        latest = MeetingRepository.latest(db, meeting_id)
        if latest is not None and cast(str, latest.status) in UNFINISHED:
            return
        version = cast(int, latest.version) + 1 if latest is not None else 1
        try:
            db.add(MeetingMinutes(meeting_id=meeting_id, version=version, status=MinutesStatus.WAITING,
                                  requested_at=datetime.now()))
            db.flush()
            if not _exists(db, Meeting.id, meeting_id):
                db.rollback()
                return
            db.commit()
        except IntegrityError:
            db.rollback()

    @staticmethod
    def start(db: Session, minutes_id: uuid.UUID) -> Optional[Meeting]:
        if not _changed(db, minutes_id, *UNFINISHED, status=MinutesStatus.ORGANIZING, started_at=datetime.now()):
            return None
        for table in (MinutesOutput, MinutesParticipant, MinutesFile):
            db.execute(delete(table).where(table.minutes_id == minutes_id))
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
    def complete(db: Session, minutes_id: uuid.UUID, items: Sequence[Item]) -> bool:
        if not _changed(db, minutes_id, MinutesStatus.ORGANIZING,
                        status=MinutesStatus.COMPLETED, ended_at=datetime.now()):
            db.rollback()
            return False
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
        return True

    @staticmethod
    def fail(db: Session, minutes_id: uuid.UUID, error_code: ErrorCode) -> None:
        _changed(db, minutes_id, *UNFINISHED, status=MinutesStatus.FAILED, error_code=error_code,
                 ended_at=datetime.now())
        db.commit()

    @staticmethod
    def wait_again(db: Session, minutes_id: uuid.UUID) -> None:
        _changed(db, minutes_id, MinutesStatus.ORGANIZING, status=MinutesStatus.WAITING)
        db.commit()

    @staticmethod
    def resume(db: Session) -> int:
        later = aliased(MeetingMinutes)
        stopped = MeetingMinutes.status.in_((MinutesStatus.ORGANIZING, MinutesStatus.LANGUAGE_MODEL_NOT_OPEN))
        organized_since = exists().where(
            later.meeting_id == MeetingMinutes.meeting_id, later.version > MeetingMinutes.version)
        resumed = cast(CursorResult, db.execute(
            update(MeetingMinutes).where(stopped, ~organized_since).values(status=MinutesStatus.WAITING)
            .execution_options(synchronize_session=False))).rowcount
        db.commit()
        return resumed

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


def _forget_files(db: Session, minutes_id: uuid.UUID, task_uuids: Collection[uuid.UUID],
                  speaker_names: Mapping[uuid.UUID, Mapping[str, str]]) -> None:
    """原始輸出全部刪：摘要那一步看過每個檔案，分不出哪一份沒有用到它們。"""
    resting_only_on_them = MeetingRepository.resting_only_on(db, minutes_id, task_uuids)
    items = select(MinutesItem.id).where(MinutesItem.minutes_id == minutes_id)
    db.execute(delete(MinutesCitation).where(
        MinutesCitation.item_id.in_(items), MinutesCitation.task_uuid.in_(task_uuids)))
    db.execute(delete(MinutesItem).where(MinutesItem.id.in_(resting_only_on_them)))

    shown, gone = {}, {}
    for person in MeetingRepository.participants(db, minutes_id):
        code, speaker, task_uuid = cast(str, person.code), cast(str, person.speaker), cast(uuid.UUID, person.task_uuid)
        if task_uuid in task_uuids:
            gone[code] = speaker_names[task_uuid].get(speaker, speaker)
        shown[code] = gone.get(code, f"[{code}]")
    for code, name in gone.items():
        db.execute(update(MinutesItem).where(MinutesItem.minutes_id == minutes_id, MinutesItem.assignee_code == code)
                   .values(assignee_code=None, assignee_name=name).execution_options(synchronize_session=False))
    for item in MeetingRepository.items(db, minutes_id):
        for column in ("text", "matter", "due_text", "assignee_name"):
            written = getattr(item, column)
            setattr(item, column, None if written is None else with_names(written, shown))

    db.execute(delete(MinutesOutput).where(MinutesOutput.minutes_id == minutes_id))
    for table in (MinutesParticipant, MinutesFile):
        db.execute(delete(table).where(table.minutes_id == minutes_id, table.task_uuid.in_(task_uuids)))


def _exists(db: Session, key: Any, value: uuid.UUID) -> bool:
    return db.scalar(select(key).where(key == value)) is not None


def _changed(db: Session, minutes_id: uuid.UUID, *expected: MinutesStatus, **values: Any) -> bool:
    result = cast(CursorResult, db.execute(
        update(MeetingMinutes).where(MeetingMinutes.id == minutes_id, MeetingMinutes.status.in_(expected))
        .values(**values)))
    return result.rowcount == 1
