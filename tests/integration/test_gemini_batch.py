import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.task_status import TaskStatus
from app.runtime import run_mode
from app.runtime.in_process import InProcessRunMode
from app.tasks import batch_core
from tests.support.db_faults import writes_fail
from tests.support.fake_genai import Reply, disconnected, invalid_argument, server_error, unavailable
from tests.support.fake_provider import Restart
from tests.support.run_modes import run_mode_with
from tests.support.task_api import (
    batch_request,
    ends,
    leftovers,
    listed,
    receive_until_text,
    run_batch,
    shown,
    submit_batch,
)
from tests.support.waiting import wait_until

GEMINI = {"provider": "Google", "model": "gemini-4-hydrogen"}
TEXTS = ["一つ目。", "二つ目。"]

pytestmark = pytest.mark.usefixtures("google_key")


@pytest.fixture
def api(gemini, genai, api):
    genai.batch_answered_early = 1
    genai.batch_outcomes = {i: Reply(text=f"[00:00.50]{text}") for i, text in enumerate(TEXTS)}
    return api


@pytest.fixture
def batch_id():
    return str(uuid.uuid4())


@pytest.fixture
def names(batch_id):
    return [f"{batch_id}-a.wav", f"{batch_id}-b.wav"]


@pytest.fixture
def reopen(api):
    modes = []

    def _reopen() -> None:
        modes.append(InProcessRunMode(concurrency=1))
        run_mode.use(modes[-1])

    yield _reopen
    for mode in modes:
        mode.close(wait=True)


def close_app(mode: InProcessRunMode) -> None:
    run_mode.close()
    started = time.monotonic()
    mode.close(wait=True)
    assert time.monotonic() - started < 5


def close_as_soon_as(text: str, api: TestClient, mode: InProcessRunMode, batch_id: str,
                     names: list[str]) -> None:
    def publish(message: dict) -> None:
        mode.publish(message)
        if message["status_text"] == text:
            run_mode.close()

    with run_mode_with(publish=publish), api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        ws.send_json(batch_request(api, names, **GEMINI))
        receive_until_text(ws, text)
        mode.close(wait=True)


def statuses(api: TestClient, batch_id: str, names: list[str]) -> list[str]:
    items = api.get("/api/v1/history", params={"keyword": batch_id}).json()["items"]
    found = {item["original_filename"]: item["status"] for item in items}
    return [found[name] for name in names]


def recover(api: TestClient, batch_id: str) -> list[str]:
    url = f"/api/v1/batch/{batch_id}/recover"
    assert api.post(url, json={}).status_code == 200
    wait_until(lambda: listed(api, batch_id)["status"] in ("COMPLETED", "FAILED"))
    return [file["result"]["transcripts"]["txt"] for file in api.post(url, json={}).json()["files"]]


LOST_POLLS = pytest.mark.parametrize("error", [disconnected(), server_error(), unavailable()],
                                     ids=["disconnected", "500", "503"])


@LOST_POLLS
def test_a_batch_survives_a_lost_poll(
        api, in_process_run_mode, genai, batch_id, names, quick_transient_retries, error):
    genai.batch_states = [error, "JOB_STATE_SUCCEEDED"]

    messages = run_batch(api, in_process_run_mode, batch_id, names, **GEMINI)

    assert [end["result"]["transcripts"]["txt"] for end in ends(messages, names)] == TEXTS
    assert "暫時錯誤，0.01 秒後重試（1/3）" in [m["status_text"] for m in messages]


@LOST_POLLS
def test_recovery_after_giving_up_has_every_file_even_one_gemini_had_not_reached(
        api, in_process_run_mode, genai, batch_id, names, quick_transient_retries, error):
    genai.batch_states = [error]
    gave_up = run_batch(api, in_process_run_mode, batch_id, names, **GEMINI)
    assert [end["status_code"] for end in ends(gave_up, names)] == [TaskStatus.FAILED] * 2
    assert len(genai.stored) == 2
    assert shown(api, batch_id) == ("FAILED", None, True)

    genai.batch_states = ["JOB_STATE_SUCCEEDED"]

    assert recover(api, batch_id) == TEXTS


def test_recovery_after_the_process_was_stopped_has_every_file(
        api, in_process_run_mode, genai, batch_id, names):
    genai.batch_states = [Restart(), "JOB_STATE_SUCCEEDED"]
    submit_batch(api, in_process_run_mode, batch_id, names, **GEMINI)

    assert len(genai.stored) == 2
    assert shown(api, batch_id) == ("POLLING", False, True)
    assert recover(api, batch_id) == TEXTS


@pytest.mark.parametrize("first_poll, waiting", [
    ("JOB_STATE_RUNNING", "Gemini 處理中"),
    (unavailable(retry_after="30"), "暫時錯誤，30 秒後重試（1/3）"),
], ids=["between-polls", "before-a-retry"])
def test_closing_while_waiting_for_results_takes_seconds_and_recovery_has_every_file(
        api, in_process_run_mode, reopen, genai, batch_id, names, first_poll, waiting):
    genai.batch_states = [first_poll, "JOB_STATE_SUCCEEDED"]
    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        ws.send_json(batch_request(api, names, **GEMINI))
        receive_until_text(ws, waiting)
        close_app(in_process_run_mode)

    reopen()

    assert len(genai.stored) == 2
    assert shown(api, batch_id) == ("POLLING", False, True)
    assert statuses(api, batch_id, names) == [TaskStatus.PROCESSING] * 2
    assert recover(api, batch_id) == TEXTS


