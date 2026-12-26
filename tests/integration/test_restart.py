import json
import os
import socket
import sqlite3
import subprocess
import sys
import textwrap
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from websockets.sync.client import connect

import main
from app.core.config import get_settings
from app.core.task_status import TaskStatus
from app.database.models import TranscriptionLog
from app.services import audio_store
from app.tasks import transcribe_core
from tests.support.db_faults import writes_fail
from tests.support.fake_provider import FAKE_MODEL
from tests.support.synthetic_audio import synthetic_audio
from tests.support.task_api import leftovers
from tests.support.waiting import wait_until

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"


def make_forty_days_old(upload: Path) -> None:
    long_ago = time.time() - 40 * 86400
    os.utime(upload, (long_ago, long_ago))


SERVER = textwrap.dedent("""
    import sys, threading
    from unittest.mock import MagicMock
    sys.path[:0] = sys.argv[1:3]
    sys.modules.update({"torch": MagicMock(), "silero_vad": None})  # 和 tests/conftest.py 一樣不載入

    import uvicorn
    from app.provider import registry
    from app.runtime import keep_awake
    from tests.support.fake_provider import FakeProvider
    from tests.support.fake_system_power import FakeSystemPower

    power = FakeSystemPower()  # 不真的向 Windows 提出電源要求
    keep_awake.use(keep_awake.KeepAwake(power, later=power.later, every=power.every))
    fake = FakeProvider([[(0.2, 1.5, 0, "おはよう。")]])
    fake.hold = threading.Event()
    registry.register("fake", fake)

    from main import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=int(sys.argv[3]), log_level="warning"))

    def close_when_told():
        sys.stdin.read()
        server.should_exit = True  # 和收到 Ctrl+C 時一樣正常關閉

    threading.Thread(target=close_when_told, daemon=True).start()
    server.run()
""")


class Server:
    def __init__(self, process: subprocess.Popen, port: int):
        self._process = process
        self._ws = f"ws://127.0.0.1:{port}/api/v1/ws"
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1", trust_env=False)

    def healthy(self) -> bool:
        assert self._process.poll() is None, "伺服器沒有起來"
        try:
            return self.http.get("/health").status_code == 200
        except httpx.TransportError:
            return False

    def transcribe(self, name: str, content: bytes) -> None:
        filename = self.http.post("/upload", files={"file": (name, content, "audio/wav")}).json()["filename"]
        with connect(f"{self._ws}/uid-{name}") as ws:
            ws.send(json.dumps({"filename": filename, "original_filename": name, "provider": "fake",
                                "model": FAKE_MODEL, "source_lang": "ja"}))
            wait_until(lambda: name in [task["original_filename"] for task in self.tasks()])

    def tasks(self) -> list[dict]:
        return self.http.get("/history").json()["items"][::-1]

    def now(self) -> dict:
        return self.http.get("/tasks").json()

    def audio(self, task: dict) -> bytes:
        response = self.http.get(f"/transcripts/{task['task_uuid']}/audio")
        assert response.status_code == 200, response.text
        return response.content

    def kill(self) -> None:
        self._process.kill()
        self._process.wait()

    def close(self) -> None:
        self._process.stdin.close()
        assert self._process.wait(timeout=30) == 0


@contextmanager
def serve(data: Path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "APP_MODE": "standalone", "AIT_DATA_DIR": str(data)}
    env.pop("DATABASE_URL", None)
    process = subprocess.Popen([sys.executable, "-c", SERVER, str(BACKEND), str(ROOT), str(port)],
                               cwd=BACKEND, stdin=subprocess.PIPE, env=env)
    server = Server(process, port)
    try:
        wait_until(server.healthy, timeout=60)
        yield server
    finally:
        server.http.close()
        server.kill()


