import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import textwrap
import threading
import uuid
from contextlib import ExitStack, closing, contextmanager, suppress
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import httpx
import pytest
from sqlalchemy import text

import main
from app.core.config import get_settings
from app.core.task_status import TaskStatus
from app.database.models import BatchJob, TranscriptionLog
from app.database.session import SessionLocal
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.services import audio_store
from app.tasks import batch_core, transcribe_core
from tests.support.db_faults import assert_logged_without, reads_fail, rejected_row, writes_fail
from tests.support.fake_provider import FAKE_MODEL, Restart
from tests.support.meeting_api import add_meeting, extraction, organized, transcribe
from tests.support.open_files import open_elsewhere
from tests.support.synthetic_audio import synthetic_audio
from tests.support.synthetic_video import synthetic_video
from tests.support.task_api import (
    batch_request, current_tasks, leftovers, listed, send_task, task_record, until_ended, upload)
from tests.support.waiting import TIMEOUT, wait_until

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
V0_1_0_SCHEMA = ROOT / "tests" / "fixtures" / "sqlite_schema" / "0002_v0.1.0-557d38c.sql"


SERVER = textwrap.dedent("""
    import pathlib, subprocess, sys, threading, time, uuid
    from dataclasses import replace
    from unittest.mock import MagicMock
    sys.path[:0] = sys.argv[1:3]
    sys.modules.update({"torch": MagicMock(), "silero_vad": None})  # 和 tests/conftest.py 一樣不載入

    import uvicorn
    from app import language_model
    from app.provider import registry
    from app.provider.base import BatchStatus
    from app.runtime import keep_awake
    from app.transcription.local import asr, device_menu
    from app.transcription.local.device import gpu
    from tests.support.fake_language_model import FakeLanguageModel
    from tests.support.fake_provider import Fail, FakeProvider
    from tests.support.fake_system_power import FakeSystemPower
    from tests.support.meeting_api import extraction, item, summary

    power = FakeSystemPower()  # 不真的向 Windows 提出電源要求
    keep_awake.use(keep_awake.KeepAwake(power, later=power.later, every=power.every))
    signals = pathlib.Path(sys.argv[4])

    def halfway():
        (signals / f"halfway-{uuid.uuid4()}").touch()

    def register(name, **capabilities):
        fake = FakeProvider()
        fake.model_capabilities = replace(fake.model_capabilities, **capabilities)
        fake.examine = lambda audio: halfway()
        fake.hold = threading.Event()
        registry.register(name, fake)

    register("fake")
    register("cloud", queue="celery", supports_batch=True)
    register("in-parts", queue="celery", single_pass_seconds=4)
    registry.register("quick", FakeProvider([[(0.2, 1.5, 0, "おはよう。")]]))

    waiting = FakeProvider()
    waiting.model_capabilities = replace(waiting.model_capabilities, queue="celery", supports_batch=True)
    finished, released = signals.parent / "batch-finished", signals.parent / "uploads-released"
    waiting.release = released.touch
    if finished.exists():  # 和 Gemini 一樣，輪到時才讀傳上去的檔案
        heard = Fail() if released.exists() else [(0.2, 1.5, 0, "おはよう。")]
        waiting.submitted["fake-batches/1"] = (waiting._result(heard, "batch"),) * 2
    else:
        waiting.poll_batch = lambda name: halfway() or BatchStatus(state="JOB_STATE_RUNNING", done=False)
    registry.register("waiting", waiting)

    registry.register("quick", FakeProvider([[(0.2, 1.5, 0, "予算は八十万で。")]]))

    minutes = FakeLanguageModel([extraction(decisions=[item("予算は八十万。", 1)]), summary()])
    answer = minutes.ask

    def ask(*question, **how):
        if minutes.asked and not (signals.parent / "language-model-answers").exists():
            minutes.hang()
            halfway()
        return answer(*question, **how)

    minutes.ask = ask
    language_model.use(minutes)

    def moss(wav, progress, device):
        halfway()
        while True:
            progress.raise_if_cancelled()
            time.sleep(0.05)

    asr._run_moss = moss
    device_menu.ensure_local_ready = lambda model, device=None: device_menu.DeviceOption("GPU-fake", "假的顯卡", gpu(0))

    real_run = subprocess.run

    def run(command, **options):
        if "flac" not in command:
            return real_run(command, **options)
        pathlib.Path(command[-1]).write_bytes(b"half")  # 從影片抽聲音，只寫了一半
        halfway()
        threading.Event().wait()

    subprocess.run = run

    from main import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=int(sys.argv[3]), log_level="warning"))

    def close_when_told():
        while not (signals / "close").exists():
            time.sleep(0.05)
        server.should_exit = True  # 和收到 Ctrl+C 時一樣正常關閉

    threading.Thread(target=close_when_told, daemon=True).start()
    server.run()
""")


