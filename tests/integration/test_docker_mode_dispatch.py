"""不用 eager（``task_always_eager``）：eager 在派送的當下就把任務跑完，任務從來不在佇列裡，撤銷與存活查詢都測不到。"""
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import fakeredis
import pytest
from celery.result import AsyncResult

import main
from app.api.transcription import QUEUED_TEXT
from app.core.config import get_settings
from app.core.task_status import TaskStatus
from app.database.models import TranscriptionLog
from app.provider import registry
from app.provider.base import LOCAL_QUEUE
from app.runtime import run_mode
from app.services import audio_store
from app.tasks import heartbeat
from tests.support.api_client import api_client
from tests.support.fake_provider import FAKE_MODEL, FakeProvider, Listen
from tests.support.fake_redis import fake_redis_run_mode
from tests.support.run_modes import run_mode_with, unreachable
from tests.support.synthetic_audio import VOICED, synthetic_audio
from tests.support.task_api import (
    current_tasks,
    flat_times,
    follow,
    leftovers,
    listed,
    receive_until,
    receive_until_text,
    send_task,
    stored_segments,
    task_record,
    upload,
)
from tests.support.waiting import TIMEOUT, cancel_when_dispatched, wait_until

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"

LINES = [(0.2, 1.5, 0, "おはよう。"), (2.3, 3.6, 1, "こんにちは。")]
TERMINAL = (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)

FILE_TIMES = {"recorded_at": "2025-03-14T10:00:00", "file_modified_at": "2025-03-20T16:15:30.250000"}


@pytest.fixture
def test_engine(own_database):
    return own_database


@pytest.fixture
def redis_server():
    return fakeredis.FakeServer()


@pytest.fixture
def docker_run_mode(redis_server):
    mode = fake_redis_run_mode(redis_server)
    previous = run_mode.use(mode)
    yield mode
    run_mode.use(previous)
    mode.close()


@pytest.fixture
def celery_app(monkeypatch):
    """記憶體 broker 的佇列整個行程共用，前後各清一次，上一個測試留下的任務不會被下一個 worker 拿到。"""
    from app.celery.celery import celery_app as app
    from app.core.config import get_settings

    assert not get_settings().is_standalone, "這裡測的是 Docker 模式"
    monkeypatch.setitem(app.conf, "broker_url", "memory://")
    monkeypatch.setitem(app.conf, "result_backend", "cache+memory://")
    # 記憶體 broker 預設每秒才看一次佇列
    monkeypatch.setitem(app.conf, "broker_transport_options",
                        {**app.conf.broker_transport_options, "polling_interval": 0.01})
    monkeypatch.setitem(app.conf, "worker_hijack_root_logger", False)
    # 之前照舊設定建立過的結果後端與連線池，換掉
    monkeypatch.delattr(app._local, "backend", raising=False)
    monkeypatch.setattr(app, "_pool", None)
    monkeypatch.setattr(app.amqp, "_producer_pool", None)
    _purge(app)
    yield app
    _purge(app)


def _purge(app) -> None:
    with app.connection_for_write() as connection:
        for queue in (app.conf.task_default_queue, LOCAL_QUEUE):
            connection.default_channel.queue_purge(queue)


@contextmanager
def worker(app, fake, queue: str):
    """停下 worker 要約 4 秒（Celery 的同步迴圈每 2 秒才看一次停止旗標），所以情境併在少數幾個測試裡。"""
    from celery.contrib.testing.worker import start_worker

    with start_worker(app, pool="solo", concurrency=1, perform_ping_check=False,
                      queues=[queue], loglevel="WARNING"):
        try:
            yield
        finally:
            fake.release_holds()


@pytest.fixture
def gpu_worker(celery_app, fake, docker_run_mode, task_db):
    assert fake.model_capabilities.queue == LOCAL_QUEUE
    with worker(celery_app, fake, LOCAL_QUEUE):
        yield


