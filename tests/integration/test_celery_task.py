import json
import uuid
from dataclasses import replace

import fakeredis
import pytest

from app.core.task_status import TaskStatus
from app.exceptions import TransientError
from app.provider.base import DEFAULT_QUEUE
from app.runtime import run_mode
from app.runtime.celery_redis import CHANNEL
from tests.support.fake_provider import FAKE_MODEL, Fail, Restart
from tests.support.fake_redis import fake_redis_run_mode
from tests.support.older_batches import (
    SPANS,
    OlderFile,
    sent_by_previous_release,
    unreadable_older_batch,
)
from tests.support.synthetic_audio import synthetic_audio
from tests.support.task_api import file_results, last_heard, shown
from tests.support.waiting import cancel_when_dispatched

LINES = [(0.2, 1.5, 0, "おはよう。"), (2.3, 3.6, 1, "こんにちは。")]
TERMINAL = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}


@pytest.fixture
def redis_server():
    return fakeredis.FakeServer()


@pytest.fixture
def redis_run_mode(redis_server):
    mode = fake_redis_run_mode(redis_server)
    previous = run_mode.use(mode)
    yield mode
    run_mode.use(previous)
    mode.close()


@pytest.fixture
def broadcasts(redis_server):
    pubsub = fakeredis.FakeRedis(server=redis_server).pubsub()
    pubsub.subscribe(CHANNEL)
    pubsub.get_message(timeout=1)  # 訂閱確認

    def drain() -> list[dict]:
        messages = []
        while (message := pubsub.get_message(ignore_subscribe_messages=True, timeout=0.1)):
            messages.append(json.loads(message["data"]))
        return messages

    yield drain
    pubsub.close()


@pytest.fixture
def celery_in_memory(monkeypatch, uploads, task_db, redis_run_mode, fake):
    from app.celery.celery import celery_app
    from app.core.config import get_settings

    assert not get_settings().is_standalone, "這裡測的是 Docker 模式"

    monkeypatch.setitem(celery_app.conf, "broker_url", "memory://")
    monkeypatch.setitem(celery_app.conf, "result_backend", "cache+memory://")
    # 這個執行緒之前建立過的結果後端用的是舊設定，換掉
    monkeypatch.delattr(celery_app._local, "backend", raising=False)


@pytest.fixture
def transcribe_media_task(celery_in_memory):
    from app.celery.task import transcribe_media_task as task

    return task


def task_params(uploads, file_uid: str) -> dict:
    path = uploads / f"{file_uid}.wav"
    path.write_bytes(synthetic_audio())
    return {
        "file_path": str(path),
        "provider": "fake",
        "model": FAKE_MODEL,
        "api_keys": "",
        "source_lang": "ja",
        "original_filename": path.name,
        "client_id": file_uid,
        "file_uid": file_uid,
    }


def retry_notices(messages: list[dict]) -> int:
    return sum(m["status_code"] == TaskStatus.PROCESSING and "暫時錯誤" in m["status_text"]
               for m in messages)



def worker_discards_revoked(task, params: dict, task_id: str, *, terminated: bool = False) -> None:
    """worker 丟掉被撤銷的任務時送出的訊號：還沒執行的（在佇列中）照樣送，執行中被強制終止的帶 ``terminated``。"""
    from celery.app.task import Context
    from celery.signals import task_revoked

    task_revoked.send(sender=task, request=Context(id=task_id, args=[params], kwargs={}),
                      terminated=terminated, signum=None, expired=False)


def results(messages: list[dict]) -> list[str]:
    return [m["status_code"] for m in messages if m["status_code"] in TERMINAL]


@pytest.mark.parametrize("transient_errors", [1, 2, 3])
def test_transient_errors_retry_only_that_chunk_and_the_task_completes(
        transcribe_media_task, uploads, fake, broadcasts, client, quick_transient_retries,
        transient_errors):
    fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
    fake.script = ([[(0.2, 0.8, 0, "おはよう。")]]
                   + [TransientError("503 服務暫時無法使用")] * transient_errors
                   + [[(0.2, 0.8, 1, "こんにちは。")]])
    task_id = str(uuid.uuid4())

    result = transcribe_media_task.apply(args=[task_params(uploads, "uid-recovers")],
                                         task_id=task_id)

    messages = broadcasts()
    assert result.state == "SUCCESS"
    assert fake.durations == pytest.approx([4.9] + [2.3] * (transient_errors + 1), abs=0.01)
    assert retry_notices(messages) == transient_errors
    assert results(messages) == [TaskStatus.COMPLETED]
    assert client.get(f"/api/v1/history/{task_id}").json()["status"] == TaskStatus.COMPLETED


