import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from app.api.batch import NOT_SUBMITTED
from app.api.batch import QUEUED_TEXT as BATCH_QUEUED_TEXT
from app.api.transcription import SUBMISSION_FAILED, SUBMISSION_FAILED_TEXT
from app.core.batch_state import BatchState
from app.core.task_status import UNFINISHED, TaskStatus
from app.database.models import BatchFile, BatchJob, TranscriptionLog
from app.database.session import _create_engine
from app.exceptions import TransientError
from app.repositories.batch_job_repository import BatchJobRepository
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.runtime import run_mode
from app.tasks import batch_core
from tests.support.db_faults import writes_fail
from tests.support.fake_provider import FAKE_MODEL, Fail, Restart
from tests.support.older_batches import unreadable_older_batch
from tests.support.run_modes import run_mode_with, unreachable
from tests.support.synthetic_audio import synthetic_audio
from tests.support.task_api import (
    current_tasks,
    follow,
    leftovers,
    receive,
    receive_until,
    receive_until_text,
    send_task,
    stored_segments,
    upload,
)
from tests.support.waiting import TIMEOUT, wait_until

LINES = [(0.2, 1.5, 0, "おはよう。"), (2.3, 3.6, 1, "こんにちは。")]


@pytest.fixture
def test_engine(own_database):
    return own_database


@pytest.fixture
def api(api, fake):
    return api


@pytest.fixture
def batch_fake(fake):
    fake.model_capabilities = replace(fake.model_capabilities, supports_batch=True)
    return fake


NOTHING = {"processing": [], "queued": [], "failed": [], "batches": [], "unseen_completed": 0}


def ids(tasks: list[dict]) -> list[str]:
    return [task["task_uuid"] for task in tasks]


def held(fake, count: int) -> list[threading.Event]:
    fake.script = [list(LINES) for _ in range(count)]
    fake.holds = [threading.Event() for _ in range(count)]
    return fake.holds


def test_three_files_are_transcribed_in_order_and_counted_until_they_are_seen(api, fake):
    holds = held(fake, 3)
    names = ["first.wav", "second.wav", "third.wav"]
    first, second, third = [send_task(api, f"uid-{name}", name) for name in names]

    def now() -> dict:
        listed = current_tasks(api)
        assert len(listed["processing"]) + len(listed["queued"]) + listed["unseen_completed"] == 3
        return listed

    wait_until(lambda: ids(now()["processing"]) == [first])
    listed = now()
    assert [(task["task_uuid"], task["file_uid"], task["original_filename"])
            for task in listed["processing"] + listed["queued"]] == [
        (task_uuid, f"uid-{name}", name) for task_uuid, name in zip((first, second, third), names, strict=True)]

    holds[0].set()
    wait_until(lambda: ids(now()["processing"]) == [second])
    listed = now()
    assert (ids(listed["queued"]), listed["unseen_completed"]) == ([third], 1)

    holds[1].set()
    holds[2].set()
    wait_until(lambda: now()["unseen_completed"] == 3)
    assert api.post("/api/v1/tasks/seen").json() == {"seen": 3}
    assert current_tasks(api) == NOTHING


def test_another_browser_gets_the_same_answer(api, fake):
    holds = held(fake, 3)
    fake.reports = ["轉到一半了"]
    sent = [send_task(api, f"uid-{number}") for number in range(3)]
    holds[0].set()
    wait_until(lambda: [(task["task_uuid"], task["status_text"]) for task in current_tasks(api)["processing"]]
               == [(sent[1], fake.reports[-1])])
    other = TestClient(api.app)

    assert current_tasks(other) == current_tasks(api)
    assert other.post("/api/v1/tasks/seen").json() == {"seen": 1}
    assert current_tasks(api)["unseen_completed"] == 0


def test_tasks_from_before_the_upgrade_count_as_seen(api, db_session):
    db_session.add_all([TranscriptionLog(status=status, original_filename="old.wav", is_batch=False)
                        for status in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)])
    db_session.commit()

    assert current_tasks(api) == NOTHING


SAME_AS_BROADCAST = ("status_text", "progress_notice", "error_code", "error_message")


def seen_from_here(task: dict) -> dict:
    return {field: task[field] for field in SAME_AS_BROADCAST}


def seen_from_websocket(message: dict) -> dict:
    return {field: message.get(field) for field in SAME_AS_BROADCAST}