@pytest.fixture
def container_worker(celery_app, fake, docker_run_mode, task_db):
    with worker(celery_app, fake, celery_app.conf.task_default_queue):
        yield


@pytest.fixture
def api(test_engine, data_dir, task_db, docker_run_mode, fake):
    with api_client(test_engine) as client:
        yield client


WORKER = textwrap.dedent("""
    import json, pathlib, sys, threading
    from dataclasses import replace
    from unittest.mock import MagicMock
    sys.path[:0] = sys.argv[1:3]
    sys.modules.update({"torch": MagicMock(), "silero_vad": None})  # 和 tests/conftest.py 一樣不載入

    import fakeredis
    from app.celery.task import transcribe_media_task
    from app.provider import registry
    from app.runtime import keep_awake, run_mode
    from tests.support.fake_provider import FakeProvider
    from tests.support.fake_redis import fake_redis_run_mode
    from tests.support.fake_system_power import FakeSystemPower

    power = FakeSystemPower()  # 不真的向 Windows 提出電源要求
    keep_awake.use(keep_awake.KeepAwake(power, later=power.later, every=power.every))
    run_mode.use(fake_redis_run_mode(fakeredis.FakeServer()))
    signals = pathlib.Path(sys.argv[3])

    def register(name, **capabilities):
        fake = FakeProvider()
        fake.model_capabilities = replace(fake.model_capabilities, **capabilities)
        fake.examine = halfway
        fake.hold = threading.Event()
        registry.register(name, fake)

    def halfway(audio):
        audio.with_name(f"{audio.stem}_mono16k.wav").touch()  # 本機轉錄時，單聲道的副本寫在音檔旁邊
        (signals / audio.name).touch()

    register("fake", remove_silence=False)
    register("cloud", queue="celery", single_pass_seconds=5)

    for task_id, params, _ in json.loads(sys.argv[4]):
        threading.Thread(target=transcribe_media_task.apply, kwargs={"args": [params], "task_id": task_id}).start()
""")


@contextmanager
def nobody_picks_them_up():
    sent = []
    with run_mode_with(submit_transcription=lambda *message: sent.append(message)):
        yield sent


@pytest.fixture
def kill_a_worker_halfway(celery_app, data_dir):
    def kill(sent) -> None:
        signals = data_dir / f"signals-{uuid.uuid4()}"
        signals.mkdir()
        env = {**os.environ, "PYTHONIOENCODING": "utf-8",
               "DATABASE_URL": f"sqlite:///{(data_dir / 'own.db').as_posix()}",
               **{f"{name.upper()}_DIR": str(data_dir / name)
                  for name in ("temp_uploads", "audio_store", "vad_artifacts")}}
        process = subprocess.Popen(
            [sys.executable, "-c", WORKER, str(BACKEND), str(ROOT), str(signals), json.dumps(sent)],
            cwd=BACKEND, stdin=subprocess.DEVNULL, env=env)

        def halfway() -> bool:
            assert process.poll() is None, "worker 沒有起來"
            return len(list(signals.iterdir())) == len(sent)

        try:
            wait_until(halfway, timeout=60)
        finally:
            process.kill()
            process.wait()
        for task_id, *_ in sent:  # worker 被強制結束之後，Celery 還是說任務在執行
            celery_app.backend.store_result(task_id, None, "STARTED")
            assert run_mode.get().is_alive(task_id) is True

    return kill


def hours_later(db_session, data_dir, hours: float) -> None:
    passed = timedelta(hours=hours)
    for task in db_session.query(TranscriptionLog):
        task.request_timestamp -= passed
        task.started_at = task.started_at and task.started_at - passed
    db_session.commit()
    for path in (data_dir / "temp_uploads").iterdir():
        os.utime(path, (path.stat().st_mtime - passed.total_seconds(),) * 2)


def last_heartbeat(data_dir, minutes_ago: float) -> None:
    for path in (data_dir / "temp_uploads").glob("*.heartbeat"):
        os.utime(path, (time.time() - minutes_ago * 60,) * 2)