def test_task_fails_when_the_retries_run_out_and_celery_does_not_rerun_it(
        transcribe_media_task, uploads, fake, broadcasts, client, quick_transient_retries):
    fake.script = [TransientError("503 服務暫時無法使用")] * 4
    task_id = str(uuid.uuid4())

    result = transcribe_media_task.apply(args=[task_params(uploads, "uid-gives-up")],
                                         task_id=task_id)

    messages = broadcasts()
    assert result.state == "FAILURE"
    assert len(fake.calls) == 4
    assert retry_notices(messages) == 3
    assert results(messages) == [TaskStatus.FAILED]
    record = client.get(f"/api/v1/history/{task_id}").json()
    assert record["status"] == TaskStatus.FAILED
    assert "暫時錯誤重試 3 次仍失敗（503 服務暫時無法使用）" in record["error_message"]


def test_transient_error_reaching_the_task_is_a_failure_and_celery_does_not_rerun_it(
        transcribe_media_task, uploads, fake, broadcasts, client):
    fake.open_error = TransientError("503 服務暫時無法使用")
    task_id = str(uuid.uuid4())

    result = transcribe_media_task.apply(args=[task_params(uploads, "uid-escaped")],
                                         task_id=task_id)

    assert result.state == "FAILURE"
    assert fake.opened == 1
    assert results(broadcasts()) == [TaskStatus.FAILED]
    assert client.get(f"/api/v1/history/{task_id}").json()["status"] == TaskStatus.FAILED


def test_cancel_after_the_task_completed_finds_nothing_to_cancel(
        transcribe_media_task, uploads, fake, client):
    fake.script = [list(LINES)]
    task_id = str(uuid.uuid4())

    transcribe_media_task.apply(args=[task_params(uploads, "uid-done")], task_id=task_id)

    response = client.post("/api/v1/transcription/uid-done/cancel").json()
    assert response == {"file_uid": "uid-done", "cancelled": False, "reason": "not-started"}
    assert client.get(f"/api/v1/history/{task_id}").json()["status"] == TaskStatus.COMPLETED


def test_a_local_task_on_the_gpu_worker_keeps_the_computer_awake_until_the_grace_period_ends(
        transcribe_media_task, uploads, fake, system_power):
    fake.script = [list(LINES)]
    fake.examine = lambda audio: system_power.awake

    result = transcribe_media_task.apply(args=[task_params(uploads, "uid-host-awake")],
                                         task_id=str(uuid.uuid4()))

    assert result.state == "SUCCESS"
    assert fake.examined == [True]
    assert system_power.awake
    system_power.end_grace()
    assert (system_power.awake, len(system_power.reasons), system_power.withdrawn) == (False, 1, 1)


def test_a_local_task_on_the_gpu_worker_of_a_modern_standby_laptop_on_battery_keeps_the_display_on_too(
        transcribe_media_task, uploads, fake, system_power):
    system_power.uses_modern_standby = True
    system_power.uses_battery = True
    fake.script = [list(LINES)]
    fake.examine = lambda audio: (system_power.awake, system_power.display_on)

    result = transcribe_media_task.apply(args=[task_params(uploads, "uid-host-display")],
                                         task_id=str(uuid.uuid4()))

    assert result.state == "SUCCESS"
    assert fake.examined == [(True, True)]
    system_power.end_grace()
    assert (system_power.awake, system_power.display_on, system_power.checking) == (False, False, False)


def test_a_task_on_the_default_queue_does_not_keep_the_computer_awake(
        transcribe_media_task, uploads, fake, system_power):
    fake.model_capabilities = replace(fake.model_capabilities, queue=DEFAULT_QUEUE)
    fake.script = [list(LINES)]

    result = transcribe_media_task.apply(args=[task_params(uploads, "uid-default-queue")],
                                         task_id=str(uuid.uuid4()))

    assert result.state == "SUCCESS"
    assert system_power.reasons == []


