"""校正後版本不另外存，由原始轉錄套上最新的校正紀錄算出來（ADR 0011）：

1. 一個片段的文字，是它最新一筆「文字」紀錄的改後；沒有紀錄就是原始轉錄。說話者同理。
2. 刪掉片段是一筆「文字」紀錄，改後是空字串。還原是再記一筆。
3. 一個說話者編號現在的名稱，是它最新一筆「說話者名稱」紀錄的改後；空的就是沒有名稱。

「最新」看紀錄的編號（自動遞增的 ``id``），不看時間。
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Callable, Collection, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple, cast

from sqlalchemy import case, distinct, func, update
from sqlalchemy.orm import Session

from app.core import word_timings
from app.database.models import CorrectionRecord, TranscriptionLog, TranscriptSegment
from app.repositories.transcript_segment_repository import TranscriptSegmentRepository
from app.services import audio_store
from app.utils.identifiers import coerce_uuid


class CorrectionField(StrEnum):
    TEXT = "text"
    SPEAKER = "speaker"
    SPEAKER_NAME = "speaker_name"


SEGMENT_FIELDS = (CorrectionField.TEXT, CorrectionField.SPEAKER)

_SPEAKER_NUMBER = re.compile(r"S(\d+)")


def speaker_name_key(name: str) -> str:
    return unicodedata.normalize("NFKC", name).casefold()


class SpeakerNameRefused(Exception):
    pass


class UnknownSpeaker(SpeakerNameRefused):
    pass


class SpeakerNameTaken(SpeakerNameRefused):
    def __init__(self, speaker: str, name: str):
        super().__init__(f"{speaker} 已經叫「{name}」：同一個任務裡兩位說話者不能取同一個名稱")


class ReviewState(StrEnum):
    VERIFIED = "verified"
    FLAGGED = "flagged"


@dataclass(frozen=True)
class Correction:
    target: str
    field: CorrectionField
    new_value: Optional[str]


@dataclass(frozen=True)
class SegmentContent:
    seg_key: str
    text: str
    speaker: Optional[str]
    original_text: str

    @property
    def deleted(self) -> bool:
        return _is_deleted(self.text)


@dataclass(frozen=True)
class OperationResult:
    operation_id: Optional[uuid.UUID]
    seg_keys: Tuple[str, ...] = ()


@dataclass(frozen=True)
class UndoResult:
    """復原一次操作的結果。"""

    restored: int
    skipped: int
    operation_id: Optional[uuid.UUID]
    seg_keys: Tuple[str, ...] = ()


@dataclass(frozen=True)
class OperationSize:
    record_count: int
    segment_count: int


@dataclass(frozen=True)
class SegmentRecord:
    id: int
    field: CorrectionField
    old_value: Optional[str]
    new_value: Optional[str]
    operation_id: uuid.UUID
    created_at: Optional[datetime]
    operation: OperationSize


@dataclass(frozen=True)
class SegmentHistory:
    original_text: str
    original_speaker: Optional[str]
    records: Tuple[SegmentRecord, ...]


_Key = Tuple[CorrectionField, str]


def _key(record: CorrectionRecord) -> _Key:
    return CorrectionField(record.field), str(record.target)


def _old(record: CorrectionRecord) -> Optional[str]:
    return cast(Optional[str], record.old_value)


def _new(record: CorrectionRecord) -> Optional[str]:
    return cast(Optional[str], record.new_value)


def _normalized(field: CorrectionField, value: Optional[str]) -> Optional[str]:
    if field == CorrectionField.SPEAKER:
        return value or None
    return value or ""


def _current(latest: Dict[_Key, CorrectionRecord], key: _Key, original: Optional[str]) -> Optional[str]:
    record = latest.get(key)
    return _normalized(key[0], original) if record is None else _new(record)


def _is_deleted(text: Optional[str]) -> bool:
    return not (text or "").strip()


def _task_uuid(task_uuid) -> uuid.UUID:
    value = coerce_uuid(task_uuid)
    if value is None:
        raise ValueError("task_uuid 格式不正確")
    return value


def _records(db: Session, task_uuid: uuid.UUID, *conditions) -> List[CorrectionRecord]:
    return (
        db.query(CorrectionRecord)
        .filter(CorrectionRecord.task_uuid == task_uuid, *conditions)
        .order_by(CorrectionRecord.id)
        .all()
    )


def _latest(records: Sequence[CorrectionRecord]) -> Dict[_Key, CorrectionRecord]:
    return {_key(r): r for r in records}


def _lock_task(db: Session, task_uuid: uuid.UUID) -> None:
    """對任務紀錄執行一次不改任何值的 UPDATE，兩種資料庫都會鎖到 commit 為止：
    SQLite（免安裝模式）從這裡開始交易並拿到寫入鎖；Postgres（Docker 模式）鎖住任務那一列，
    而且 READ COMMITTED 之後的查詢讀得到別人剛寫完的紀錄。所以這一步要在讀現在的內容之前。

    SQLite 不強制外鍵，不擋的話說話者名稱的紀錄會變成孤兒。
    """
    locked = db.execute(
        update(TranscriptionLog)
        .where(TranscriptionLog.task_uuid == task_uuid)
        .values(status=TranscriptionLog.status)
        .execution_options(synchronize_session=False)
    )
    if not getattr(locked, "rowcount", 0):
        db.rollback()
        raise ValueError("找不到任務紀錄")


_MAX_IN_VALUES = 500
"""SQLite 一個語句能帶的參數有上限，較舊的版本是 999 個。"""


class _CurrentContent:
    def __init__(self, db: Session, task_uuid: uuid.UUID):
        _lock_task(db, task_uuid)
        self._db = db
        self._task_uuid = task_uuid
        self._audio_filename = cast(Optional[str], db.query(TranscriptionLog.audio_filename)
                                    .filter(TranscriptionLog.task_uuid == task_uuid).scalar())
        self._segments = {str(row.seg_key): row
                          for row in TranscriptSegmentRepository.list_for_task(db, task_uuid)}
        self._latest = _latest(_records(db, task_uuid))
        self.recorded: List[CorrectionRecord] = []
        self._wrote_review_state = False

    def __enter__(self) -> _CurrentContent:
        return self

    def __exit__(self, error_type, _error, _traceback) -> None:
        if error_type is not None:
            self._db.rollback()
            return
        self._db.add_all(self.recorded)
        self._db.commit()
        if self.recorded or self._wrote_review_state:
            audio_store.restart_retention(self._audio_filename)

    def value(self, key: _Key) -> Optional[str]:
        field, target = key
        segment = self._segments.get(target)
        original = None
        if segment is not None and field == CorrectionField.TEXT:
            original = cast(Optional[str], segment.text)
        elif segment is not None and field == CorrectionField.SPEAKER:
            original = cast(Optional[str], segment.speaker)
        return _current(self._latest, key, original)

    def speaker_names(self) -> Dict[str, str]:
        names = {target: self.value((field, target)) for field, target in self._latest
                 if field == CorrectionField.SPEAKER_NAME}
        return {target: name for target, name in names.items() if name}

    def name_taken(self, key: _Key, value: Optional[str]) -> bool:
        field, target = key
        if field != CorrectionField.SPEAKER_NAME or not value:
            return False
        wanted = speaker_name_key(value)
        return any(other != target and speaker_name_key(name) == wanted
                   for other, name in self.speaker_names().items())

    def segments(self) -> Iterator[SegmentContent]:
        for seg_key in list(self._segments):
            yield SegmentContent(
                seg_key=seg_key,
                text=self.value((CorrectionField.TEXT, seg_key)) or "",
                speaker=self.value((CorrectionField.SPEAKER, seg_key)),
                original_text=cast(Optional[str], self._segments[seg_key].text) or "",
            )

    def review_state(self, seg_key: str) -> Optional[ReviewState]:
        if seg_key not in self._segments:
            raise ValueError(f"這個任務沒有片段 {seg_key}")
        value = cast(Optional[str], self._segments[seg_key].review_state)
        return ReviewState(value) if value else None

    def seg_keys(self) -> List[str]:
        return list(self._segments)

    def set_review_state(self, seg_key: str, state: Optional[ReviewState]) -> None:
        self.set_review_states([seg_key], state)

    def set_review_states(self, seg_keys: Sequence[str], state: Optional[ReviewState]) -> None:
        unknown = [seg_key for seg_key in seg_keys if seg_key not in self._segments]
        if unknown:
            raise ValueError(f"這個任務沒有片段 {unknown[0]}")
        value = ReviewState(state).value if state else None
        for at in range(0, len(seg_keys), _MAX_IN_VALUES):
            self._db.execute(
                update(TranscriptSegment)
                .where(TranscriptSegment.task_uuid == self._task_uuid,
                       TranscriptSegment.seg_key.in_(list(seg_keys[at:at + _MAX_IN_VALUES])))
                .values(review_state=value)
                .execution_options(synchronize_session=False)
            )
        if seg_keys:
            self._wrote_review_state = True

    def change(self, key: _Key, new_value: Optional[str], operation_id: uuid.UUID) -> None:
        field, target = key
        if field in SEGMENT_FIELDS and target not in self._segments:
            raise ValueError(f"這個任務沒有片段 {target}")
        old = self.value(key)
        new = _normalized(field, new_value)
        if new == old:
            return
        record = CorrectionRecord(task_uuid=self._task_uuid, target=target, field=field.value,
                                  old_value=old, new_value=new, operation_id=operation_id)
        self.recorded.append(record)
        self._latest[key] = record


def _operation_sizes(db: Session, task_uuid: uuid.UUID, operations: Collection[uuid.UUID]) -> Dict[uuid.UUID, OperationSize]:
    if not operations:
        return {}
    segment_target = case(
        (CorrectionRecord.field.in_([field.value for field in SEGMENT_FIELDS]), CorrectionRecord.target))
    rows = (
        db.query(CorrectionRecord.operation_id, func.count(CorrectionRecord.id), func.count(distinct(segment_target)))
        .filter(CorrectionRecord.task_uuid == task_uuid, CorrectionRecord.operation_id.in_(list(operations)))
        .group_by(CorrectionRecord.operation_id)
        .all()
    )
    return {cast(uuid.UUID, operation): OperationSize(record_count=int(records), segment_count=int(segments))
            for operation, records, segments in rows}


class CorrectionRepository:
    @staticmethod
    def record_operation(db: Session, task_uuid, corrections: Sequence[Correction], *,
                         review_states: Optional[Mapping[str, Optional[ReviewState]]] = None,
                         ) -> Optional[uuid.UUID]:
        operation_id = uuid.uuid4()
        with _CurrentContent(db, _task_uuid(task_uuid)) as content:
            for correction in corrections:
                content.change((CorrectionField(correction.field), correction.target),
                               correction.new_value, operation_id)
            for seg_key, state in (review_states or {}).items():
                content.set_review_state(seg_key, state)
        return operation_id if content.recorded else None

    @staticmethod
    def change_review_states(db: Session, task_uuid, review_state: Optional[ReviewState], *,
                             only_if: Optional[ReviewState],
                             seg_keys: Optional[Collection[str]] = None) -> List[str]:
        with _CurrentContent(db, _task_uuid(task_uuid)) as content:
            in_task = content.seg_keys()
            wanted = set(in_task if seg_keys is None else seg_keys)
            unknown = wanted.difference(in_task)
            if unknown:
                raise ValueError(f"這個任務沒有片段 {min(unknown)}")
            changed = [seg_key for seg_key in in_task
                       if seg_key in wanted and content.review_state(seg_key) == only_if]
            content.set_review_states(changed, review_state)
        return changed

    @staticmethod
    def record_operation_over_segments(db: Session, task_uuid,
                                       plan: Callable[[SegmentContent], Iterable[Correction]],
                                       ) -> OperationResult:
        operation_id = uuid.uuid4()
        with _CurrentContent(db, _task_uuid(task_uuid)) as content:
            for segment in content.segments():
                for correction in plan(segment):
                    content.change((CorrectionField(correction.field), correction.target),
                                   correction.new_value, operation_id)
            seg_keys = tuple(dict.fromkeys(str(r.target) for r in content.recorded
                                           if CorrectionField(r.field) in SEGMENT_FIELDS))
        return OperationResult(operation_id=operation_id if content.recorded else None, seg_keys=seg_keys)

    @staticmethod
    def reassign_speaker(db: Session, task_uuid, from_speaker: Optional[str], to_speaker: str) -> OperationResult:
        source = _normalized(CorrectionField.SPEAKER, from_speaker)
        return CorrectionRepository.record_operation_over_segments(
            db, task_uuid,
            lambda segment: ([Correction(target=segment.seg_key, field=CorrectionField.SPEAKER, new_value=to_speaker)]
                             if segment.speaker == source else []))

    @staticmethod
    def set_speaker_name(db: Session, task_uuid, speaker: str, name: str) -> Optional[uuid.UUID]:
        """另一位說話者現在的名稱和 ``name`` 看起來一樣時，那一位還有片段就丟 :class:`SpeakerNameTaken`；
        已經沒有片段時名稱從它移過來，和這一筆記在同一次操作裡，一次復原兩筆都回去。
        """
        operation_id = uuid.uuid4()
        with _CurrentContent(db, _task_uuid(task_uuid)) as content:
            present = {segment.speaker for segment in content.segments()}
            if speaker not in present:
                raise UnknownSpeaker(speaker)
            if name:
                wanted = speaker_name_key(name)
                for other, other_name in content.speaker_names().items():
                    if other == speaker or speaker_name_key(other_name) != wanted:
                        continue
                    if other in present:
                        raise SpeakerNameTaken(other, other_name)
                    content.change((CorrectionField.SPEAKER_NAME, other), "", operation_id)
            content.change((CorrectionField.SPEAKER_NAME, speaker), name, operation_id)
        return operation_id if content.recorded else None

    @staticmethod
    def undo_operation(db: Session, task_uuid, operation_id) -> Optional[UndoResult]:
        uuid_val = _task_uuid(task_uuid)
        operation = coerce_uuid(operation_id)
        if operation is None:
            return None
        records = _records(db, uuid_val, CorrectionRecord.operation_id == operation)
        if not records:
            return None
        undo_id = uuid.uuid4()
        changed_since: set[_Key] = set()
        with _CurrentContent(db, uuid_val) as content:
            for record in reversed(records):
                key = _key(record)
                if key in changed_since or content.value(key) != _new(record) or content.name_taken(key, _old(record)):
                    changed_since.add(key)
                    continue
                content.change(key, _old(record), undo_id)
        restored = len(content.recorded)
        seg_keys = dict.fromkeys(target for field, target in map(_key, records) if field in SEGMENT_FIELDS)
        return UndoResult(restored=restored, skipped=len(records) - restored,
                          operation_id=undo_id if restored else None, seg_keys=tuple(seg_keys))

    @staticmethod
    def corrected_version(db: Session, task_uuid,
                          seg_keys: Optional[Collection[str]] = None) -> List[Dict[str, Any]]:
        uuid_val = _task_uuid(task_uuid)
        only = () if seg_keys is None else (CorrectionRecord.target.in_(list(seg_keys)),)
        latest = _latest(_records(db, uuid_val, *only))
        version = []
        for segment in TranscriptSegmentRepository.segments_for_task(db, uuid_val, seg_keys):
            text_key = (CorrectionField.TEXT, segment["seg_key"])
            speaker_key = (CorrectionField.SPEAKER, segment["seg_key"])
            original_text = _normalized(CorrectionField.TEXT, segment["text"])
            original_speaker = _normalized(CorrectionField.SPEAKER, segment["speaker"])
            text = _current(latest, text_key, original_text)
            speaker = _current(latest, speaker_key, original_speaker)
            text_changed = text != original_text
            deleted = _is_deleted(text)
            text_record = latest.get(text_key)
            words = segment["words"]
            if text_changed:
                words = word_timings.for_corrected_text(
                    original_text or "", words, text or "", start=segment["start"], end=segment["end"])
            version.append({
                **segment,
                "text": text,
                "speaker": speaker,
                "words": words,
                "original_text": original_text,
                "original_speaker": original_speaker,
                "corrected": text_changed or speaker != original_speaker,
                "deleted": deleted,
                "deleted_text": _old(text_record) if deleted and text_record is not None else None,
                "has_correction_records": text_key in latest or speaker_key in latest,
            })
        return version

    @staticmethod
    def records_for_segment(db: Session, task_uuid, seg_key: str) -> List[CorrectionRecord]:
        return _records(db, _task_uuid(task_uuid), CorrectionRecord.target == seg_key,
                        CorrectionRecord.field.in_([field.value for field in SEGMENT_FIELDS]))

    @staticmethod
    def segment_history(db: Session, task_uuid, seg_key: str) -> Optional[SegmentHistory]:
        uuid_val = _task_uuid(task_uuid)
        segments = TranscriptSegmentRepository.list_for_task(db, uuid_val, [seg_key])
        if not segments:
            return None
        segment = segments[0]
        records = CorrectionRepository.records_for_segment(db, uuid_val, seg_key)
        sizes = _operation_sizes(db, uuid_val, {cast(uuid.UUID, r.operation_id) for r in records})
        return SegmentHistory(
            original_text=cast(str, _normalized(CorrectionField.TEXT, cast(Optional[str], segment.text))),
            original_speaker=_normalized(CorrectionField.SPEAKER, cast(Optional[str], segment.speaker)),
            records=tuple(
                SegmentRecord(id=cast(int, r.id), field=CorrectionField(r.field), old_value=_old(r), new_value=_new(r),
                              operation_id=cast(uuid.UUID, r.operation_id),
                              created_at=cast(Optional[datetime], r.created_at),
                              operation=sizes[cast(uuid.UUID, r.operation_id)])
                for r in records),
        )

    @staticmethod
    def speaker_names(db: Session, task_uuid) -> Dict[str, str]:
        records = _records(db, _task_uuid(task_uuid),
                           CorrectionRecord.field == CorrectionField.SPEAKER_NAME.value)
        names = {target: _new(r) for (_, target), r in _latest(records).items()}
        return {target: name for target, name in names.items() if name}

    @staticmethod
    def next_speaker(db: Session, task_uuid) -> str:
        uuid_val = _task_uuid(task_uuid)
        used: Set[Optional[str]] = {
            row[0] for row in db.query(TranscriptSegment.speaker)
            .filter(TranscriptSegment.task_uuid == uuid_val).distinct()}
        for field, target, new_value in (
                db.query(CorrectionRecord.field, CorrectionRecord.target, CorrectionRecord.new_value)
                .filter(CorrectionRecord.task_uuid == uuid_val,
                        CorrectionRecord.field.in_([CorrectionField.SPEAKER.value,
                                                    CorrectionField.SPEAKER_NAME.value]))):
            used.add(target if field == CorrectionField.SPEAKER_NAME.value else new_value)
        numbers = [int(m.group(1)) for m in (_SPEAKER_NUMBER.fullmatch(s or "") for s in used) if m]
        return f"S{max(numbers) + 1 if numbers else 0}"

    @staticmethod
    def tasks_with_records(db: Session, task_uuids: Iterable[Any]) -> Set[str]:
        uuids = [u for u in (coerce_uuid(t) for t in task_uuids) if u is not None]
        if not uuids:
            return set()
        rows = (
            db.query(CorrectionRecord.task_uuid)
            .filter(CorrectionRecord.task_uuid.in_(uuids))
            .distinct()
            .all()
        )
        return {str(row[0]) for row in rows}

    @staticmethod
    def touched_by_user(db: Session, task_uuid) -> bool:
        uuid_val = _task_uuid(task_uuid)
        has_record = db.query(
            db.query(CorrectionRecord).filter(CorrectionRecord.task_uuid == uuid_val).exists()
        ).scalar()
        if has_record:
            return True
        return bool(db.query(
            db.query(TranscriptSegment)
            .filter(TranscriptSegment.task_uuid == uuid_val,
                    TranscriptSegment.review_state.isnot(None),
                    TranscriptSegment.review_state != "")
            .exists()
        ).scalar())

    @staticmethod
    def delete_for_task(db: Session, task_uuid, *, commit: bool = True) -> int:
        """SQLite 預設不強制外鍵，不能只靠 ``ON DELETE CASCADE``。"""
        uuid_val = coerce_uuid(task_uuid)
        if uuid_val is None:
            return 0
        deleted = (
            db.query(CorrectionRecord)
            .filter(CorrectionRecord.task_uuid == uuid_val)
            .delete(synchronize_session=False)
        )
        if commit:
            db.commit()
        return deleted
