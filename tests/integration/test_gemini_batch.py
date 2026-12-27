import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.task_status import TaskStatus
from tests.support.db_faults import writes_fail
from tests.support.fake_genai import Reply, disconnected, invalid_argument, server_error, unavailable
from tests.support.task_api import ends, recover, run_batch, shown, stored_segments

GEMINI = {"provider": "Google", "model": "gemini-4-hydrogen"}
NAMES = ["gemini-batch-a.wav", "gemini-batch-b.wav"]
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


def texts(api: TestClient, messages: list[dict]) -> list[str]:
    return ["".join(s["text"] for s in stored_segments(api, end["task_uuid"]))
            for end in ends(messages, NAMES)]


LOST_POLLS = pytest.mark.parametrize("error", [disconnected(), server_error(), unavailable()],
                                     ids=["disconnected", "500", "503"])


@LOST_POLLS
def test_a_batch_survives_a_lost_poll(
        api, in_process_run_mode, genai, batch_id, quick_transient_retries, error):
    genai.batch_states = [error, "JOB_STATE_SUCCEEDED"]

    messages = run_batch(api, in_process_run_mode, batch_id, NAMES, **GEMINI)

    assert texts(api, messages) == TEXTS
    assert "暫時錯誤，0.01 秒後重試（1/3）" in [m["status_text"] for m in messages]


@LOST_POLLS
def test_recovery_after_giving_up_has_every_file_even_one_gemini_had_not_reached(
        api, in_process_run_mode, genai, batch_id, quick_transient_retries, error):
    genai.batch_states = [error]
    gave_up = run_batch(api, in_process_run_mode, batch_id, NAMES, **GEMINI)
    assert [end["status_code"] for end in ends(gave_up, NAMES)] == [TaskStatus.FAILED] * 2
    assert len(genai.stored) == 2
    assert shown(api, batch_id) == ("FAILED", None, True)

    genai.batch_states = ["JOB_STATE_SUCCEEDED"]

    assert texts(api, recover(api, batch_id)) == TEXTS


@pytest.mark.parametrize("state", [
    "JOB_STATE_SUCCEEDED", "JOB_STATE_FAILED", "JOB_STATE_EXPIRED", "JOB_STATE_CANCELLED"])
def test_the_audio_on_google_is_deleted_once_the_batch_ends(
        api, in_process_run_mode, genai, batch_id, state):
    genai.batch_states = [state]

    run_batch(api, in_process_run_mode, batch_id, NAMES, **GEMINI)

    assert len(genai.display_names) == 2
    assert genai.stored == {}


def test_the_audio_on_google_is_deleted_when_the_batch_cannot_be_sent(
        api, in_process_run_mode, genai, batch_id):
    genai.failing["batches.create"] = invalid_argument()

    run_batch(api, in_process_run_mode, batch_id, NAMES, **GEMINI)

    assert len(genai.display_names) == 2
    assert genai.stored == {}


@pytest.mark.parametrize("unwritable", ["NEW.gemini_job_name IS NOT NULL", "NEW.status = 'COMPLETED'"],
                         ids=["the-submission", "the-end"])
def test_the_audio_on_google_is_deleted_when_the_database_cannot_record(
        api, in_process_run_mode, genai, batch_id, test_engine, unwritable):
    with writes_fail(test_engine, "batch_jobs", "UPDATE", when=unwritable):
        run_batch(api, in_process_run_mode, batch_id, NAMES, **GEMINI)

    assert len(genai.prompts) == 2
    assert genai.stored == {}