class Server:
    def __init__(self, process: subprocess.Popen, port: int, signals: Path):
        self._process = process
        self._signals = signals
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{port}/api/v1", trust_env=False)

    def healthy(self) -> bool:
        assert self._process.poll() is None, "伺服器沒有起來"
        try:
            return self.http.get("/health").status_code == 200
        except httpx.TransportError:
            return False

    def upload(self, name: str, content: bytes) -> str:
        return self.http.post("/upload", files={"file": (name, content, "application/octet-stream")}).json()["filename"]

    def transcribe(self, name: str, content: bytes, provider: str = "fake", model: str = FAKE_MODEL) -> None:
        response = self.http.post("/tasks", json={
            "file_uid": f"uid-{name}", "filename": self.upload(name, content), "original_filename": name,
            "provider": provider, "model": model, "source_lang": "ja"})
        assert response.status_code == 200, response.text

    def submit_batch(self, recordings: dict[str, bytes], provider: str = "cloud") -> None:
        response = self.http.post("/tasks/batches", json={
            "batch_id": "batch", "provider": provider, "model": FAKE_MODEL, "source_lang": "ja",
            "files": [{"filename": self.upload(name, content), "original_filename": name, "file_uid": f"uid-{name}"}
                      for name, content in recordings.items()]})
        assert response.status_code == 200, response.text

    def start_extracting(self, video: bytes) -> None:
        def send() -> None:
            with suppress(httpx.TransportError):  # 伺服器被結束時，網頁還在等這個請求
                self.upload("clip.mp4", video)

        threading.Thread(target=send, daemon=True).start()

    def wait_until_halfway(self, count: int) -> None:
        wait_until(lambda: len(list(self._signals.glob("halfway-*"))) == count)

    def tasks(self) -> list[dict]:
        return self.http.get("/history").json()["items"][::-1]

    def now(self) -> dict:
        return self.http.get("/tasks").json()

    def audio(self) -> dict[str, Optional[bytes]]:
        found = {task["original_filename"]: self.http.get(f"/transcripts/{task['task_uuid']}/audio")
                 for task in self.tasks()}
        return {name: response.content if response.status_code == 200 else None for name, response in found.items()}

    def kill(self) -> None:
        self._process.kill()
        self._process.wait()

    def close(self) -> None:
        (self._signals / "close").touch()
        assert self._process.wait(timeout=30) == 0


@contextmanager
def serve(data: Path, **settings: str):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    signals = data / f"signals-{uuid.uuid4()}"
    signals.mkdir()
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "APP_MODE": "standalone", "AIT_DATA_DIR": str(data), **settings}
    env.pop("DATABASE_URL", None)
    # 標準輸入不能是有人在讀的管線：ffmpeg 繼承它就會卡住
    process = subprocess.Popen([sys.executable, "-c", SERVER, str(BACKEND), str(ROOT), str(port), str(signals)],
                               cwd=BACKEND, stdin=subprocess.DEVNULL, env=env)
    server = Server(process, port, signals)
    try:
        wait_until(server.healthy, timeout=60)
        yield server
    finally:
        server.http.close()
        server.kill()


HALFWAY = {"local.flac": ("local", "moss-align"), "cloud.flac": ("cloud", FAKE_MODEL),
           "in-parts.flac": ("in-parts", FAKE_MODEL)}
QUEUED_BEHIND_LOCAL = {"queued-1.flac": ("fake", FAKE_MODEL), "queued-2.flac": ("fake", FAKE_MODEL)}
SINGLE_TASKS = {**HALFWAY, **QUEUED_BEHIND_LOCAL}

INTERRUPTED_TASKS = {
    **dict.fromkeys(HALFWAY, ("FAILED", "INTERRUPTED", "應用程式在轉錄途中關閉或重新啟動了，任務沒有做完")),
    **dict.fromkeys(QUEUED_BEHIND_LOCAL, ("FAILED", "INTERRUPTED", "應用程式關閉時任務還在排隊，沒有開始轉錄"))}


def endings(server: Server) -> dict[str, tuple]:
    return {task["original_filename"]: (task["status"], task["error_code"], task["error_message"])
            for task in server.tasks()}


def recordings_for(names) -> dict[str, bytes]:
    return {name: synthetic_audio("FLAC", length=seconds) for seconds, name in enumerate(names, start=12)}


def transcribe_halfway(server: Server, recordings: dict[str, bytes]) -> None:
    for name, (provider, model) in SINGLE_TASKS.items():
        server.transcribe(name, recordings[name], provider, model)
    server.wait_until_halfway(len(HALFWAY))
    assert {task["original_filename"]: task["status"] for task in server.tasks()} == {
        **dict.fromkeys(HALFWAY, "PROCESSING"), **dict.fromkeys(QUEUED_BEHIND_LOCAL, "QUEUED")}


