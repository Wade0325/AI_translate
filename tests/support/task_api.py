from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
from httpx import Response

from app.core.task_status import TaskStatus
from app.database.models import BatchJob, TranscriptionLog
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.runtime import run_mode
from tests.support.fake_provider import FAKE_MODEL
from tests.support.synthetic_audio import VOICED, synthetic_audio
from tests.support.synthetic_video import synthetic_video
from tests.support.waiting import TIMEOUT, wait_until

_reader = ThreadPoolExecutor(max_workers=4)


def receive_until(ws, *end: TaskStatus, timeout: float = TIMEOUT) -> list[dict]:
    messages = []
    while not messages or messages[-1]["status_code"] not in end:
        done, _ = wait([_reader.submit(ws.receive_json)], timeout=timeout)
        assert done, f"{timeout} 秒內沒有新的廣播，還沒收到 {'、'.join(end)}；已經收到：{messages}"
        messages.append(done.pop().result())
    return messages


def receive(ws) -> dict:
    return _reader.submit(ws.receive_json).result(timeout=TIMEOUT)


def ping(ws) -> None:
    ws.send_json({"type": "ping"})


def upload(api: TestClient, name: str = "voice.wav", voiced=VOICED,
           length: float | None = None) -> str:
    if name.endswith(".mp4"):
        assert length is None, "合成影片不補靜音"
        with TemporaryDirectory() as folder:
            content = synthetic_video(Path(folder) / "clip.mp4", voiced).read_bytes()
        content_type = "video/mp4"
    else:
        fmt, content_type = ("FLAC", "audio/flac") if name.endswith(".flac") else ("WAV", "audio/wav")
        content = synthetic_audio(fmt, voiced, length)
    response = api.post("/api/v1/upload", files={"file": (name, content, content_type)})
    assert response.status_code == 200, response.text
    return response.json()["filename"]


def post_task(api: TestClient, file_uid: str, name: str = "voice.wav", voiced=VOICED,
              length: float | None = None, **fields) -> Response:
    if "filename" not in fields:
        fields["filename"] = upload(api, name, voiced, length)
    return api.post("/api/v1/tasks", json={
        "file_uid": file_uid, "original_filename": name, "provider": "fake", "model": FAKE_MODEL,
        "source_lang": "ja", **fields})


def send_task(api: TestClient, file_uid: str, name: str = "voice.wav", voiced=VOICED,
              length: float | None = None, **fields) -> str:
    response = post_task(api, file_uid, name, voiced, length, **fields)
    assert response.status_code == 200, response.text
    assert response.json()["file_uid"] == file_uid
    return response.json()["task_uuid"]


def run_task(api: TestClient, file_uid: str, name: str = "voice.wav", voiced=VOICED,
             length: float | None = None, **fields) -> list[dict]:
    return until_ended(send_task(api, file_uid, name, voiced, length, **fields))


def until_ended(task_uuid: str) -> list[dict]:
    """等到任務離開執行模式：那時錄音與暫存檔都收好了，也不會再廣播。回傳它廣播過的每一則。"""
    mode = run_mode.get()
    wait_until(lambda: mode.is_alive(task_uuid) is False,
               so_far=lambda: f"，任務還沒有結束；已經廣播：{broadcasts_of(task_uuid)}")
    return broadcasts_of(task_uuid)


def broadcasts_of(task_uuid: str) -> list[dict]:
    return [message for message in run_mode.get().broadcasts if message["task_uuid"] == task_uuid]


def cancel(api: TestClient, task_uuid: str) -> dict:
    response = api.post(f"/api/v1/tasks/{task_uuid}/cancel")
    assert response.status_code == 200, response.text
    return response.json()


def follow(api: TestClient, file_uid: str, task_uuid: str):
    return api.websocket_connect(f"/api/v1/ws/{file_uid}/tasks/{task_uuid}")


