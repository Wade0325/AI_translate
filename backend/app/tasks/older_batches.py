import json
import uuid
from typing import List, Optional

from sqlalchemy import exists
from sqlalchemy.orm import Session

from app.core.task_status import TaskStatus
from app.database.models import BatchFile, BatchJob, TranscriptionLog
from app.database.session import without_db_details
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.transcription.silence_removal import SpeechTimeline
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


def add_file_rows(db: Session, batch_id: Optional[str] = None) -> int:
    query = db.query(BatchJob.batch_id, BatchJob.file_mapping_json, BatchJob.file_durations_json,
                     BatchJob.file_log_uuids_json).filter(
        BatchJob.file_mapping_json.isnot(None),
        ~exists().where(BatchFile.batch_id == BatchJob.batch_id))
    if batch_id is not None:
        query = query.filter(BatchJob.batch_id == batch_id)
    older = query.all()
    added = 0
    for older_id, sent, durations, task_uuids in older:
        try:
            rows = _rows(db, older_id, json.loads(sent), json.loads(durations or "{}"),
                         json.loads(task_uuids or "{}"))
            if not rows:
                logger.warning(f"舊版送出的批次 {older_id} 沒有記下任務紀錄 id，不補列")
                continue
            db.add_all(rows)
            db.commit()
            added += 1
        except Exception as e:
            db.rollback()
            logger.warning(f"舊版送出的批次 {older_id} 沒有補上列: {without_db_details(e)!r}")
    return added


def _rows(db: Session, batch_id: str, sent: dict, durations: dict,
          task_uuids: dict) -> List[BatchFile]:
    requests = {
        entry["file_uid"]: (request_index, entry)
        for request_index, (_, entry) in enumerate(
            sorted(sent.items(), key=lambda item: int(item[0])))
    }
    records = TranscriptionLogRepository()
    rows = []
    for seq, (file_uid, task_uuid) in enumerate(task_uuids.items()):
        request_index, entry = requests.get(file_uid, (None, None))
        record = records.get(db, task_uuid)
        duration = durations.get(file_uid)
        rows.append(BatchFile(
            task_uuid=uuid.UUID(task_uuid),
            batch_id=batch_id,
            seq=seq,
            file_uid=file_uid,
            original_filename=((entry or {}).get("original_filename")
                               or (record.original_filename if record else None) or file_uid),
            file_path=(entry or {}).get("file_path"),
            audio_duration_seconds=None if duration is None else float(duration),
            speech_view_json=None if entry is None else json.dumps(
                SpeechTimeline.from_serialized(entry.get("vad_segments")).serialized()),
            request_index=request_index,
            status=_result_status(record),
        ))
    return rows


def _result_status(record: Optional[TranscriptionLog]) -> TaskStatus:
    if record is not None and record.status in (TaskStatus.COMPLETED, TaskStatus.PROCESSING):
        return TaskStatus(record.status)
    return TaskStatus.FAILED