INTERRUPTED = ("FAILED", "INTERRUPTED", "超過 12 小時仍在處理中，轉錄途中程式可能關閉或重新啟動了")


def ended_as(api, task_uuid: str) -> tuple:
    ended = record(api, task_uuid)
    return ended["status"], ended["error_code"], ended["error_message"]


def start_the_api() -> None:
    main.end_unfinished_tasks()
    audio_store.purge_expired()
    main.purge_stale_uploads()


def submit(ws, filename: str, **fields) -> None:
    ws.send_json({"filename": filename, "original_filename": filename, "provider": "fake",
                  "model": FAKE_MODEL, "source_lang": "ja", **fields})


def recorded_file_times(db_session, task_uuid: str) -> dict:
    record = task_record(db_session, task_uuid)
    return {name: getattr(record, name).isoformat() for name in FILE_TIMES}


def record(api, task_uuid: str) -> dict:
    return api.get(f"/api/v1/history/{task_uuid}").json()


def cancel(api, task_uuid: str) -> dict:
    response = api.post(f"/api/v1/tasks/{task_uuid}/cancel")
    assert response.status_code == 200, response.text
    return response.json()


def watching_task_id(db_session, batch_id: str) -> str:
    from app.database.models import BatchJob

    db_session.expire_all()
    return db_session.query(BatchJob).filter_by(batch_id=batch_id).one().celery_task_id


def test_a_single_file_task_completes_and_cancelling_it_afterwards_changes_nothing(
        api, fake, gpu_worker, db_session):
    fake.script = [list(LINES)]
    filename = upload(api)

    with api.websocket_connect("/api/v1/ws/uid-docker") as ws:
        submit(ws, filename, **FILE_TIMES)
        messages = receive_until(ws, *TERMINAL)
    end = messages[-1]

    assert [m["status_text"] for m in messages[:2]] == [QUEUED_TEXT, "準備中"]
    assert end["status_code"] == TaskStatus.COMPLETED
    assert "こんにちは。" in end["result"]["transcripts"]["srt"]
    assert len(fake.calls) == 1
    assert recorded_file_times(db_session, end["task_uuid"]) == FILE_TIMES

    # 宣告完成之後，Celery 還要一點時間才把任務記成結束：兩種原因都可能
    response = api.post("/api/v1/transcription/uid-docker/cancel").json()

    assert response["cancelled"] is False
    assert response["reason"] in ("not-started", "finished")
    assert cancel(api, end["task_uuid"])["reason"] == "finished"
    assert record(api, end["task_uuid"])["status"] == TaskStatus.COMPLETED


def test_cancelling_a_running_task_stops_it_at_the_next_check(api, fake, gpu_worker):
    fake.script = [list(LINES)]
    fake.reports = ["轉到一半了"]
    fake.hold = threading.Event()
    filename = upload(api)

    with api.websocket_connect("/api/v1/ws/uid-docker-running") as ws:
        submit(ws, filename)
        receive_until_text(ws, "轉到一半了")
        [running] = current_tasks(api)["processing"]
        assert (running["file_uid"], running["status_text"]) == ("uid-docker-running", "轉到一半了")
        assert cancel_when_dispatched(api, "uid-docker-running")["cancelled"] is True
        cancelled = receive_until(ws, TaskStatus.CANCELLED)[-1]

    wait_until(lambda: fake.cancelled == 1)
    wait_until(lambda: record(api, cancelled["task_uuid"]).get("status") == TaskStatus.CANCELLED)