def contents(folder: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def make_old(path: Path) -> None:
    long_ago = (datetime.now() - timedelta(days=40)).timestamp()
    os.utime(path, (long_ago, long_ago))


def audio_files(data: Path) -> set[str]:
    return {path.name for path in data.rglob("*") if path.suffix in {".flac", ".wav", ".mp4"}}


def test_tasks_left_unfinished_when_the_app_closes_are_interrupted_and_their_audio_can_be_played(tmp_path):
    recordings = recordings_for(SINGLE_TASKS)
    with serve(tmp_path) as server:
        transcribe_halfway(server, recordings)
        server.close()

    with serve(tmp_path) as server:
        assert endings(server) == INTERRUPTED_TASKS
        assert all(task["completed_at"] for task in server.tasks())
        assert [task["original_filename"] for task in server.now()["failed"]] == list(SINGLE_TASKS)
        assert server.audio() == recordings
        assert audio_files(tmp_path) == {f"{task['task_uuid']}.flac" for task in server.tasks()}


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "not-kept"])
def test_only_the_retained_audio_is_left_after_the_app_is_killed_until_it_is_deleted(tmp_path, kept):
    recordings = recordings_for([*SINGLE_TASKS, "batch.flac"])
    video = synthetic_video(tmp_path / "clip.mp4")
    settings = {"RETAIN_AUDIO": str(kept), "TEMP_UPLOADS_MAX_AGE_HOURS": "0"}
    with serve(tmp_path, **settings) as server:
        transcribe_halfway(server, recordings)
        server.submit_batch({"batch.flac": recordings["batch.flac"]})
        server.start_extracting(video.read_bytes())
        server.wait_until_halfway(len(HALFWAY) + 2)
        video.unlink()
        server.kill()
    assert len(audio_files(tmp_path)) > len(recordings) + 2

    with serve(tmp_path, **settings) as server:
        assert endings(server) == {
            **INTERRUPTED_TASKS, "batch.flac": ("FAILED", "INTERRUPTED", "上傳時服務停止了，批次沒有送出")}
        assert server.audio() == (recordings if kept else dict.fromkeys(recordings))
        retained = {f"{task['task_uuid']}.flac" for task in server.tasks()} if kept else set()
        assert audio_files(tmp_path) == retained

        deleted = server.tasks()[0]["task_uuid"]
        assert server.http.delete(f"/history/{deleted}").status_code == 200
        assert audio_files(tmp_path) == retained - {f"{deleted}.flac"}

        assert server.http.delete("/local-data/retained-audio").status_code == 200
        assert audio_files(tmp_path) == set()


def test_a_meeting_cut_off_when_the_app_is_killed_is_organized_from_the_start_after_opening_it_again(tmp_path):
    settings = {"LANGUAGE_MODEL_URL": "http://127.0.0.1:9"}

    def meeting(server: Server, meeting_id: str) -> dict:
        return server.http.get(f"/meetings/{meeting_id}").json()

    with serve(tmp_path, **settings) as server:
        server.transcribe("weekly.wav", synthetic_audio(), provider="quick")
        [task] = server.tasks()
        meeting_id = server.http.post("/meetings", json={"task_uuid": task["task_uuid"]}).json()["id"]
        server.wait_until_halfway(1)
        assert meeting(server, meeting_id)["status"] == "organizing"
        server.kill()
    (tmp_path / "language-model-answers").touch()

    with serve(tmp_path, **settings) as server:
        wait_until(lambda: meeting(server, meeting_id)["status"] == "completed")
        assert [entry["text"] for entry in meeting(server, meeting_id)["minutes"]["decisions"]] == ["予算は八十万。"]


def test_a_recording_playing_while_its_record_is_deleted_is_gone_once_the_app_is_opened_again(tmp_path):
    # 短的錄音一次就送完，伺服器馬上關掉檔案，就不算正在播放
    recordings = {"played.wav": synthetic_audio(length=600), "other.wav": synthetic_audio()}
    with serve(tmp_path) as server:
        for name, content in recordings.items():
            server.transcribe(name, content)
        tasks = {task["original_filename"]: task["task_uuid"] for task in server.tasks()}
        for task in tasks.values():
            assert server.http.post(f"/tasks/{task}/cancel").status_code == 200
        wait_until(lambda: server.audio() == recordings)
        with server.http.stream("GET", f"/transcripts/{tasks['played.wav']}/audio"):
            assert server.http.delete(f"/history/{tasks['played.wav']}").status_code == 200
        server.close()

    with serve(tmp_path) as server:
        assert server.audio() == {"other.wav": recordings["other.wav"]}
        assert audio_files(tmp_path) == {f"{tasks['other.wav']}.wav"}


def test_the_old_recording_of_a_meeting_is_still_there_after_the_language_model_is_removed_from_the_settings(tmp_path):
    with serve(tmp_path, LANGUAGE_MODEL_URL="http://127.0.0.1:9") as server:
        for name in ("weekly.wav", "other.wav"):
            server.transcribe(name, synthetic_audio(), provider="quick")
        wait_until(lambda: None not in server.audio().values())
        weekly, _other = server.tasks()
        assert server.http.post("/meetings", json={"task_uuid": weekly["task_uuid"]}).status_code == 200
        server.close()
    for recording in (tmp_path / "audio_store").iterdir():
        make_old(recording)

    with serve(tmp_path) as server:
        assert server.http.get("/meetings/enabled").json() == {"enabled": False}
        assert audio_files(tmp_path) == {f"{weekly['task_uuid']}.wav"}