def test_a_task_reads_the_same_here_as_on_its_websocket(api, fake):
    [first, second] = held(fake, 2)
    fake.reports = ["轉到一半了"]
    fake.notice = "可用的記憶體不夠"
    send_task(api, "uid-ahead", "ahead.wav")
    wait_until(lambda: len(fake.calls) == 1)
    task_uuid = send_task(api, "uid-both", "both.wav")

    with follow(api, "uid-both", task_uuid) as ws:
        waiting = receive(ws)
        assert seen_from_here(current_tasks(api)["queued"][0]) == seen_from_websocket(waiting)

        first.set()
        running = receive_until_text(ws, fake.reports[-1])
        assert running["progress_notice"] == fake.notice
        assert seen_from_here(current_tasks(api)["processing"][0]) == seen_from_websocket(running)
        second.set()


def failed_task(api, fake, file_uid: str) -> tuple[str, dict]:
    [hold] = held(fake, 1)
    fake.script = [Fail("模型壞掉了")]
    task_uuid = send_task(api, file_uid)
    with follow(api, file_uid, task_uuid) as ws:
        hold.set()
        return task_uuid, receive_until(ws, TaskStatus.FAILED)[-1]


def test_a_failed_task_stays_listed_with_its_reason_until_it_is_dismissed(api, fake):
    task_uuid, end = failed_task(api, fake, "uid-fails")

    [failed] = current_tasks(api)["failed"]
    assert (failed["task_uuid"], failed["status_code"]) == (task_uuid, TaskStatus.FAILED)
    assert seen_from_here(failed) == seen_from_websocket(end)
    assert "模型壞掉了" in failed["status_text"]
    assert api.post("/api/v1/tasks/seen").json() == {"seen": 0}
    assert ids(current_tasks(api)["failed"]) == [task_uuid]

    for _ in range(2):
        assert api.post(f"/api/v1/tasks/{task_uuid}/dismiss").json() == {"task_uuid": task_uuid}
    assert current_tasks(api) == NOTHING
    assert api.get(f"/api/v1/history/{task_uuid}").json()["status"] == TaskStatus.FAILED


def test_only_failed_tasks_can_be_dismissed(api, fake):
    [hold] = held(fake, 1)
    task_uuid = send_task(api, "uid-not-failed")
    wait_until(lambda: current_tasks(api)["processing"])

    assert api.post(f"/api/v1/tasks/{task_uuid}/dismiss").status_code == 409
    hold.set()
    wait_until(lambda: current_tasks(api)["unseen_completed"] == 1)
    assert api.post(f"/api/v1/tasks/{task_uuid}/dismiss").status_code == 409
    assert current_tasks(api)["unseen_completed"] == 1

    for unknown in (uuid4(), "not-a-task"):
        assert api.post(f"/api/v1/tasks/{unknown}/dismiss").status_code == 404


def refusal(api, over: str, **fields) -> dict:
    request = {"original_filename": "refused.wav", "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja",
               **fields}
    if "filename" not in request:
        request["filename"] = upload(api)
    if over == "http":
        response = api.post("/api/v1/tasks", json={"file_uid": "uid-refused", **request})
        assert response.status_code == 400
        answer = response.json()
        return {"reason": answer.pop("detail"), **answer}
    with api.websocket_connect("/api/v1/ws/uid-refused") as ws:
        ws.send_json(request)
        message = receive(ws)
    return {"reason": message["status_text"], "error_code": message["error_code"],
            "error_message": message["error_message"]}


@pytest.mark.parametrize("fields", [
    {"model": "no-such-model"}, {"service_tier": "flex"}, {"api_keys": "a-plaintext-key"},
    {"filename": "../app.db"}, {"filename": "already-swept-away.wav"},
], ids=["unknown-model", "unsupported-mode", "plaintext-key", "unsafe-filename", "missing-upload"])
def test_a_refused_file_says_why_and_leaves_nothing_behind(api, fake, data_dir, fields):
    refused = refusal(api, "http", **fields)

    assert refused == refusal(api, "websocket", **fields)
    assert refused["reason"]
    assert current_tasks(api) == NOTHING
    assert api.get("/api/v1/history").json()["total"] == 0
    assert leftovers(data_dir) == []
    assert fake.calls == []