@pytest.mark.parametrize("storing", [1, 2])
def test_closing_while_storing_the_results_leaves_the_rest_for_recovery(
        api, in_process_run_mode, reopen, genai, batch_id, names, data_dir, storing):
    close_as_soon_as(f"整理結果中 {storing}/2", api, in_process_run_mode, batch_id, names)

    reopen()

    not_reached = 2 - storing
    assert len(leftovers(data_dir)) == not_reached
    assert shown(api, batch_id) == ("POLLING", False, True)
    assert statuses(api, batch_id, names) == (
        [TaskStatus.COMPLETED] * (storing - 1) + [TaskStatus.PROCESSING] * (1 + not_reached))
    assert recover(api, batch_id) == TEXTS
    assert leftovers(data_dir) == []


def test_closing_during_a_recovery_takes_seconds_and_it_can_be_recovered_again(
        api, in_process_run_mode, reopen, genai, batch_id, names, quick_transient_retries):
    genai.batch_states = [disconnected()]
    run_batch(api, in_process_run_mode, batch_id, names, **GEMINI)
    genai.batch_states = ["JOB_STATE_RUNNING"]
    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        assert api.post(f"/api/v1/batch/{batch_id}/recover", json={}).status_code == 200
        receive_until_text(ws, "Gemini 處理中")
        genai.batch_states = ["JOB_STATE_SUCCEEDED"]
        close_app(in_process_run_mode)

    reopen()

    assert len(genai.stored) == 2
    assert shown(api, batch_id) == ("RECOVERING", False, True)
    assert recover(api, batch_id) == TEXTS


@pytest.mark.parametrize("uploading, refused", [(1, False), (2, False), (1, True)],
                         ids=["first-file", "last-file", "first-file-refused"])
def test_closing_while_uploading_sends_nothing_more(
        api, in_process_run_mode, reopen, genai, gemini, batch_id, names, uploading, refused):
    genai.processing_polls = 1
    genai.processing_fails = refused
    gemini.sleep = lambda seconds: run_mode.close() if len(genai.display_names) == uploading else None
    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        ws.send_json(batch_request(api, names, **GEMINI))
        receive_until_text(ws, "上傳到 Gemini 中 1/2")
        in_process_run_mode.close(wait=True)

    reopen()

    assert len(genai.display_names) == uploading
    assert genai.prompts == []
    assert genai.stored == {}
    assert_ended_at_the_next_start(api, batch_id, names)


def test_closing_before_a_file_is_uploaded_leaves_it_here(
        api, in_process_run_mode, reopen, genai, batch_id, names):
    close_as_soon_as("上傳到 Gemini 中 2/2", api, in_process_run_mode, batch_id, names)

    reopen()

    assert len(genai.display_names) == 1
    assert genai.stored == {}
    assert_ended_at_the_next_start(api, batch_id, names)


@pytest.mark.parametrize("operation", ["files.upload", "batches.create"])
def test_closing_while_a_retry_is_waiting_sends_nothing_more(
        api, in_process_run_mode, reopen, genai, batch_id, names, operation):
    genai.failing[operation] = unavailable(retry_after="30")
    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        ws.send_json(batch_request(api, names, **GEMINI))
        receive_until_text(ws, "暫時錯誤，30 秒後重試（1/3）")
        close_app(in_process_run_mode)

    reopen()

    assert genai.prompts == []
    assert genai.stored == {}
    assert_ended_at_the_next_start(api, batch_id, names)


def assert_ended_at_the_next_start(api: TestClient, batch_id: str, names: list[str]) -> None:
    assert shown(api, batch_id) == ("UPLOADING", False, False)
    assert statuses(api, batch_id, names) == [TaskStatus.PROCESSING] * 2
    batch_core.end_stopped_uploads()
    assert shown(api, batch_id) == ("FAILED", None, False)
    assert statuses(api, batch_id, names) == [TaskStatus.FAILED] * 2


@pytest.mark.parametrize("state", [
    "JOB_STATE_SUCCEEDED", "JOB_STATE_FAILED", "JOB_STATE_EXPIRED", "JOB_STATE_CANCELLED"])
def test_the_audio_on_google_is_deleted_once_the_batch_ends(
        api, in_process_run_mode, genai, batch_id, names, state):
    genai.batch_states = [state]

    run_batch(api, in_process_run_mode, batch_id, names, **GEMINI)

    assert len(genai.display_names) == 2
    assert genai.stored == {}


def test_the_audio_on_google_is_deleted_when_the_batch_cannot_be_sent(
        api, in_process_run_mode, genai, batch_id, names):
    genai.failing["batches.create"] = invalid_argument()

    run_batch(api, in_process_run_mode, batch_id, names, **GEMINI)

    assert len(genai.display_names) == 2
    assert genai.stored == {}


@pytest.mark.parametrize("unwritable", ["NEW.gemini_job_name IS NOT NULL", "NEW.status = 'COMPLETED'"],
                         ids=["the-submission", "the-end"])
def test_the_audio_on_google_is_deleted_when_the_database_cannot_record(
        api, in_process_run_mode, genai, batch_id, names, test_engine, unwritable):
    with writes_fail(test_engine, "batch_jobs", "UPDATE", when=unwritable):
        run_batch(api, in_process_run_mode, batch_id, names, **GEMINI)

    assert len(genai.prompts) == 2
    assert genai.stored == {}
