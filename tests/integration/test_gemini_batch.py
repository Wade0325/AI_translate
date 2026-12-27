import pytest
from fastapi.testclient import TestClient

from app.core.task_status import TaskStatus
from tests.support.db_faults import writes_fail
from tests.support.fake_genai import Reply, invalid_argument, unavailable
from tests.support.task_api import ends, recover, run_batch, shown, stored_segments

MODEL = "gemini-4-hydrogen"
NAMES = ["gemini-batch-a.wav", "gemini-batch-b.wav"]
TEXTS = ["一つ目。", "二つ目。"]

pytestmark = pytest.mark.usefixtures("google_key")


@pytest.fixture
def api(gemini, genai, api):
    genai.batch_answered_early = 1
    genai.batch_outcomes = {i: Reply(text=f"[00:00.50]{text}") for i, text in enumerate(TEXTS)}
    return api


def texts(api: TestClient, messages: list[dict]) -> list[str]:
    return ["".join(s["text"] for s in stored_segments(api, end["task_uuid"]))
            for end in ends(messages, NAMES)]


def test_recovery_after_giving_up_has_every_file_even_one_gemini_had_not_reached(
        api, in_process_run_mode, genai, quick_transient_retries):
    genai.batch_states = [unavailable()]
    gave_up = run_batch(api, in_process_run_mode, "gemini-gave-up", NAMES, provider="Google", model=MODEL)
    assert [end["status_code"] for end in ends(gave_up, NAMES)] == [TaskStatus.FAILED] * 2
    assert len(genai.stored) == 2
    assert shown(api, "gemini-gave-up") == ("FAILED", None, True)

    genai.batch_states = ["JOB_STATE_SUCCEEDED"]

    assert texts(api, recover(api, "gemini-gave-up")) == TEXTS


@pytest.mark.parametrize("state", [
    "JOB_STATE_SUCCEEDED", "JOB_STATE_FAILED", "JOB_STATE_EXPIRED", "JOB_STATE_CANCELLED"])
def test_the_audio_on_google_is_deleted_once_the_batch_ends(api, in_process_run_mode, genai, state):
    genai.batch_states = [state]

    run_batch(api, in_process_run_mode, f"gemini-{state}", NAMES, provider="Google", model=MODEL)

    assert len(genai.display_names) == 2
    assert genai.stored == {}


def test_the_audio_on_google_is_deleted_when_the_batch_cannot_be_sent(api, in_process_run_mode, genai):
    genai.failing["batches.create"] = invalid_argument()

    run_batch(api, in_process_run_mode, "gemini-not-sent", NAMES, provider="Google", model=MODEL)

    assert len(genai.display_names) == 2
    assert genai.stored == {}


@pytest.mark.parametrize("unwritable", ["NEW.gemini_job_name IS NOT NULL", "NEW.status = 'COMPLETED'"],
                         ids=["the-submission", "the-end"])
def test_the_audio_on_google_is_deleted_when_the_database_cannot_record(
        api, in_process_run_mode, genai, test_engine, unwritable):
    with writes_fail(test_engine, "batch_jobs", "UPDATE", when=unwritable):
        run_batch(api, in_process_run_mode, f"gemini-unrecorded-{len(unwritable)}", NAMES,
                  provider="Google", model=MODEL)

    assert len(genai.prompts) == 2
    assert genai.stored == {}