def test_a_file_that_cannot_be_handed_over_says_so_and_leaves_nothing_behind(api, fake, data_dir, app_log):
    with run_mode_with(submit_transcription=unreachable):
        response = api.post("/api/v1/tasks", json={
            "file_uid": "uid-not-handed-over", "filename": upload(api), "original_filename": "voice.wav",
            "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja"})

    assert (response.status_code, response.json()) == (500, {
        "detail": SUBMISSION_FAILED_TEXT, **SUBMISSION_FAILED.fields()})
    assert current_tasks(api) == NOTHING
    assert api.get("/api/v1/history").json()["total"] == 0
    assert leftovers(data_dir) == []
    assert "ConnectionError" in "\n".join(app_log)


def cancel(api, task_uuid: str) -> dict:
    response = api.post(f"/api/v1/tasks/{task_uuid}/cancel")
    assert response.status_code == 200, response.text
    return response.json()


def status_of(api, task_uuid: str) -> str:
    return api.get(f"/api/v1/history/{task_uuid}").json()["status"]


def test_a_waiting_task_can_be_cancelled_and_the_one_behind_it_still_runs(api, fake, data_dir):
    holds = held(fake, 2)
    running, unwanted, waiting = [send_task(api, f"uid-{number}") for number in range(3)]
    wait_until(lambda: ids(current_tasks(api)["processing"]) == [running])

    assert cancel(api, unwanted) == {"task_uuid": unwanted, "cancelled": True}

    assert ids(current_tasks(api)["queued"]) == [waiting]
    for hold in holds:
        hold.set()
    wait_until(lambda: current_tasks(api)["unseen_completed"] == 2)
    assert status_of(api, unwanted) == TaskStatus.CANCELLED
    assert len(fake.calls) == 2
    wait_until(lambda: leftovers(data_dir) == [])


def test_a_running_task_stops_when_it_is_cancelled(api, fake):
    held(fake, 1)
    running, waiting = [send_task(api, f"uid-{number}") for number in range(2)]
    fake.script = [list(LINES)]
    wait_until(lambda: len(fake.calls) == 1)

    assert cancel(api, running) == {"task_uuid": running, "cancelled": True}

    wait_until(lambda: current_tasks(api)["unseen_completed"] == 1)
    assert fake.cancelled == 1
    assert [status_of(api, task) for task in (running, waiting)] == [TaskStatus.CANCELLED, TaskStatus.COMPLETED]


@pytest.mark.parametrize("end", [LINES, Fail("模型壞掉了")], ids=["completes", "fails"])
def test_what_ends_after_the_cancel_stays_cancelled(api, fake, end):
    [hold] = held(fake, 1)
    fake.ignores_cancel = True
    fake.script = [end, list(LINES)]
    unwanted, following = [send_task(api, f"uid-{number}") for number in range(2)]
    wait_until(lambda: len(fake.calls) == 1)

    assert cancel(api, unwanted)["cancelled"] is True
    hold.set()
    wait_until(lambda: status_of(api, following) == TaskStatus.COMPLETED)

    now = current_tasks(api)
    assert (now["processing"], now["queued"], now["failed"], now["unseen_completed"]) == ([], [], [], 1)
    assert status_of(api, unwanted) == TaskStatus.CANCELLED
    assert stored_segments(api, unwanted) == []


@pytest.mark.parametrize("end, ended", [
    (LINES, TaskStatus.COMPLETED), (Fail("模型壞掉了"), TaskStatus.FAILED),
], ids=["completed", "failed"])
def test_a_task_that_already_ended_cannot_be_cancelled(api, fake, end, ended):
    fake.script = [end]
    task_uuid = send_task(api, "uid-ended")
    wait_until(lambda: status_of(api, task_uuid) == ended)
    before = current_tasks(api)

    assert cancel(api, task_uuid) == {"task_uuid": task_uuid, "cancelled": False, "reason": "finished"}

    assert (status_of(api, task_uuid), current_tasks(api)) == (ended, before)


def test_a_cancel_counts_even_when_the_task_cannot_be_told(api, fake):
    [hold] = held(fake, 1)
    task_uuid = send_task(api, "uid-cannot-be-told")
    wait_until(lambda: len(fake.calls) == 1)

    with run_mode_with(request_cancel=unreachable, revoke=unreachable, publish=unreachable):
        assert cancel(api, task_uuid) == {"task_uuid": task_uuid, "cancelled": True}
    assert current_tasks(api) == NOTHING
    hold.set()
    wait_until(lambda: not run_mode.get().is_alive(task_uuid))

    assert status_of(api, task_uuid) == TaskStatus.CANCELLED
    assert stored_segments(api, task_uuid) == []
    assert current_tasks(api) == NOTHING


