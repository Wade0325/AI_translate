from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Optional

from tests.support.fake_provider import FAKE_MODEL

SPANS = [{"start": 0.0, "end": 2.3}, {"start": 4.7, "end": 7.3}, {"start": 9.7, "end": 12.0}]

DURATION = 12.0


@dataclass(frozen=True)
class OlderFile:
    file_uid: str
    spans: Optional[list] = None
    sent: bool = True


def sent_by_previous_release(db, batch_id: str, name: str, files: list[OlderFile]) -> dict[str, str]:
    """寫進上一個發布版本（#115 之前）送出批次之後存下的樣子：批次在輪詢中。"""
    sent = {str(position): {"file_uid": file.file_uid, "original_filename": f"{file.file_uid}.wav",
                            "vad_segments": file.spans}
            for position, file in enumerate(files) if file.sent}
    return _write(db, batch_id, name, sent, recorded=[file.file_uid for file in files],
                  not_sent={file.file_uid for file in files if not file.sent})


def sent_between_115_and_116(db, batch_id: str, name: str,
                             files: list[tuple[str, str]]) -> dict[str, str]:
    sent = {str(index): {"file_uid": file_uid, "original_filename": f"{file_uid}.wav",
                         "file_path": path, "vad_segments": SPANS}
            for index, (file_uid, path) in enumerate(files)}
    return _write(db, batch_id, name, sent, recorded=[file_uid for file_uid, _ in files],
                  not_sent=set())


def finished_by_previous_release(db, batch_id: str, task_uuids: dict[str, str],
                                 lrcs: dict[str, Optional[str]]) -> None:
    from app.database.models import BatchJob, TranscriptionLog

    results = {}
    for file_uid, lrc in lrcs.items():
        record = db.get(TranscriptionLog, uuid.UUID(task_uuids[file_uid]))
        if lrc is None:
            record.status = "FAILED"
            record.error_message = "[[音檔無法解碼]]"
            continue
        record.status = "COMPLETED"
        record.lrc_content = lrc
        record.audio_duration_seconds = DURATION
        record.total_tokens = 240_000
        record.cost = 0.15
        record.service_tier_used = "batch"
        results[file_uid] = {"task_uuid": task_uuids[file_uid], "transcripts": {"lrc": lrc}}
    job = db.get(BatchJob, batch_id)
    job.status = "COMPLETED"
    job.results_json = json.dumps(results, ensure_ascii=False)
    db.commit()


def unreadable_older_batch(db, batch_id: str, status: str = "POLLING",
                           file_list: Optional[str] = None) -> None:
    from app.database.models import BatchJob

    db.add(BatchJob(
        batch_id=batch_id, status=status, gemini_job_name=f"batches/{batch_id}", file_count=1,
        celery_task_id="older-run",
        file_mapping_json=file_list or json.dumps(
            {"0": {"file_uid": "unreadable", "original_filename": "unreadable.wav"}}),
        results_json=json.dumps({}) if status == "COMPLETED" else None))
    db.commit()


def start_this_version(engine) -> None:
    from sqlalchemy.orm import sessionmaker

    from app.tasks import older_batches

    with sessionmaker(bind=engine)() as db:
        older_batches.add_file_rows(db)


def _write(db, batch_id: str, name: str, sent: dict, *, recorded: list[str],
           not_sent: set[str]) -> dict[str, str]:
    from app.database.models import BatchJob, TranscriptionLog

    task_uuids = {file_uid: str(uuid.uuid4()) for file_uid in recorded}
    db.add(BatchJob(
        batch_id=batch_id, session_id=batch_id, status="POLLING", gemini_job_name=name,
        task_params_json=json.dumps({"model": FAKE_MODEL, "provider": "fake",
                                     "source_lang": "ja", "target_lang": None, "prompt": ""}),
        file_mapping_json=json.dumps(sent),
        file_durations_json=json.dumps({file_uid: DURATION for file_uid in recorded}),
        file_log_uuids_json=json.dumps(task_uuids),
        celery_task_id="older-run", file_count=len(recorded)))
    db.flush()
    for file_uid in recorded:
        failed = file_uid in not_sent
        db.add(TranscriptionLog(
            task_uuid=uuid.UUID(task_uuids[file_uid]), file_uid=file_uid,
            original_filename=f"{file_uid}.wav", status="FAILED" if failed else "PROCESSING",
            error_message="檔案上傳失敗: 讀不到檔案" if failed else None,
            model_used=FAKE_MODEL, provider="fake", source_language="ja", is_batch=True,
            batch_id=batch_id, session_id=batch_id))
    db.commit()
    return task_uuids