def test_opening_the_app_with_an_empty_database_deletes_no_retained_audio(tmp_path):
    retained = {f"{uuid.uuid4()}.wav" for _ in range(3)}
    (tmp_path / "audio_store").mkdir()
    for name in retained:
        (tmp_path / "audio_store" / name).write_bytes(synthetic_audio())

    with serve(tmp_path) as server:
        assert server.tasks() == []
        assert audio_files(tmp_path) == retained


def test_a_recording_that_cannot_be_moved_is_not_deleted_when_its_stopped_batch_is_ended(tmp_path):
    recordings = recordings_for(["batch.flac"])
    with serve(tmp_path) as server:
        server.submit_batch(recordings)
        server.wait_until_halfway(1)
        server.kill()
    (tmp_path / "audio_store").touch()

    with serve(tmp_path) as server:
        assert endings(server) == {"batch.flac": ("FAILED", "INTERRUPTED", "上傳時服務停止了，批次沒有送出")}
        left = (tmp_path / "temp_uploads").iterdir()
        assert [path.read_bytes() for path in left] == list(recordings.values())


@pytest.mark.parametrize("stop, copied", [(Server.kill, False), (Server.close, False), (Server.close, True)],
                         ids=["killed", "closed", "data-copied-to-another-folder"])
def test_a_batch_gets_every_result_and_recording_after_the_app_was_stopped_while_waiting(tmp_path, stop, copied):
    recordings = recordings_for(["first.flac", "second.flac"])
    old = data = tmp_path / "data"
    data.mkdir()
    with serve(data) as server:
        server.http.post("/setting/models", json={"provider": "Google", "apiKeys": ["test-key"], "model": FAKE_MODEL})
        server.submit_batch(recordings, provider="waiting")
        server.wait_until_halfway(1)
        stop(server)
    if copied:
        data = Path(shutil.copytree(old, tmp_path / "copy"))
        before = contents(old)
    (data / "batch-finished").touch()

    with serve(data) as server:
        [batch] = server.now()["batches"]
        assert batch["recoverable"]
        assert server.http.post("/batch/batch/recover", json={}).status_code == 200
        wait_until(lambda: not server.now()["batches"])
        assert endings(server) == dict.fromkeys(recordings, ("COMPLETED", None, None))
        assert server.audio() == recordings
        assert audio_files(data) == {f"{task['task_uuid']}.flac" for task in server.tasks()}
    if copied:
        assert contents(old) == before


def test_a_database_from_an_older_version_keeps_working(tmp_path):
    yesterday = datetime.now() - timedelta(days=1)
    uploads = tmp_path / "temp_uploads"
    uploads.mkdir()
    waiting = uploads / f"{uuid.uuid4().hex}.wav"
    waiting.touch()
    (uploads / f"{uuid.uuid4().hex}_converted.wav").touch()
    in_batch = uuid.uuid4().hex
    with closing(sqlite3.connect(tmp_path / "app.db")) as db:
        db.executescript(V0_1_0_SCHEMA.read_text(encoding="utf-8"))
        db.execute("INSERT INTO batch_jobs (batch_id, status, gemini_job_name) VALUES ('old', 'POLLING', 'batches/old')")
        db.execute("INSERT INTO batch_files (task_uuid, batch_id, seq, file_uid, original_filename, file_path, status) "
                   "VALUES (?, 'old', 0, 'old', 'old-waiting.wav', ?, 'PROCESSING')", (in_batch, str(waiting)))
        db.executemany(
            "INSERT INTO transcription_logs (task_uuid, request_timestamp, status, original_filename, total_tokens, "
            "is_batch, batch_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(task_uuid, f"{yesterday:%Y-%m-%d %H:%M:%S.%f}", status, name, tokens, batch_id is not None, batch_id)
             for task_uuid, status, name, tokens, batch_id in [
                 (uuid.uuid4().hex, "PROCESSING", "old-running.wav", None, None),
                 (uuid.uuid4().hex, "COMPLETED", "old-done.wav", 700, None),
                 (in_batch, "PROCESSING", "old-waiting.wav", None, "old")]])
        db.commit()

    with serve(tmp_path) as server:
        assert audio_files(tmp_path) == {waiting.name}
        server.transcribe("new.wav", synthetic_audio())
        wait_until(lambda: server.tasks()[-1]["status"] == "PROCESSING")
        assert {task["original_filename"]: (task["status"], task["error_code"]) for task in server.tasks()} == {
            "old-running.wav": ("FAILED", "INTERRUPTED"), "old-done.wav": ("COMPLETED", None),
            "old-waiting.wav": ("PROCESSING", None), "new.wav": ("PROCESSING", None)}
        now = server.now()
        assert (now["unseen_completed"], [task["original_filename"] for task in now["failed"]]) == (
            0, ["old-running.wav"])
        [day] = server.http.get("/history/usage").json()["daily"]
        assert (day["date"], day["tokens"], day["files"]) == (yesterday.date().isoformat(), 700, 1)