def test_a_task_whose_model_is_no_longer_listed_can_still_be_cancelled(api, fake):
    held(fake, 1)
    task_uuid = send_task(api, "uid-model-withdrawn")
    wait_until(lambda: len(fake.calls) == 1)
    fake.withdrawn = True

    assert cancel(api, task_uuid)["cancelled"] is True
    wait_until(lambda: not run_mode.get().is_alive(task_uuid))
    assert status_of(api, task_uuid) == TaskStatus.CANCELLED


def test_cancelling_twice_succeeds_twice_and_is_announced_once(api, fake):
    held(fake, 1)
    running, waiting = [send_task(api, f"uid-{number}") for number in range(2)]
    wait_until(lambda: len(fake.calls) == 1)
    announced = []
    publish = run_mode.get().publish

    def recorded(message: dict) -> None:
        announced.append((message["task_uuid"], message["status_code"]))
        publish(message)

    with run_mode_with(publish=recorded):
        for _ in range(2):
            assert cancel(api, waiting) == {"task_uuid": waiting, "cancelled": True}

    assert announced == [(waiting, TaskStatus.CANCELLED)]
    assert ids(current_tasks(api)["processing"]) == [running]


def test_cancelling_a_task_that_does_not_exist_is_not_found(api):
    for unknown in (uuid4(), "not-a-task"):
        assert api.post(f"/api/v1/tasks/{unknown}/cancel").status_code == 404


def test_a_cancel_that_cannot_be_recorded_changes_nothing(api, fake, test_engine):
    [hold] = held(fake, 1)
    task_uuid = send_task(api, "uid-cancel-not-recorded")
    wait_until(lambda: len(fake.calls) == 1)

    with writes_fail(test_engine, "transcription_logs", "UPDATE"):
        assert api.post(f"/api/v1/tasks/{task_uuid}/cancel").status_code == 500
    assert ids(current_tasks(api)["processing"]) == [task_uuid]
    hold.set()
    wait_until(lambda: status_of(api, task_uuid) == TaskStatus.COMPLETED)


def test_a_task_cancelled_while_it_is_being_handed_over_never_starts(api, fake, data_dir):
    handing_over, let_go = threading.Event(), threading.Event()
    submit = run_mode.get().submit_transcription

    def slow(*args) -> None:
        handing_over.set()
        let_go.wait(TIMEOUT)
        submit(*args)

    with run_mode_with(submit_transcription=slow), ThreadPoolExecutor(1) as page:
        sending = page.submit(send_task, api, "uid-handing-over")
        try:
            assert handing_over.wait(TIMEOUT)
            [listed] = current_tasks(api)["queued"]
            assert cancel(api, listed["task_uuid"])["cancelled"] is True
        finally:
            let_go.set()
        task_uuid = sending.result(TIMEOUT)

    assert task_uuid == listed["task_uuid"]
    fake.script = [list(LINES)]
    following = send_task(api, "uid-following")
    wait_until(lambda: status_of(api, following) == TaskStatus.COMPLETED)
    assert status_of(api, task_uuid) == TaskStatus.CANCELLED
    assert len(fake.calls) == 1
    assert api.get(f"/api/v1/transcripts/{task_uuid}/audio").content == synthetic_audio()
    wait_until(lambda: leftovers(data_dir) == [])


def cancel_queued(api) -> list[str]:
    response = api.post("/api/v1/tasks/cancel-queued")
    assert response.status_code == 200, response.text
    return response.json()["cancelled"]


def test_cancelling_the_queue_leaves_the_running_one_alone(api, fake, data_dir):
    [hold] = held(fake, 1)
    running, *waiting = [send_task(api, f"uid-{number}") for number in range(3)]
    wait_until(lambda: len(fake.calls) == 1)

    assert sorted(cancel_queued(api)) == sorted(waiting)

    now = current_tasks(api)
    assert (ids(now["processing"]), now["queued"]) == ([running], [])
    hold.set()
    wait_until(lambda: status_of(api, running) == TaskStatus.COMPLETED)
    assert [status_of(api, task) for task in waiting] == [TaskStatus.CANCELLED] * 2
    assert len(fake.calls) == 1
    wait_until(lambda: leftovers(data_dir) == [])
    assert cancel_queued(api) == []