def test_cancelling_one_or_all_of_the_queue_revokes_them_and_the_worker_discards_them(
        api, fake, gpu_worker, celery_app, data_dir):
    fake.script = [list(LINES)]
    fake.hold = threading.Event()
    running = send_task(api, "uid-docker-first", "first.wav")
    assert fake.started.wait(TIMEOUT)
    second = upload(api, "second.wav")
    with api.websocket_connect("/api/v1/ws/uid-docker-queued") as ws:
        submit(ws, second)
        [waiting] = receive_until(ws, TaskStatus.PROCESSING)
        assert waiting["status_text"] == QUEUED_TEXT
        queued = waiting["task_uuid"]
        assert cancel_when_dispatched(api, "uid-docker-queued")["cancelled"] is True
        assert receive_until(ws, TaskStatus.CANCELLED)[-1]["status_code"] == TaskStatus.CANCELLED

    assert record(api, queued)["status"] == TaskStatus.CANCELLED
    assert second not in leftovers(data_dir)

    rest = [send_task(api, f"uid-docker-{name}", name) for name in ("third.wav", "fourth.wav")]
    assert api.post("/api/v1/tasks/cancel-queued").json() == {"cancelled": rest}
    now = current_tasks(api)
    assert ([task["task_uuid"] for task in now["processing"]], now["queued"]) == ([running], [])
    fake.hold.set()

    for task_uuid in (queued, *rest):
        wait_until(lambda task_uuid=task_uuid: AsyncResult(task_uuid, app=celery_app).state == "REVOKED")
        assert record(api, task_uuid)["status"] == TaskStatus.CANCELLED
        assert api.get(f"/api/v1/transcripts/{task_uuid}/audio").content == synthetic_audio()
    assert record(api, running)["status"] == TaskStatus.COMPLETED
    assert len(fake.calls) == 1


def test_a_queued_task_whose_queue_is_gone_is_cancelled_at_once(api, celery_app, data_dir):
    lost = send_task(api, "uid-docker-lost")
    _purge(celery_app)
    assert [task["task_uuid"] for task in current_tasks(api)["queued"]] == [lost]
    assert api.delete(f"/api/v1/history/{lost}").status_code == 409

    assert cancel(api, lost) == {"task_uuid": lost, "cancelled": True}

    assert current_tasks(api)["queued"] == []
    assert record(api, lost)["status"] == TaskStatus.CANCELLED
    assert api.get(f"/api/v1/transcripts/{lost}/audio").content == synthetic_audio()
    assert leftovers(data_dir) == []
    assert api.delete(f"/api/v1/history/{lost}").status_code == 200


def test_without_redis_an_unfinished_task_still_says_why_it_cannot_be_deleted_and_can_be_cancelled(
        api, celery_app, redis_server):
    task_uuid = send_task(api, "uid-docker-no-redis")
    redis_server.connected = False
    try:
        with run_mode_with(revoke=unreachable):
            refused = api.delete(f"/api/v1/history/{task_uuid}")
            assert (refused.status_code, refused.json()["detail"]) == (409, "任務還沒結束，結束或取消之後才能刪除")
            assert cancel(api, task_uuid)["cancelled"] is True
    finally:
        redis_server.connected = True
    assert record(api, task_uuid)["status"] == TaskStatus.CANCELLED
    assert api.delete(f"/api/v1/history/{task_uuid}").status_code == 200


