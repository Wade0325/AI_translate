from __future__ import annotations

import json
from typing import Any, Collection, Dict, Iterable, List, Optional, Set

from sqlalchemy.orm import Session

from app.database.models import TranscriptSegment
from app.utils.identifiers import coerce_uuid


def _to_row_values(seg: Dict[str, Any], seq: int) -> Dict[str, Any]:
    words = seg.get("words")
    return {
        "seg_key": str(seg.get("seg_key", seq)),
        "seq": int(seg.get("seq", seq)),
        "start_sec": float(seg.get("start", 0.0)),
        "end_sec": None if seg.get("end") is None else float(seg["end"]),
        "speaker": seg.get("speaker"),
        "text": seg.get("text"),
        "text_alt": seg.get("text_alt"),
        "source": seg.get("source"),
        "words_json": json.dumps(words, ensure_ascii=False) if words else None,
        "speaker_confidence": seg.get("speaker_confidence"),
    }


class TranscriptSegmentRepository:
    @staticmethod
    def replace_for_task(db: Session, task_uuid, segments: List[Dict[str, Any]]) -> int:
        """只給沒有校正紀錄與確認狀態的任務用：校正紀錄照片段鍵對回片段，換掉片段就會套到別的文字上。"""
        uuid_val = coerce_uuid(task_uuid)
        if uuid_val is None:
            return 0
        TranscriptSegmentRepository.delete_for_task(db, uuid_val, commit=False)
        rows = [TranscriptSegment(task_uuid=uuid_val, **_to_row_values(seg, seq))
                for seq, seg in enumerate(segments)]
        db.add_all(rows)
        db.flush()
        return len(rows)

    @staticmethod
    def list_for_task(db: Session, task_uuid,
                      seg_keys: Optional[Collection[str]] = None) -> List[TranscriptSegment]:
        uuid_val = coerce_uuid(task_uuid)
        if uuid_val is None:
            return []
        query = db.query(TranscriptSegment).filter(TranscriptSegment.task_uuid == uuid_val)
        if seg_keys is not None:
            query = query.filter(TranscriptSegment.seg_key.in_(list(seg_keys)))
        return query.order_by(TranscriptSegment.seq).all()

    @staticmethod
    def tasks_with_segments(db: Session, task_uuids: Iterable[Any]) -> Set[str]:
        uuids = [u for u in (coerce_uuid(t) for t in task_uuids) if u is not None]
        if not uuids:
            return set()
        rows = (
            db.query(TranscriptSegment.task_uuid)
            .filter(TranscriptSegment.task_uuid.in_(uuids))
            .distinct()
            .all()
        )
        return {str(row[0]) for row in rows}

    @staticmethod
    def segments_for_task(db: Session, task_uuid,
                          seg_keys: Optional[Collection[str]] = None) -> List[Dict[str, Any]]:
        return [
            {"seg_key": row.seg_key, "seq": row.seq, "start": row.start_sec, "end": row.end_sec,
             "speaker": row.speaker, "text": row.text, "text_alt": row.text_alt,
             "source": row.source, "words": TranscriptSegmentRepository.words(row),
             "speaker_confidence": row.speaker_confidence, "review_state": row.review_state or None}
            for row in TranscriptSegmentRepository.list_for_task(db, task_uuid, seg_keys)
        ]

    @staticmethod
    def delete_for_task(db: Session, task_uuid, *, commit: bool = True) -> int:
        uuid_val = coerce_uuid(task_uuid)
        if uuid_val is None:
            return 0
        deleted = (
            db.query(TranscriptSegment)
            .filter(TranscriptSegment.task_uuid == uuid_val)
            .delete(synchronize_session=False)
        )
        if deleted and commit:
            db.commit()
        return deleted

    @staticmethod
    def words(row: TranscriptSegment) -> Optional[List[Dict[str, Any]]]:
        if not row.words_json:
            return None
        try:
            return json.loads(row.words_json)
        except (TypeError, ValueError):
            return None