def test_the_next_file_does_not_start_while_the_queue_is_being_cancelled(api, fake):
    [hold] = held(fake, 1)
    running, *waiting = [send_task(api, f"uid-{number}") for number in range(3)]
    wait_until(lambda: len(fake.calls) == 1)
    mode = run_mode.get()

    def late(task_id: str, terminate: bool = False) -> None:
        hold.set()
        wait_until(lambda: not any(mode.is_alive(task) for task in waiting))
        mode.revoke(task_id, terminate)

    with run_mode_with(revoke=late):
        assert sorted(cancel_queued(api)) == sorted(waiting)

    assert [status_of(api, task) for task in (running, *waiting)] == [
        TaskStatus.COMPLETED, TaskStatus.CANCELLED, TaskStatus.CANCELLED]
    assert len(fake.calls) == 1


def batch_request(api, batch_id: str, names: list[str], **fields) -> dict:
    return {"batch_id": batch_id, "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja",
            "files": [{"filename": upload(api, name), "original_filename": name, "file_uid": name} for name in names],
            **fields}


def send_batch(api, batch_id: str, names: list[str]) -> None:
    response = api.post("/api/v1/tasks/batches", json=batch_request(api, batch_id, names))
    assert (response.status_code, response.json()) == (200, {"batch_id": batch_id, "rejected": []})


def follow_batch(api, batch_id: str):
    return api.websocket_connect(f"/api/v1/batch/ws/{batch_id}/reattach")


def shown_status(api) -> tuple[str, str]:
    [batch] = current_tasks(api)["batches"]
    return batch["status_code"], batch["status_text"]


def heard_status(message: dict) -> tuple[str, str]:
    return message["status_code"], message["status_text"]


def test_a_batch_is_listed_with_its_files_until_they_have_all_ended(api, batch_fake):
    batch_fake.script = [list(LINES), Fail("模型壞掉了")]
    batch_fake.poll_holds = [threading.Event()]
    names = ["fine.wav", "broken.wav"]

    send_batch(api, "batch-here", names)

    assert batch_fake.polling.wait(TIMEOUT)
    now = current_tasks(api)
    assert {**now, "batches": []} == NOTHING
    [batch] = now["batches"]
    assert (batch["batch_id"], batch["is_alive"], batch["recoverable"]) == ("batch-here", True, False)
    assert [(file["file_uid"], file["original_filename"], file["status_code"]) for file in batch["files"]] == [
        (name, name, TaskStatus.PROCESSING) for name in names]

    batch_fake.poll_holds[0].set()
    wait_until(lambda: current_tasks(api)["batches"] == [])
    now = current_tasks(api)
    assert now["unseen_completed"] == 1
    assert [(task["task_uuid"], task["batch_id"]) for task in now["failed"]] == [
        (batch["files"][1]["task_uuid"], "batch-here")]


def test_a_file_that_ends_while_the_answer_is_being_put_together_is_counted_once(api, test_engine, db_session):
    alone = [uuid4() for _ in range(3)]
    in_batch = [uuid4() for _ in range(4)]
    db_session.add(BatchJob(batch_id="batch-ending", status=BatchState.POLLING))
    db_session.flush()
    db_session.add_all([
        *(TranscriptionLog(task_uuid=task, status=TaskStatus.PROCESSING, is_batch=False) for task in alone),
        *(TranscriptionLog(task_uuid=task, status=TaskStatus.PROCESSING, is_batch=True, batch_id="batch-ending")
          for task in in_batch[:-1]),
        *(BatchFile(task_uuid=task, batch_id="batch-ending", seq=seq, file_uid=f"uid-{seq}",
                    original_filename=f"{seq}.wav", status=TaskStatus.PROCESSING)
          for seq, task in enumerate(in_batch)),
    ])
    db_session.commit()
    elsewhere = _create_engine(str(test_engine.url))
    ending = list(zip(alone, in_batch, strict=False))

    def two_end(*_):
        if not ending:
            return
        single, of_batch = ending.pop(0)
        with sessionmaker(bind=elsewhere)() as db:
            for task in (single, of_batch):
                TranscriptionLogRepository().update_log(db, task, {"status": TaskStatus.COMPLETED, "unseen": True})
            BatchJobRepository().update_file(db, of_batch, {"status": TaskStatus.COMPLETED})

    event.listen(test_engine, "after_cursor_execute", two_end)
    try:
        while (now := current_tasks(api))["unseen_completed"] < 6:
            [batch] = now["batches"]
            unfinished = [file for file in batch["files"] if file["status_code"] in UNFINISHED]
            assert len(now["processing"]) + len(unfinished) + now["unseen_completed"] == 7
    finally:
        event.remove(test_engine, "after_cursor_execute", two_end)
        elsewhere.dispose()

    assert [file["status_code"] for file in now["batches"][0]["files"]] == [
        *[TaskStatus.COMPLETED] * 3, TaskStatus.PROCESSING]