def test_tasks_recorded_as_unseen_before_the_numbers_were_shown_count_as_seen(tmp_path):
    with closing(sqlite3.connect(tmp_path / "app.db")) as db:
        db.executescript(V0_1_0_SCHEMA.read_text(encoding="utf-8"))
        db.execute("ALTER TABLE transcription_logs ADD COLUMN unseen BOOLEAN")
        db.executemany(
            "INSERT INTO transcription_logs (task_uuid, request_timestamp, status, original_filename, unseen) "
            "VALUES (?, '2026-12-26 10:00:00.000000', ?, ?, 1)",
            [(uuid.uuid4().hex, "COMPLETED", "old-done.wav"), (uuid.uuid4().hex, "FAILED", "old-failed.wav")])
        db.commit()

    with serve(tmp_path) as server:
        now = server.now()
        assert (now["failed"], now["unseen_completed"]) == ([], 0)

        server.transcribe("new.wav", synthetic_audio(), "quick")
        wait_until(lambda: server.now()["unseen_completed"] == 1)
        assert {task["original_filename"]: task["status"] for task in server.tasks()} == {
            "old-done.wav": "COMPLETED", "old-failed.wav": "FAILED", "new.wav": "COMPLETED"}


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
        make_old(upload)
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
    main.clean_up_audio()
    batch_core.end_stopped_uploads()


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


def test_a_recording_open_in_another_program_is_retained_and_gone_once_its_record_is_deleted(
        api, settings, fake, data_dir):
    fake.script = [[(0.2, 1.5, 0, "おはよう。")]]
    filename = upload(api)
    with open_elsewhere(data_dir / "temp_uploads" / filename):
        task = send_task(api, "uid-open-elsewhere", filename=filename)
        wait_until(lambda: api.get(f"/api/v1/transcripts/{task}/audio").status_code == 200)
        assert ended_as(api, task) == ("COMPLETED", None)
        assert api.get(f"/api/v1/transcripts/{task}/audio").content == synthetic_audio()
        assert api.delete(f"/api/v1/history/{task}").status_code == 200

    start_again()

    assert audio_files(data_dir) == set()


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "not-kept"])
def test_a_task_is_ended_although_its_recording_is_open_in_another_program(
        api, settings, monkeypatch, data_dir, left_behind, kept):
    monkeypatch.setattr(settings, "retain_audio", kept)
    task = left_behind(TaskStatus.PROCESSING)
    [upload] = (data_dir / "temp_uploads").iterdir()
    with open_elsewhere(upload):
        start_again()
        assert ended_as(api, task) == INTERRUPTED
        audio = api.get(f"/api/v1/transcripts/{task}/audio")
        assert (audio.content == task.encode()) if kept else (audio.status_code == 404)
        assert api.delete(f"/api/v1/history/{task}").status_code == 200

    start_again()

    assert audio_files(data_dir) == set()


def delete_while_playing(api, data_dir, task: str) -> None:
    with open_elsewhere(data_dir / "audio_store" / f"{task}.wav"):
        assert api.delete(f"/api/v1/history/{task}").status_code == 200


def test_a_recording_playing_when_its_record_is_deleted_is_gone_after_the_next_start_and_the_others_stay(
        api, settings, data_dir, left_behind):
    deleted, other, _without_audio = left_behind(), left_behind(), left_behind(TaskStatus.COMPLETED)
    start_again()
    delete_while_playing(api, data_dir, deleted)

    start_again()

    assert audio_files(data_dir) == {f"{other}.wav"}
    assert api.get(f"/api/v1/transcripts/{other}/audio").content == other.encode()


def test_a_recording_that_was_playing_is_gone_once_another_record_is_deleted(api, settings, data_dir, left_behind):
    played, another = left_behind(), left_behind()
    start_again()
    delete_while_playing(api, data_dir, played)
    assert audio_files(data_dir) == {f"{played}.wav", f"{another}.wav"}

    assert api.delete(f"/api/v1/history/{another}").status_code == 200

    assert audio_files(data_dir) == set()


class Clock:
    now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_recordings_playing_in_several_tabs_are_waited_for_once_not_one_after_another(
        api, settings, data_dir, left_behind, monkeypatch):
    playing = [left_behind(), left_behind()]
    another = left_behind()
    start_again()
    clock = Clock()
    monkeypatch.setattr(audio_store, "time", clock)
    waited = []
    with ExitStack() as tabs:
        for task in playing:
            tabs.enter_context(open_elsewhere(data_dir / "audio_store" / f"{task}.wav", given_up_after=2))
        for task in (*playing, another):
            before = clock.now
            assert api.delete(f"/api/v1/history/{task}").status_code == 200
            waited.append(round(clock.now - before, 1))

    assert waited == [2, 2, 2]
    assert audio_files(data_dir) == {f"{task}.wav" for task in playing}