def test_tasks_queued_across_an_api_restart_are_transcribed_once(
        test_engine, data_dir, task_db, fake, gpu_worker, docker_run_mode):
    fake.script = [list(LINES)] * 3
    fake.hold = threading.Event()
    uploads = data_dir / "temp_uploads"
    with api_client(test_engine) as api:
        ahead = upload(api, "ahead.wav")
        running = send_task(api, "uid-docker-ahead", filename=ahead)
        assert fake.started.wait(TIMEOUT)
        waiting, unwanted = upload(api, "waiting.wav"), upload(api, "unwanted.wav")
        queued = send_task(api, "uid-docker-waiting", filename=waiting)
        given_up = send_task(api, "uid-docker-unwanted", filename=unwanted)
    in_use = sorted([ahead, f"{ahead}.heartbeat", f"{Path(ahead).stem}_speech_only.wav", waiting, unwanted])
    assert leftovers(data_dir) == in_use
    for name in ("abandoned.wav", "abandoned_speech_only.wav"):
        (uploads / name).touch()
    two_days_ago = time.time() - 2 * 86400
    for path in uploads.iterdir():
        os.utime(path, (two_days_ago, two_days_ago))
    (uploads / "just-uploaded.wav").touch()

    main.end_unfinished_tasks()
    main.purge_stale_uploads()

    assert leftovers(data_dir) == [*in_use, "just-uploaded.wav"]
    with api_client(test_engine) as api:
        assert [record(api, task)["status"] for task in (running, queued)] == ["PROCESSING", "QUEUED"]
        assert api.delete(f"/api/v1/history/{given_up}").status_code == 409
        assert cancel(api, given_up)["cancelled"] is True
        assert api.delete(f"/api/v1/history/{given_up}").status_code == 200
        # 升級之前送出、還在 Redis 裡的訊息：沒有寫過任務紀錄，參數也沒有說寫過
        earlier = str(uuid.uuid4())
        docker_run_mode.submit_transcription(earlier, {
            "file_path": str(uploads / upload(api, "earlier.wav")), "provider": "fake", "model": FAKE_MODEL,
            "api_keys": "", "source_lang": "ja", "original_filename": "earlier.wav",
            "client_id": "uid-docker-earlier", "file_uid": "uid-docker-earlier"}, LOCAL_QUEUE)
        fake.hold.set()
        wait_until(lambda: [record(api, task).get("status") for task in (running, queued, earlier)]
                   == [TaskStatus.COMPLETED] * 3)

    assert len(fake.calls) == 3
    assert not (uploads / unwanted).exists()


@pytest.fixture
def cloud():
    provider = FakeProvider()
    provider.model_capabilities = replace(provider.model_capabilities, queue="celery")
    previous = registry.register("cloud", provider)
    yield
    registry.register("cloud", previous)


@pytest.mark.usefixtures("cloud")
@pytest.mark.parametrize("hours, kept, times", [(13, True, 1), (25, True, 1), (13, False, 1), (13, True, 2)],
                         ids=["13-hours", "25-hours", "not-kept", "killed-again"])
def test_only_the_retained_audio_of_tasks_whose_worker_was_killed_is_left_until_their_records_are_deleted(
        api, data_dir, db_session, monkeypatch, kill_a_worker_halfway, hours, kept, times):
    monkeypatch.setattr(get_settings(), "retain_audio", kept)
    with nobody_picks_them_up() as sent:
        tasks = [send_task(api, f"uid-docker-killed-{provider}", provider=provider) for provider in ("fake", "cloud")]
    assert [queue for *_, queue in sent] == [LOCAL_QUEUE, "celery"]

    for _ in range(times):
        kill_a_worker_halfway(sent)
        hours_later(db_session, data_dir, hours)
        last_heartbeat(data_dir, minutes_ago=11)
        start_the_api()

    assert [ended_as(api, task) for task in tasks] == [INTERRUPTED] * 2
    assert [failed["task_uuid"] for failed in current_tasks(api)["failed"]] == tasks
    assert [name for name in leftovers(data_dir) if not name.endswith(".heartbeat")] == []
    for task in tasks:
        audio = api.get(f"/api/v1/transcripts/{task}/audio")
        assert (audio.content == synthetic_audio()) if kept else (audio.status_code == 404)
    retained = list((data_dir / "audio_store").glob("*"))
    assert len(retained) == (2 if kept else 0)
    assert all(time.time() - path.stat().st_mtime < 3600 for path in retained), "保留天數要從記成失敗時起算"
    for task in tasks:
        assert api.delete(f"/api/v1/history/{task}").status_code == 200
    assert not any(path.exists() for path in retained)