def test_a_batch_reads_the_same_here_as_on_its_websocket(api, batch_fake, monkeypatch):
    monkeypatch.setattr(batch_core, "FIRST_POLL_SECONDS", 0.01)
    batch_fake.hold = threading.Event()
    batch_fake.batch_polls = ["RUNNING"]
    batch_fake.poll_holds = [threading.Event(), threading.Event()]
    send_batch(api, "batch-both", ["both.wav"])
    assert batch_fake.started.wait(TIMEOUT)
    wait_until(lambda: shown_status(api) == (TaskStatus.PROCESSING, "上傳到 假供應商 中 1/1"))
    heard = []

    with follow_batch(api, "batch-both") as ws:
        receive(ws)
        batch_fake.hold.set()
        for poll in batch_fake.poll_holds:
            heard.append(receive(ws))
            assert shown_status(api) == heard_status(heard[-1])
            poll.set()

    assert [message["status_code"] for message in heard] == [TaskStatus.BATCH_SUBMITTED, TaskStatus.PROCESSING]


def test_a_batch_shows_its_latest_text_whether_it_is_about_the_batch_or_one_file(
        api, batch_fake, quick_transient_retries):
    batch_fake.holds = [threading.Event() for _ in range(4)]
    batch_fake.upload_errors = [TransientError("忙線中"), None, None, RuntimeError("讀不到檔案")]
    batch_fake.submit_errors = [Restart()]
    *before, third = batch_fake.holds
    send_batch(api, "batch-moving", ["busy.wav", "fine.wav", "broken.wav"])

    with follow_batch(api, "batch-moving") as ws:
        receive(ws)
        for hold in before:
            hold.set()
        latest = receive_until_text(ws, "上傳到 假供應商 中 3/3")
        assert shown_status(api) == heard_status(latest)
        third.set()
        assert receive_until(ws, TaskStatus.FAILED)[-1]["file_uid"] == "broken.wav"

    wait_until(lambda: not current_tasks(api)["batches"][0]["is_alive"])
    assert shown_status(api) == heard_status(latest)


def test_a_waiting_batch_can_be_followed_by_its_id(api, batch_fake):
    batch_fake.hold = threading.Event()
    send_batch(api, "batch-ahead", ["ahead.wav"])
    assert batch_fake.started.wait(TIMEOUT)

    send_batch(api, "batch-behind", ["behind.wav"])

    with follow_batch(api, "batch-behind") as ws:
        assert receive(ws)["status_text"] == BATCH_QUEUED_TEXT
        batch_fake.hold.set()
        receive_until(ws, TaskStatus.BATCH_COMPLETED)


@pytest.mark.parametrize("stopped, recoverable", [
    ({"batch_polls": [Restart()]}, True), ({"upload_errors": [Restart()]}, False),
], ids=["waiting-for-the-results", "still-uploading"])
def test_a_batch_that_stopped_says_so_and_whether_it_can_go_on(api, batch_fake, google_key, stopped, recoverable):
    batch_fake.script = [list(LINES)]
    for step, errors in stopped.items():
        setattr(batch_fake, step, errors)

    send_batch(api, "batch-stopped", ["stopped.wav"])

    wait_until(lambda: [batch["is_alive"] for batch in current_tasks(api)["batches"]] == [False])
    [batch] = current_tasks(api)["batches"]
    assert batch["recoverable"] is recoverable
    assert [file["status_code"] for file in batch["files"]] == [TaskStatus.PROCESSING]
    if recoverable:
        assert api.post("/api/v1/batch/batch-stopped/recover", json={}).status_code == 200
        wait_until(lambda: not current_tasks(api)["batches"])
        assert current_tasks(api) == {**NOTHING, "unseen_completed": 1}