def test_a_recording_retained_just_as_its_record_is_deleted_is_gone_too(
        api, settings, fake, data_dir, monkeypatch):
    fake.script = [[(0.2, 1.5, 0, "おはよう。")]]
    being_deleted = threading.Event()
    retain, lock = audio_store.retain, TranscriptionLogRepository.lock

    def retained_once_it_is_being_deleted(source, task_uuid):
        assert being_deleted.wait(TIMEOUT)
        return retain(source, task_uuid)

    def retained_then_locked(*args, **kwargs):
        being_deleted.set()
        until_ended(task)
        return lock(*args, **kwargs)

    monkeypatch.setattr(audio_store, "retain", retained_once_it_is_being_deleted)
    monkeypatch.setattr(TranscriptionLogRepository, "lock", retained_then_locked)
    task = send_task(api, "uid-retained-late")
    wait_until(lambda: ended_as(api, task) == ("COMPLETED", None))

    assert api.delete(f"/api/v1/history/{task}").status_code == 200

    assert audio_files(data_dir) == set()


def test_a_recording_a_record_points_at_again_stays_until_that_record_is_deleted_too(
        api, settings, data_dir, left_behind):
    deleted = left_behind()
    start_again()
    delete_while_playing(api, data_dir, deleted)
    again = left_behind(TaskStatus.COMPLETED, audio_filename=f"{deleted}.wav")

    start_again()
    assert api.get(f"/api/v1/transcripts/{again}/audio").content == deleted.encode()

    assert api.delete(f"/api/v1/history/{again}").status_code == 200
    assert audio_files(data_dir) == set()


@pytest.mark.parametrize("unreadable", ["transcription_logs", "audio_marked_for_deletion"])
def test_a_start_that_cannot_read_the_records_or_the_list_deletes_no_retained_audio(
        api, settings, test_engine, data_dir, left_behind, unreadable):
    deleted, other = left_behind(), left_behind()
    start_again()
    delete_while_playing(api, data_dir, deleted)
    with reads_fail(test_engine, unreadable):
        start_again()
    assert audio_files(data_dir) == {f"{deleted}.wav", f"{other}.wav"}

    start_again()

    assert audio_files(data_dir) == {f"{other}.wav"}


@pytest.mark.parametrize("table, statement", [
    ("transcription_logs", "DELETE"), ("audio_marked_for_deletion", "INSERT")], ids=["record", "list"])
def test_a_record_and_its_recording_both_stay_when_the_deletion_cannot_be_written(
        api, settings, test_engine, left_behind, table, statement):
    task = left_behind()
    start_again()
    with writes_fail(test_engine, table, statement):
        assert api.delete(f"/api/v1/history/{task}").status_code == 500

    start_again()

    assert ended_as(api, task) == INTERRUPTED
    assert api.get(f"/api/v1/transcripts/{task}/audio").content == task.encode()


def test_a_record_is_deleted_with_its_recording_although_the_list_cannot_be_updated_afterwards(
        api, settings, test_engine, data_dir, left_behind, app_log):
    task = left_behind()
    start_again()
    with writes_fail(test_engine, "audio_marked_for_deletion", "DELETE",
                     rejected_row("audio_marked_for_deletion", f"{task}.wav")):
        assert api.delete(f"/api/v1/history/{task}").status_code == 200

    assert api.get(f"/api/v1/history/{task}").status_code == 404
    assert audio_files(data_dir) == set()
    assert_logged_without(app_log)


def old_recording(api, fake, data_dir, uid: str) -> str:
    task = transcribe(api, fake, [(0.5, 2.0, 0, "那预算就八十万。")], uid)
    make_old(data_dir / "audio_store" / f"{task}.wav")
    return task


def test_the_recording_of_a_meeting_stays_however_old_it_is_while_the_others_expire(
        api, fake, fake_language_model, data_dir):
    in_a_meeting, _other = (old_recording(api, fake, data_dir, uid) for uid in ("uid-in-a-meeting", "uid-other"))
    fake_language_model.script = [extraction()]
    organized(api, add_meeting(api, in_a_meeting))

    start_again()

    assert audio_files(data_dir) == {f"{in_a_meeting}.wav"}


def test_the_old_recording_of_a_meeting_is_still_there_when_the_database_is_empty_at_the_next_start(
        api, fake, fake_language_model, data_dir, own_database):
    task = old_recording(api, fake, data_dir, "uid-database-lost")
    fake_language_model.script = [extraction()]
    organized(api, add_meeting(api, task))
    start_again()

    SessionLocal.configure(bind=own_database)
    start_again()

    assert audio_files(data_dir) == {f"{task}.wav"}


@pytest.mark.parametrize("what", ["", "/audio"], ids=["the-meeting", "only-the-recording"])
def test_the_recording_of_a_meeting_deleted_while_it_plays_is_gone_after_the_next_start(
        api, fake, fake_language_model, data_dir, what):
    fake_language_model.opened = False
    task = transcribe(api, fake, [(0.5, 2.0, 0, "那预算就八十万。")])
    meeting_id = add_meeting(api, task)
    with open_elsewhere(data_dir / "audio_store" / f"{task}.wav"):
        assert api.delete(f"/api/v1/meetings/{meeting_id}{what}").status_code == 200
        assert api.get(f"/api/v1/transcripts/{task}/audio").status_code == 404
    assert audio_files(data_dir) == {f"{task}.wav"}

    start_again()

    assert audio_files(data_dir) == set()