@pytest.mark.parametrize("stop", [Server.kill, Server.close], ids=["killed", "closed"])
def test_tasks_left_unfinished_are_interrupted_and_their_audio_can_be_played(tmp_path, stop):
    recordings = {name: synthetic_audio(length=seconds) for name, seconds in [
        ("transcribing.wav", 12), ("queued-1.wav", 13), ("queued-2.wav", 14)]}
    with serve(tmp_path) as server:
        for name, content in recordings.items():
            server.transcribe(name, content)
        wait_until(lambda: server.tasks()[0]["status"] == "PROCESSING")
        assert [(task["original_filename"], task["status"]) for task in server.tasks()] == [
            ("transcribing.wav", "PROCESSING"), ("queued-1.wav", "QUEUED"), ("queued-2.wav", "QUEUED")]
        transcribing = server.tasks()[0]["task_uuid"]
        stop(server)

    uploads = tmp_path / "temp_uploads"
    for audio in [*uploads.iterdir(), *(tmp_path / "audio_store").glob(f"{transcribing}.*")]:
        make_forty_days_old(audio)

    with serve(tmp_path) as server:
        tasks = server.tasks()
        assert [(task["original_filename"], task["status"], task["error_code"], task["error_message"])
                for task in tasks] == [
            ("transcribing.wav", "FAILED", "INTERRUPTED", "應用程式在轉錄途中關閉或重新啟動了，任務沒有做完"),
            ("queued-1.wav", "FAILED", "INTERRUPTED", "應用程式關閉時任務還在排隊，沒有開始轉錄"),
            ("queued-2.wav", "FAILED", "INTERRUPTED", "應用程式關閉時任務還在排隊，沒有開始轉錄")]
        assert all(task["completed_at"] for task in tasks)
        assert [task["original_filename"] for task in server.now()["failed"]] == list(recordings)
        assert {task["original_filename"]: server.audio(task) for task in tasks} == recordings
    assert list(uploads.iterdir()) == []


def test_a_database_from_an_older_version_keeps_working(tmp_path):
    yesterday = datetime.now() - timedelta(days=1)
    schema = (ROOT / "tests" / "fixtures" / "sqlite_schema" / "0002_v0.1.0-557d38c.sql").read_text(encoding="utf-8")
    with closing(sqlite3.connect(tmp_path / "app.db")) as db:
        db.executescript(schema)
        db.executemany(
            "INSERT INTO transcription_logs (task_uuid, request_timestamp, status, original_filename, total_tokens, "
            "is_batch) VALUES (?, ?, ?, ?, ?, 0)",
            [(uuid.uuid4().hex, f"{yesterday:%Y-%m-%d %H:%M:%S.%f}", status, name, tokens)
             for status, name, tokens in [("PROCESSING", "old-running.wav", None), ("COMPLETED", "old-done.wav", 700)]])
        db.commit()

    with serve(tmp_path) as server:
        server.transcribe("new.wav", synthetic_audio())
        wait_until(lambda: server.tasks()[-1]["status"] == "PROCESSING")
        assert {task["original_filename"]: (task["status"], task["error_code"]) for task in server.tasks()} == {
            "old-running.wav": ("FAILED", "INTERRUPTED"), "old-done.wav": ("COMPLETED", None),
            "new.wav": ("PROCESSING", None)}
        now = server.now()
        assert (now["unseen_completed"], [task["original_filename"] for task in now["failed"]]) == (
            0, ["old-running.wav"])
        [day] = server.http.get("/history/usage").json()["daily"]
        assert (day["date"], day["tokens"], day["files"]) == (yesterday.date().isoformat(), 700, 1)


@pytest.fixture
def settings(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "app_mode", "standalone")
    return settings


@pytest.fixture
def left_behind(db_session, data_dir):
    added = []

    def add(status=TaskStatus.QUEUED, **fields) -> str:
        task_uuid = uuid.uuid4()
        upload = data_dir / "temp_uploads" / f"{uuid.uuid4().hex}.wav"
        upload.write_bytes(str(task_uuid).encode())
        make_forty_days_old(upload)
        db_session.add(TranscriptionLog(**{
            "task_uuid": task_uuid, "status": status, "original_filename": "left-behind.wav", "is_batch": False,
            "file_uid": f"uid-{task_uuid}", "upload_filename": upload.name, **fields}))
        db_session.commit()
        added.append(task_uuid)
        return str(task_uuid)

    yield add
    db_session.query(TranscriptionLog).filter(TranscriptionLog.task_uuid.in_(added)).delete(synchronize_session=False)
    db_session.commit()


def start_again() -> None:
    main.end_unfinished_tasks()
    audio_store.purge_expired()
    main.purge_stale_uploads()