@pytest.mark.parametrize("retain_audio", [True, False], ids=["retain", "no-retain"])
def test_task_revoked_before_it_runs_is_recorded_and_its_upload_handled(
        transcribe_media_task, uploads, fake, redis_run_mode, client, monkeypatch, retain_audio):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "retain_audio", retain_audio)
    task_id = str(uuid.uuid4())
    params = task_params(uploads, "uid-revoked")
    redis_run_mode.request_cancel(task_id)

    worker_discards_revoked(transcribe_media_task, params, task_id)

    assert fake.calls == []
    assert client.get(f"/api/v1/history/{task_id}").json()["status"] == TaskStatus.CANCELLED
    audio = client.get(f"/api/v1/transcripts/{task_id}/audio")
    if retain_audio:
        assert audio.content == synthetic_audio()
    else:
        assert audio.status_code == 404
    assert list(uploads.iterdir()) == []
    assert redis_run_mode.is_cancel_requested(task_id) is False


class QueuedInBroker:
    def __init__(self, inner):
        self._inner = inner
        self.revoked = []

    def submit_transcription(self, task_id, task_params_dict, queue):
        pass

    def revoke(self, task_id, terminate=False):
        self.revoked.append((task_id, terminate))

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_cancelling_a_queued_gemini_task_still_terminates_it(
        transcribe_media_task, uploads, redis_run_mode, client, monkeypatch):
    from app.api import transcription, upload

    monkeypatch.setattr(transcription, "TEMP_UPLOADS_DIR", uploads)
    monkeypatch.setattr(upload, "TEMP_UPLOADS_DIR", uploads)
    queued = QueuedInBroker(redis_run_mode)
    run_mode.use(queued)
    name = "gemini-queued.wav"
    uploaded = client.post("/api/v1/upload", files={"file": (name, synthetic_audio(), "audio/wav")})

    with client.websocket_connect("/api/v1/ws/uid-gemini-queued") as ws:
        ws.send_json({"filename": uploaded.json()["filename"], "original_filename": name,
                      "provider": "Google", "model": "gemini-4-hydrogen", "source_lang": "ja"})
        cancel_when_dispatched(client, "uid-gemini-queued")

    assert [terminate for _, terminate in queued.revoked] == [True]


def test_revoked_signal_leaves_a_terminated_task_to_its_own_finishing(
        transcribe_media_task, uploads, fake, redis_run_mode, client):
    task_id = str(uuid.uuid4())
    params = task_params(uploads, "uid-terminated")

    worker_discards_revoked(transcribe_media_task, params, task_id, terminated=True)

    assert client.get(f"/api/v1/history/{task_id}").status_code == 404
    assert [p.name for p in uploads.iterdir()] == ["uid-terminated.wav"]


@pytest.fixture
def batch_tasks(celery_in_memory, fake):
    from app.celery.batch_task import batch_recover_task, batch_transcribe_task

    fake.model_capabilities = replace(fake.model_capabilities, supports_batch=True)
    return batch_transcribe_task, batch_recover_task


def batch_params(uploads, batch_id: str, file_uids: list[str]) -> dict:
    files = []
    for file_uid in file_uids:
        path = uploads / f"{file_uid}.wav"
        path.write_bytes(synthetic_audio())
        files.append({"file_path": str(path), "original_filename": path.name, "file_uid": file_uid})
    return {"files": files, "provider": "fake", "model": FAKE_MODEL, "api_keys": "",
            "source_lang": "ja", "client_id": batch_id, "batch_id": batch_id}


def test_batch_files_end_like_tasks_in_docker_mode(batch_tasks, uploads, fake, broadcasts, client):
    run, _ = batch_tasks
    fake.script = [list(LINES), Fail("音檔無法解碼")]

    result = run.apply(args=[batch_params(uploads, "batch-docker", ["docker-a", "docker-b"])],
                       task_id=str(uuid.uuid4()))

    messages = broadcasts()
    assert result.state == "SUCCESS"
    ends = file_results(messages)
    assert {uid: m["status_code"] for uid, m in ends.items()} == {
        "docker-a": TaskStatus.COMPLETED, "docker-b": TaskStatus.FAILED}
    segments = client.get(f"/api/v1/transcripts/{ends['docker-a']['task_uuid']}").json()["segments"]
    assert [s["text"] for s in segments] == ["おはよう。", "こんにちは。"]
    failed = client.get(f"/api/v1/history/{ends['docker-b']['task_uuid']}").json()
    assert (failed["status"], failed["is_batch"]) == (TaskStatus.FAILED, True)
    assert messages[-1]["status_code"] == TaskStatus.BATCH_COMPLETED
    assert list(uploads.iterdir()) == []