def receive_until_text(ws, text: str) -> dict:
    while (message := receive(ws))["status_text"] != text:
        pass
    return message


def dispatched(ws) -> str:
    task_uuid = receive(ws)["task_uuid"]
    wait_until(lambda: run_mode.get().is_alive(task_uuid))
    return task_uuid


def current_tasks(api: TestClient) -> dict:
    response = api.get("/api/v1/tasks")
    assert response.status_code == 200, response.text
    return response.json()


def file_results(messages: list[dict]) -> dict[str, dict]:
    return {m["file_uid"]: m for m in messages
            if m.get("file_uid") and m["status_code"] in (TaskStatus.COMPLETED, TaskStatus.FAILED)}


def ends(messages: list[dict], names: list[str]) -> list[dict]:
    results = file_results(messages)
    return [results[name] for name in names]


def batch_request(api: TestClient, names: list[str], voiced=VOICED, length: float | None = None,
                  fields_per_file: dict[str, dict] | None = None, **fields) -> dict:
    files = [{"filename": upload(api, name, voiced, length), "original_filename": name, "file_uid": name,
              **(fields_per_file or {}).get(name, {})} for name in names]
    return {"files": files, "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja",
            **fields}


def run_batch(api: TestClient, mode, batch_id: str, names: list[str], **request) -> list[dict]:
    return _batch_until(api, mode, batch_id, names, TaskStatus.BATCH_COMPLETED, **request)


def submit_batch(api: TestClient, mode, batch_id: str, names: list[str], **request) -> list[dict]:
    return _batch_until(api, mode, batch_id, names, TaskStatus.BATCH_SUBMITTED, **request)


def _batch_until(api: TestClient, mode, batch_id: str, names: list[str], until: TaskStatus,
                 **request) -> list[dict]:
    payload = batch_request(api, names, **request)
    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        ws.send_json(payload)
        messages = receive_until(ws, until)
    wait_until(lambda: not mode.is_alive(messages[-1]["task_uuid"]))
    return messages


def recover(api: TestClient, batch_id: str) -> list[dict]:
    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        response = api.post(f"/api/v1/batch/{batch_id}/recover", json={})
        assert response.status_code == 200, response.text
        return receive_until(ws, TaskStatus.BATCH_COMPLETED)


def stored_segments(api: TestClient, task_uuid: str) -> list[dict]:
    return api.get(f"/api/v1/transcripts/{task_uuid}").json()["segments"]


def flat_times(spans: list[dict]) -> list[float]:
    return [t for span in spans for t in (span["start"], span["end"])]


def download(api: TestClient, task_uuid: str, fmt: str) -> str:
    response = api.get(f"/api/v1/history/{task_uuid}/download/{fmt}")
    assert response.status_code == 200
    return response.text


def leftovers(data_dir) -> list[str]:
    return sorted(p.name for p in (data_dir / "temp_uploads").iterdir())


def listed_batch_ids(api: TestClient) -> list[str]:
    return [batch["batch_id"] for batch in api.get("/api/v1/batch/tasks").json()]


def listed(api: TestClient, batch_id: str) -> dict:
    batches = api.get("/api/v1/batch/tasks").json()
    found = [batch for batch in batches if batch["batch_id"] == batch_id]
    assert len(found) == 1, batches
    return found[0]


def shown(api: TestClient, batch_id: str) -> tuple:
    batch = listed(api, batch_id)
    return batch["status"], batch["is_alive"], batch["recoverable"]


def last_heard(db_session, batch_id: str, *, minutes_ago: float) -> None:
    db_session.query(BatchJob).filter_by(batch_id=batch_id).update(
        {BatchJob.updated_at: datetime.now() - timedelta(minutes=minutes_ago)})
    db_session.commit()


def task_record(db_session, task_uuid: str) -> TranscriptionLog:
    db_session.expire_all()
    return TranscriptionLogRepository().get(db_session, task_uuid)