def test_an_older_batch_whose_files_cannot_be_read_is_still_listed(api, db_session):
    unreadable_older_batch(db_session, "batch-older")

    [batch] = current_tasks(api)["batches"]

    assert (batch["batch_id"], batch["is_alive"], batch["recoverable"], batch["files"]) == (
        "batch-older", False, False, [])


def test_a_file_of_a_batch_cannot_be_cancelled_on_its_own(api, batch_fake):
    batch_fake.script = [list(LINES)]
    batch_fake.poll_holds = [threading.Event()]
    send_batch(api, "batch-whole", ["part.wav"])
    assert batch_fake.polling.wait(TIMEOUT)
    [file] = current_tasks(api)["batches"][0]["files"]

    response = api.post(f"/api/v1/tasks/{file['task_uuid']}/cancel")

    assert (response.status_code, bool(response.json()["detail"])) == (409, True)
    assert cancel_queued(api) == []
    batch_fake.poll_holds[0].set()
    wait_until(lambda: current_tasks(api) == {**NOTHING, "unseen_completed": 1})
    assert api.post(f"/api/v1/tasks/{file['task_uuid']}/cancel").status_code == 409


def test_a_rejected_file_does_not_hold_back_the_rest_of_the_batch(api, batch_fake):
    batch_fake.script = [list(LINES)]
    request = batch_request(api, "batch-with-a-gap", ["here.wav"])
    request["files"].append({"filename": "swept-away.wav", "original_filename": "gone.wav", "file_uid": "gone.wav"})

    rejected = api.post("/api/v1/tasks/batches", json=request).json()["rejected"]

    assert [(file["file_uid"], file["status_code"]) for file in rejected] == [("gone.wav", TaskStatus.FAILED)]
    wait_until(lambda: current_tasks(api) == {**NOTHING, "unseen_completed": 1})


def not_sent(api, over: str, names: list[str], **fields) -> list[dict]:
    request = batch_request(api, f"batch-refused-{over}", names, **fields)
    if over == "http":
        response = api.post("/api/v1/tasks/batches", json=request)
        assert response.status_code == 400
        answer = response.json()
        rejected = answer.pop("rejected")
        assert answer == {"detail": rejected[0]["status_text"], "error_code": rejected[0]["error_code"],
                          "error_message": rejected[0]["error_message"]}
        return rejected
    batch_id = request.pop("batch_id")
    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        ws.send_json(request)
        messages = [receive(ws) for _ in request["files"]]
    assert {message.pop("client_id") for message in messages} == {batch_id}
    return messages


@pytest.mark.parametrize("fields", [
    {"api_keys": "a-plaintext-key"}, {"model": "no-such-model"},
    {"files": [{"filename": "swept-away.wav", "original_filename": "gone.wav", "file_uid": "gone.wav"}]},
], ids=["plaintext-key", "unknown-model", "missing-upload"])
def test_a_refused_batch_says_why_and_leaves_nothing_behind(api, batch_fake, data_dir, fields):
    names = [] if "files" in fields else ["one.wav", "two.wav"]

    rejected = not_sent(api, "http", names, **fields)

    assert rejected == not_sent(api, "websocket", names, **fields)
    assert all(file["status_text"] for file in rejected)
    assert current_tasks(api) == NOTHING
    assert api.get("/api/v1/history").json()["total"] == 0
    assert leftovers(data_dir) == []


def test_a_batch_that_cannot_be_handed_over_says_so_and_leaves_nothing_behind(api, batch_fake, data_dir, app_log):
    with run_mode_with(submit_batch=unreachable):
        response = api.post("/api/v1/tasks/batches", json=batch_request(api, "batch-lost", ["one.wav", "two.wav"]))

    assert (response.status_code, response.json()) == (500, {
        "detail": SUBMISSION_FAILED_TEXT, **SUBMISSION_FAILED.fields()})
    assert current_tasks(api) == NOTHING
    assert leftovers(data_dir) == []
    assert "ConnectionError" in "\n".join(app_log)
    with follow_batch(api, "batch-lost") as ws:
        assert receive(ws)["error_message"] == NOT_SUBMITTED.detail