@pytest.mark.usefixtures("google_key")
def test_batch_restarted_while_polling_recovers_in_docker_mode(
        batch_tasks, uploads, fake, broadcasts, client, db_session, monkeypatch):
    from app.celery.celery import celery_app

    run, _ = batch_tasks
    fake.script = [list(LINES)]
    fake.batch_polls = [Restart()]
    run_id = str(uuid.uuid4())
    with pytest.raises(Restart):
        run.apply(args=[batch_params(uploads, "batch-docker-restart", ["docker-restart"])],
                  task_id=run_id)
    started = [m for m in broadcasts() if m.get("file_uid") == "docker-restart"]
    assert {m["status_code"] for m in started} == {TaskStatus.PROCESSING}
    # 被砍掉的 worker 來不及回報：結果後端還記著那次執行在跑（task_track_started）
    celery_app.backend.store_result(run_id, None, "STARTED")
    assert shown(client, "batch-docker-restart") == ("POLLING", True, False)
    last_heard(db_session, "batch-docker-restart", minutes_ago=11)
    assert shown(client, "batch-docker-restart") == ("POLLING", False, True)
    monkeypatch.setitem(celery_app.conf, "task_always_eager", True)

    response = client.post("/api/v1/batch/batch-docker-restart/recover",
                           json={})

    assert response.status_code == 200, response.text
    recovered = file_results(broadcasts())["docker-restart"]
    assert (recovered["status_code"], recovered["task_uuid"]) == (
        TaskStatus.COMPLETED, started[-1]["task_uuid"])
    segments = client.get(f"/api/v1/transcripts/{recovered['task_uuid']}").json()["segments"]
    assert [(s["start"], s["text"]) for s in segments] == [
        (pytest.approx(0.2), "おはよう。"), (pytest.approx(4.7), "こんにちは。")]
    assert list(uploads.iterdir()) == []


@pytest.mark.usefixtures("google_key")
def test_a_batch_whose_polling_broke_off_is_recovered_from_the_task_page_in_docker_mode(
        batch_tasks, uploads, fake, broadcasts, client, monkeypatch):
    from app.celery.celery import celery_app

    run, _ = batch_tasks
    fake.script = [list(LINES)]
    fake.batch_polls = [RuntimeError("連線中斷")]
    run.apply(args=[batch_params(uploads, "batch-docker-broke-off", ["docker-broke-off"])],
              task_id=str(uuid.uuid4()))
    first = file_results(broadcasts())["docker-broke-off"]
    assert first["status_code"] == TaskStatus.FAILED
    assert shown(client, "batch-docker-broke-off") == ("FAILED", None, True)
    monkeypatch.setitem(celery_app.conf, "task_always_eager", True)

    response = client.post("/api/v1/batch/batch-docker-broke-off/recover",
                           json={})

    assert response.status_code == 200, response.text
    recovered = file_results(broadcasts())["docker-broke-off"]
    assert (recovered["status_code"], recovered["task_uuid"]) == (
        TaskStatus.COMPLETED, first["task_uuid"])


@pytest.mark.usefixtures("google_key")
def test_a_recovery_still_in_the_queue_keeps_the_batch_recovering_in_docker_mode(
        batch_tasks, uploads, fake, client, db_session, redis_run_mode, monkeypatch):
    from datetime import datetime, timedelta

    from app.database.models import BatchJob

    run, _ = batch_tasks
    fake.script = [list(LINES)]
    fake.batch_polls = [RuntimeError("連線中斷")]
    run.apply(args=[batch_params(uploads, "batch-docker-queued", ["docker-queued"])],
              task_id=str(uuid.uuid4()))
    db_session.query(BatchJob).filter_by(batch_id="batch-docker-queued").update(
        {BatchJob.created_at: datetime.now() - timedelta(hours=1)})
    db_session.commit()
    monkeypatch.setattr(redis_run_mode, "submit_recover", lambda batch_id, api_key: str(uuid.uuid4()))

    response = client.post("/api/v1/batch/batch-docker-queued/recover",
                           json={})

    assert response.status_code == 200, response.text
    assert shown(client, "batch-docker-queued") == ("RECOVERING", None, False)