def test_a_recording_the_page_lets_go_of_a_moment_later_is_deleted_at_once(
        api, fake, fake_language_model, data_dir):
    fake_language_model.opened = False
    task = transcribe(api, fake, [(0.5, 2.0, 0, "那预算就八十万。")])
    meeting_id = add_meeting(api, task)
    with ExitStack() as playing:
        playing.enter_context(open_elsewhere(data_dir / "audio_store" / f"{task}.wav", given_up_after=TIMEOUT))
        threading.Timer(0.2, playing.close).start()
        assert api.delete(f"/api/v1/meetings/{meeting_id}/audio").status_code == 200

    assert audio_files(data_dir) == set()


def test_a_recording_deleted_while_it_plays_is_not_kept_for_its_meeting_any_more(
        api, fake, fake_language_model, data_dir):
    fake_language_model.opened = False
    task = transcribe(api, fake, [(0.5, 2.0, 0, "那预算就八十万。")])
    meeting_id = add_meeting(api, task)
    with open_elsewhere(data_dir / "audio_store" / f"{task}.wav"):
        assert api.delete(f"/api/v1/meetings/{meeting_id}/audio").status_code == 200

    stored = api.get("/api/v1/local-data").json()
    assert (stored["retained_audio"]["file_count"], stored["meeting_audio"]["file_count"]) == (1, 0)
    assert api.delete("/api/v1/local-data/retained-audio").json() == {"deleted": 1, "failed": 0}
    assert audio_files(data_dir) == set()


def test_the_recording_of_a_meeting_unmarked_later_is_kept_for_thirty_days_from_then(
        api, fake, fake_language_model, data_dir):
    task = old_recording(api, fake, data_dir, "uid-unmarked")
    fake_language_model.script = [extraction()]
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)

    assert api.post(f"/api/v1/meetings/{meeting_id}/unmark").status_code == 200

    start_again()
    assert audio_files(data_dir) == {f"{task}.wav"}
    make_old(data_dir / "audio_store" / f"{task}.wav")
    start_again()
    assert audio_files(data_dir) == set()


def test_the_recording_stays_when_the_app_is_ended_halfway_through_unmarking(
        api, fake, fake_language_model, data_dir, monkeypatch):
    task = old_recording(api, fake, data_dir, "uid-halfway")
    fake_language_model.script = [extraction()]
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)

    def ended(_filename):
        raise RuntimeError("app 在這裡被結束")

    with monkeypatch.context() as first_run, pytest.raises(RuntimeError):
        first_run.setattr(audio_store, "restart_retention", ended)
        api.post(f"/api/v1/meetings/{meeting_id}/unmark")

    start_again()

    assert audio_files(data_dir) == {f"{task}.wav"}


def test_a_start_that_cannot_read_which_recordings_belong_to_meetings_deletes_none(
        api, fake, fake_language_model, data_dir, test_engine, app_log):
    tasks = [old_recording(api, fake, data_dir, uid) for uid in ("uid-unreadable", "uid-unreadable-too")]
    with reads_fail(test_engine, "meeting_files"):
        start_again()

    assert audio_files(data_dir) == {f"{task}.wav" for task in tasks}
    assert any("清理過期音檔失敗" in line and "no such table" in line for line in app_log)
    assert not any("[SQL:" in line for line in app_log)


def test_a_recording_that_cannot_be_deleted_is_logged_once(api, settings, data_dir, left_behind, app_log):
    left_behind(TaskStatus.PROCESSING)
    [upload] = (data_dir / "temp_uploads").iterdir()
    with open_elsewhere(upload):
        main.end_unfinished_tasks()

    assert len([entry for entry in app_log if "刪不掉" in entry and upload.name in entry]) == 1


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


def test_a_start_that_cannot_read_the_tasks_deletes_no_recording(api, settings, test_engine, left_behind):
    task = left_behind()
    with reads_fail(test_engine, "transcription_logs"):
        start_again()

    start_again()

    assert ended_as(api, task) == INTERRUPTED
    assert api.get(f"/api/v1/transcripts/{task}/audio").content == task.encode()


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


def send_fake_batch(api, fake, batch_id: str) -> None:
    fake.model_capabilities = replace(fake.model_capabilities, supports_batch=True)
    fake.script = [[(0.2, 1.5, 0, "おはよう。")]]
    response = api.post("/api/v1/tasks/batches", json={"batch_id": batch_id, **batch_request(api, ["batch.flac"])})
    assert response.status_code == 200, response.text


def file_in(api, batch_id: str) -> str:
    [batch] = [batch for batch in current_tasks(api)["batches"] if batch["batch_id"] == batch_id]
    return batch["files"][0]["task_uuid"]