@pytest.mark.parametrize("hours, minutes", [(11, 11 * 60), (13, 9)], ids=["11-hours", "heartbeat-9-minutes-ago"])
def test_a_task_whose_worker_was_killed_is_left_alone_until_both_limits_have_passed(
        api, data_dir, db_session, kill_a_worker_halfway, hours, minutes):
    with nobody_picks_them_up() as sent:
        task = send_task(api, "uid-docker-killed-lately")
    kill_a_worker_halfway(sent)
    hours_later(db_session, data_dir, hours)
    last_heartbeat(data_dir, minutes_ago=minutes)
    before = leftovers(data_dir)

    start_the_api()

    assert record(api, task)["status"] == TaskStatus.PROCESSING
    assert leftovers(data_dir) == before


def test_the_recording_of_a_task_cancelled_after_its_worker_was_killed_is_retained_at_the_next_start(
        api, data_dir, kill_a_worker_halfway):
    with nobody_picks_them_up() as sent:
        task = send_task(api, "uid-docker-killed-then-cancelled")
    kill_a_worker_halfway(sent)
    assert cancel(api, task)["cancelled"] is True

    start_the_api()

    assert record(api, task)["status"] == TaskStatus.CANCELLED
    assert api.get(f"/api/v1/transcripts/{task}/audio").content == synthetic_audio()
    assert leftovers(data_dir) == []


def test_an_api_restart_does_not_make_the_worker_miss_a_cancellation(api, fake, gpu_worker, data_dir):
    fake.script = [list(LINES)]
    fake.hold = threading.Event()
    task = send_task(api, "uid-docker-cancelled-while-restarting")
    assert fake.started.wait(TIMEOUT)
    with run_mode_with(is_cancel_requested=lambda task_id: False):  # worker 還沒有看到
        assert cancel(api, task)["cancelled"] is True
        start_the_api()

    wait_until(lambda: fake.cancelled == 1)
    wait_until(lambda: not leftovers(data_dir))
    assert record(api, task)["status"] == TaskStatus.CANCELLED
    assert api.get(f"/api/v1/transcripts/{task}/audio").content == synthetic_audio()


def assert_an_api_restart_25_hours_later_costs_nothing(api, task, data_dir, db_session, first_part) -> None:
    hours_later(db_session, data_dir, 25)
    wait_until(heartbeat.uploads_being_transcribed)
    start_the_api()
    during = record(api, task)["status"]
    first_part.set()
    wait_until(lambda: not leftovers(data_dir))

    assert flat_times(stored_segments(api, task)) == pytest.approx(flat_times(
        [{"start": start, "end": end} for start, end in VOICED]), abs=0.01)
    assert (during, record(api, task)["status"]) == ("PROCESSING", "COMPLETED")
    assert api.get(f"/api/v1/transcripts/{task}/audio").content == synthetic_audio()


@pytest.mark.parametrize("capabilities, script", [
    ({"single_pass_seconds": 5.0}, [Listen()] * 4),
    ({"continuation": True}, [Listen(stops_after=7.0), Listen()]),
], ids=["in-parts", "continued"])
def test_a_worker_still_transcribing_after_the_limit_finishes_with_the_whole_transcript(
        api, fake, gpu_worker, data_dir, db_session, monkeypatch, capabilities, script):
    monkeypatch.setattr(heartbeat, "INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(get_settings(), "continuation_overlap_seconds", 4.0)
    monkeypatch.setattr(get_settings(), "continuation_min_progress_seconds", 2.0)
    fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False, **capabilities)
    fake.script = script
    first_part = threading.Event()
    fake.holds = [first_part]
    task = send_task(api, "uid-docker-long")
    assert fake.started.wait(TIMEOUT)

    assert_an_api_restart_25_hours_later_costs_nothing(api, task, data_dir, db_session, first_part)


@pytest.fixture
def gpu_worker_started_later(celery_app, fake, docker_run_mode, task_db):
    with ExitStack() as running:
        yield lambda: running.enter_context(worker(celery_app, fake, LOCAL_QUEUE))