def test_a_batch_sent_by_the_previous_release_recovers_in_docker_mode(
        batch_tasks, fake, broadcasts, client, db_session):
    _, recover = batch_tasks
    fake.script = [list(LINES)]
    name = fake.submit_batch([(None, "")], "older")
    task_uuids = sent_by_previous_release(db_session, "batch-docker-older", name,
                                          [OlderFile("docker-older", SPANS)])

    result = recover.apply(args=["batch-docker-older", "test-key"])

    recovered = file_results(broadcasts())["docker-older"]
    assert result.state == "SUCCESS"
    assert (recovered["status_code"], recovered["task_uuid"]) == (
        TaskStatus.COMPLETED, task_uuids["docker-older"])
    segments = client.get(f"/api/v1/transcripts/{task_uuids['docker-older']}").json()["segments"]
    assert [(s["start"], s["text"]) for s in segments] == [
        (pytest.approx(0.2), "おはよう。"), (pytest.approx(4.7), "こんにちは。")]


def test_an_older_batch_whose_file_list_cannot_be_read_is_left_alone_in_docker_mode(
        batch_tasks, fake, broadcasts, db_session):
    from app.database.models import BatchJob

    _, recover = batch_tasks
    unreadable_older_batch(db_session, "batch-docker-unreadable", "FAILED")

    result = recover.apply(args=["batch-docker-unreadable", "test-key"])

    assert result.state == "SUCCESS"
    assert "讀不出它的檔案清單" in broadcasts()[-1]["status_text"]
    assert fake.opened == 0
    db_session.expire_all()
    assert db_session.get(BatchJob, "batch-docker-unreadable").status == "FAILED"


def test_batch_recovers_in_docker_mode(batch_tasks, uploads, fake, broadcasts, client):
    run, recover = batch_tasks
    fake.script = [list(LINES)]
    fake.batch_polls = [RuntimeError("連線中斷")]
    run.apply(args=[batch_params(uploads, "batch-docker-recover", ["docker-recover"])],
              task_id=str(uuid.uuid4()))
    first = file_results(broadcasts())["docker-recover"]
    assert first["status_code"] == TaskStatus.FAILED

    result = recover.apply(args=["batch-docker-recover", "test-key"])

    recovered = file_results(broadcasts())["docker-recover"]
    assert result.state == "SUCCESS"
    assert (recovered["status_code"], recovered["task_uuid"]) == (
        TaskStatus.COMPLETED, first["task_uuid"])
    segments = client.get(f"/api/v1/transcripts/{first['task_uuid']}").json()["segments"]
    assert [(s["start"], s["text"]) for s in segments] == [
        (pytest.approx(0.2), "おはよう。"), (pytest.approx(4.7), "こんにちは。")]


class StartingWorker:
    def __init__(self, *queues: str):
        from celery import Celery

        self.app = Celery("starting-worker", broker="memory://")
        if queues:
            self.app.amqp.queues.select(list(queues))


def stopped_while_uploading(run, uploads, batch_id: str, file_uid: str) -> None:
    from app.celery.celery import celery_app

    run_id = str(uuid.uuid4())
    with pytest.raises(Restart):
        run.apply(args=[batch_params(uploads, batch_id, [file_uid])], task_id=run_id)
    celery_app.backend.store_result(run_id, None, "STARTED")


def test_a_batch_stopped_while_uploading_fails_when_the_worker_starts_again(
        batch_tasks, uploads, fake, broadcasts, client):
    from app.celery import celery as worker

    run, _ = batch_tasks
    fake.upload_errors = [Restart()]
    stopped_while_uploading(run, uploads, "batch-docker-uploading", "docker-uploading")
    assert shown(client, "batch-docker-uploading") == ("UPLOADING", True, False)

    worker.on_worker_start(sender=StartingWorker())

    assert shown(client, "batch-docker-uploading") == ("FAILED", None, False)
    ended = file_results(broadcasts())["docker-uploading"]
    assert ended["status_code"] == TaskStatus.FAILED
    saved = client.get(f"/api/v1/history/{ended['task_uuid']}").json()
    assert (saved["status"], saved["is_batch"]) == (TaskStatus.FAILED, True)
    assert list(uploads.iterdir()) == []


def test_the_gpu_worker_starting_leaves_uploading_batches_alone(
        batch_tasks, uploads, fake, broadcasts, client):
    from app.celery import celery as worker

    run, _ = batch_tasks
    fake.upload_errors = [Restart()]
    stopped_while_uploading(run, uploads, "batch-gpu-worker", "gpu-worker")

    worker.on_worker_start(sender=StartingWorker("local_asr"))

    assert shown(client, "batch-gpu-worker") == ("UPLOADING", True, False)