def batch_waiting_for_results(api, fake, batch_id: str) -> str:
    fake.batch_polls = [Restart()]
    send_fake_batch(api, fake, batch_id)
    wait_until(lambda: listed(api, batch_id)["is_alive"] is False)
    return file_in(api, batch_id)


@pytest.mark.usefixtures("google_key")
def test_a_batch_still_waiting_for_its_results_gets_them_and_keeps_its_recording(api, settings, fake, data_dir):
    task = batch_waiting_for_results(api, fake, "batch-waiting-for-results")
    [recording] = [(data_dir / "temp_uploads" / name).read_bytes() for name in leftovers(data_dir)]

    start_again()
    assert api.post("/api/v1/batch/batch-waiting-for-results/recover", json={}).status_code == 200
    wait_until(lambda: listed(api, "batch-waiting-for-results")["status"] == "COMPLETED")

    assert ended_as(api, task) == ("COMPLETED", None)
    assert api.get(f"/api/v1/transcripts/{task}/audio").content == recording
    assert leftovers(data_dir) == []


@pytest.mark.usefixtures("google_key")
def test_a_recording_retained_by_a_recovery_that_stored_nothing_is_found_before_the_one_in_the_old_folder(
        api, settings, fake, data_dir, test_engine, tmp_path):
    task = batch_waiting_for_results(api, fake, "batch-copied")
    [recording] = (data_dir / "temp_uploads").iterdir()
    in_old_folder = Path(shutil.copy(recording, tmp_path))
    with test_engine.begin() as db:
        db.execute(text("UPDATE batch_files SET file_path = :path WHERE batch_id = 'batch-copied'"),
                   {"path": str(in_old_folder)})
    with writes_fail(test_engine, "transcription_logs", "UPDATE"):
        assert api.post("/api/v1/batch/batch-copied/recover", json={}).status_code == 200
        wait_until(lambda: listed(api, "batch-copied")["is_alive"] is False)

    assert api.post("/api/v1/batch/batch-copied/recover", json={}).status_code == 200
    wait_until(lambda: listed(api, "batch-copied")["status"] == "COMPLETED")

    assert api.get(f"/api/v1/transcripts/{task}/audio").content == in_old_folder.read_bytes()


@pytest.mark.usefixtures("google_key")
@pytest.mark.parametrize("sent_by", ["this-version", "v0.1.0"])
def test_deleting_the_record_of_a_file_waiting_for_its_result_deletes_its_recording(
        api, settings, fake, data_dir, db_session, sent_by):
    task = batch_waiting_for_results(api, fake, f"batch-deleted-{sent_by}")
    [recording] = (data_dir / "temp_uploads").iterdir()
    recording.with_name(f"{recording.stem}_converted.wav").touch()
    if sent_by == "v0.1.0":
        task_record(db_session, task).upload_filename = None
        db_session.commit()

    assert api.delete(f"/api/v1/history/{task}").status_code == 200

    assert audio_files(data_dir) == set()


@pytest.mark.usefixtures("google_key")
def test_a_recording_that_could_not_be_deleted_with_its_record_is_not_retained_when_the_batch_ends(
        api, settings, fake, data_dir):
    results_are_ready = threading.Event()
    fake.poll_holds = [results_are_ready]
    send_fake_batch(api, fake, "batch-deleted-meanwhile")
    assert fake.polling.wait(TIMEOUT)
    [recording] = (data_dir / "temp_uploads").iterdir()
    with open_elsewhere(recording):
        assert api.delete(f"/api/v1/history/{file_in(api, 'batch-deleted-meanwhile')}").status_code == 200
        results_are_ready.set()
        wait_until(lambda: listed(api, "batch-deleted-meanwhile")["status"] == "COMPLETED")

    assert audio_files(data_dir) == {recording.name}
    start_again()
    assert audio_files(data_dir) == set()


@pytest.mark.usefixtures("google_key")
def test_only_the_recordings_a_batch_can_still_get_results_for_are_kept(api, settings, fake, data_dir, db_session):
    tasks = {name: batch_waiting_for_results(api, fake, f"batch-{name}")
             for name in ("polling", "failed", "sent-by-v0.1.0", "removed", "record-deleted")}
    uploads = {name: task_record(db_session, task).upload_filename for name, task in tasks.items()}
    db_session.query(BatchJob).filter_by(batch_id="batch-failed").update({"status": "FAILED"})
    task_record(db_session, tasks["sent-by-v0.1.0"]).upload_filename = None
    db_session.commit()
    assert api.post("/api/v1/batch/batch-removed/dismiss").status_code == 200
    with open_elsewhere(data_dir / "temp_uploads" / uploads["record-deleted"]):
        assert api.delete(f"/api/v1/history/{tasks['record-deleted']}").status_code == 200
    assert leftovers(data_dir) == sorted(uploads.values())

    start_again()

    assert leftovers(data_dir) == sorted(uploads[name] for name in ("polling", "failed", "sent-by-v0.1.0"))