def ended_as(api, task_uuid: str) -> tuple:
    record = api.get(f"/api/v1/history/{task_uuid}").json()
    return record["status"], record["error_code"]


INTERRUPTED = ("FAILED", "INTERRUPTED")


def test_nothing_stays_on_the_computer_when_audio_is_not_kept(api, settings, monkeypatch, data_dir, left_behind):
    monkeypatch.setattr(settings, "retain_audio", False)
    tasks = [left_behind(TaskStatus.PROCESSING), left_behind()]

    start_again()

    assert [ended_as(api, task) for task in tasks] == [INTERRUPTED] * 2
    assert [api.get(f"/api/v1/transcripts/{task}/audio").status_code for task in tasks] == [404] * 2
    assert leftovers(data_dir) == []
    assert not (data_dir / "audio_store").exists()


def test_audio_already_moved_when_the_app_was_ended_is_found_again(api, settings, data_dir, left_behind):
    task = left_behind(TaskStatus.PROCESSING)
    [upload] = (data_dir / "temp_uploads").iterdir()
    (data_dir / "audio_store").mkdir()
    upload.rename(data_dir / "audio_store" / f"{task}.wav")

    start_again()

    assert ended_as(api, task) == INTERRUPTED
    assert api.get(f"/api/v1/transcripts/{task}/audio").content == task.encode()


def test_one_that_cannot_be_ended_does_not_stop_the_others_and_is_ended_next_time(
        api, settings, test_engine, left_behind):
    stuck, other = left_behind(), left_behind()
    with writes_fail(test_engine, "transcription_logs", "UPDATE",
                     when=f"OLD.task_uuid = '{uuid.UUID(stuck).hex}'"):
        start_again()
    assert [ended_as(api, task) for task in (stuck, other)] == [("QUEUED", None), INTERRUPTED]

    start_again()

    assert ended_as(api, stuck) == INTERRUPTED
    assert api.get(f"/api/v1/transcripts/{stuck}/audio").content == stuck.encode()


def test_audio_that_cannot_be_moved_is_kept_and_moved_next_time(api, settings, data_dir, left_behind):
    task = left_behind()
    in_the_way = data_dir / "audio_store"
    in_the_way.write_bytes(b"")
    start_again()
    assert ended_as(api, task) == ("QUEUED", None)

    in_the_way.unlink()
    start_again()

    assert ended_as(api, task) == INTERRUPTED
    assert api.get(f"/api/v1/transcripts/{task}/audio").content == task.encode()


def test_tasks_left_for_the_next_start_are_not_counted(api, settings, test_engine, data_dir, left_behind):
    transcribe_core.end_interrupted_tasks()
    left_behind()
    unwritable, _ = left_behind(upload_filename=None), left_behind(upload_filename=None)
    in_the_way = data_dir / "audio_store"
    in_the_way.write_bytes(b"")
    with writes_fail(test_engine, "transcription_logs", "UPDATE",
                     when=f"OLD.task_uuid = '{uuid.UUID(unwritable).hex}'"):
        assert transcribe_core.end_interrupted_tasks() == 1

    in_the_way.unlink()
    assert transcribe_core.end_interrupted_tasks() == 2


def test_a_record_that_cannot_be_read_does_not_stop_the_others(api, settings, test_engine, left_behind):
    unreadable, other = left_behind(), left_behind()
    with test_engine.begin() as db:
        db.execute(text("UPDATE transcription_logs SET request_timestamp = '-' WHERE task_uuid = :task"),
                   {"task": uuid.UUID(unreadable).hex})

    start_again()

    assert ended_as(api, other) == INTERRUPTED


def test_a_task_started_before_uploads_were_recorded_is_ended_too(api, settings, left_behind):
    task = left_behind(TaskStatus.PROCESSING, upload_filename=None, is_batch=None)

    start_again()

    assert ended_as(api, task) == INTERRUPTED
    assert api.get(f"/api/v1/transcripts/{task}/audio").status_code == 404


def test_files_of_a_batch_are_left_to_the_batch(api, settings, data_dir, left_behind):
    task = left_behind(TaskStatus.PROCESSING, is_batch=True)

    main.end_unfinished_tasks()

    assert ended_as(api, task) == ("PROCESSING", None)
    assert len(leftovers(data_dir)) == 1