def test_a_task_delivered_again_after_its_worker_was_killed_is_transcribed_from_the_retained_audio(
        api, fake, data_dir, db_session, monkeypatch, kill_a_worker_halfway, docker_run_mode,
        gpu_worker_started_later):
    monkeypatch.setattr(heartbeat, "INTERVAL_SECONDS", 0.05)
    with nobody_picks_them_up() as sent:
        task = send_task(api, "uid-docker-delivered-again")
    kill_a_worker_halfway(sent)
    hours_later(db_session, data_dir, 25)
    start_the_api()
    assert ended_as(api, task) == INTERRUPTED

    fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False, single_pass_seconds=5.0)
    fake.script = [Listen()] * 4
    first_part = threading.Event()
    fake.holds = [first_part]
    [message] = sent
    docker_run_mode.submit_transcription(*message)
    gpu_worker_started_later()
    assert fake.started.wait(TIMEOUT)
    assert_an_api_restart_25_hours_later_costs_nothing(api, task, data_dir, db_session, first_part)


def test_two_local_tasks_in_a_row_on_the_gpu_worker_keep_the_computer_awake_without_a_gap(
        api, fake, gpu_worker, system_power):
    fake.script = [list(LINES)] * 2
    fake.hold = threading.Event()
    first = send_task(api, "uid-docker-awake-first")
    assert fake.started.wait(TIMEOUT)
    second = send_task(api, "uid-docker-awake-second")
    with follow(api, "uid-docker-awake-second", second) as ws:
        fake.hold.set()
        assert receive_until(ws, *TERMINAL)[-1]["status_code"] == TaskStatus.COMPLETED

    assert record(api, first)["status"] == TaskStatus.COMPLETED
    assert len(system_power.reasons) == 1
    assert system_power.awake
    system_power.end_grace()
    assert (system_power.awake, system_power.withdrawn) == (False, 1)


@pytest.mark.usefixtures("google_key")
def test_a_batch_runs_on_the_container_worker_and_a_queued_recovery_finds_it_completed(
        api, fake, container_worker, docker_run_mode, db_session, data_dir):
    fake.model_capabilities = replace(fake.model_capabilities, supports_batch=True)
    fake.script = [list(LINES)]
    poll = threading.Event()
    fake.poll_holds = [poll]
    name = "docker-batch.wav"
    filename = upload(api, name)
    request = {"files": [{"filename": filename, "original_filename": name,
                          "file_uid": name, **FILE_TIMES}],
               "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja"}

    with api.websocket_connect("/api/v1/batch/ws/batch-dispatched") as ws:
        ws.send_json(request)
        assert fake.polling.wait(TIMEOUT)
        assert listed(api, "batch-dispatched")["is_alive"] is True
        assert listed(api, "batch-dispatched")["recoverable"] is False
        two_days_ago = time.time() - 2 * 86400
        os.utime(data_dir / "temp_uploads" / filename, (two_days_ago, two_days_ago))
        main.purge_stale_uploads()
        response = api.post("/api/v1/batch/batch-dispatched/recover", json={})
        assert response.status_code == 200, response.text
        poll.set()
        messages = receive_until(ws, TaskStatus.BATCH_COMPLETED)

    ends = [m for m in messages if m.get("file_uid") == name and m["status_code"] in TERMINAL]
    assert [m["status_code"] for m in ends] == [TaskStatus.COMPLETED]
    recovery = watching_task_id(db_session, "batch-dispatched")
    wait_until(lambda: docker_run_mode.is_alive(recovery) is False)
    assert fake.polls == 1
    assert listed(api, "batch-dispatched")["status"] == "COMPLETED"
    assert record(api, ends[0]["task_uuid"])["status"] == TaskStatus.COMPLETED
    assert recorded_file_times(db_session, ends[0]["task_uuid"]) == FILE_TIMES
    assert api.get(f"/api/v1/transcripts/{ends[0]['task_uuid']}/audio").content == synthetic_audio()
