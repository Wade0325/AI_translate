import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update

import main
from app.database.models import MeetingFile, MeetingMinutes, TranscriptionLog
from app.meetings import schedule
from app.provider.base import DEFAULT_QUEUE
from app.runtime import run_mode
from app.runtime.in_process import InProcessRunMode
from tests.support.db_faults import reads_fail, result_unwritable, writes_fail
from tests.support.fake_language_model import BREAKS
from tests.support.fake_provider import Fail
from tests.support.half_sent_upload import half_sent_upload
from tests.support.meeting_api import (
    add_meeting, extraction, item, meeting, organized, start_transcribing, summary, transcribe)
from tests.support.run_modes import dispatch_held, recording_broadcasts
from tests.support.task_api import batch_request, current_tasks, post_task, send_task, until_ended, upload
from tests.support.waiting import TIMEOUT, wait_until

LINES = [(0.5, 2.0, 0, "那预算就八十万，不要再往上加了。"), (2.2, 3.0, 1, "好，八十万我这边可以。")]

NOTHING = extraction()


@pytest.fixture(autouse=True)
def checked_often(monkeypatch):
    monkeypatch.setattr(schedule, "CHECK_SECONDS", 0.05)


@pytest.fixture
def from_now(monkeypatch):
    """之後的檢查都當成現在是這麼久以後。"""
    def move(**time) -> None:
        monkeypatch.setattr(schedule, "clock", lambda: datetime.now() + timedelta(**time))

    return move


def status(api, meeting_id: str) -> str:
    return meeting(api, meeting_id)["status"]


def file_status(api, task: str) -> str:
    return api.get(f"/api/v1/history/{task}").json()["status"]


def organize(api, meeting_id: str) -> dict:
    response = api.post(f"/api/v1/meetings/{meeting_id}/organize")
    assert response.status_code == 200, response.text
    return response.json()


def cancel(api, meeting_id: str) -> dict:
    response = api.post(f"/api/v1/meetings/{meeting_id}/cancel")
    assert response.status_code == 200, response.text
    return response.json()


def order_asked(fake_language_model, lines: list[str]) -> list[str]:
    return [line for messages in fake_language_model.asked for line in lines if line in messages[-1].content]


def two_files_ahead(api, fake, **fields) -> tuple[str, str]:
    """一個正在轉、停在一半，一個排在它後面；放開 ``fake.hold`` 才往下走。"""
    fake.hold = threading.Event()
    before = len(fake.calls)
    running = start_transcribing(api, fake, LINES, "uid-running", **fields)
    wait_until(lambda: len(fake.calls) > before)
    return running, start_transcribing(api, fake, LINES, "uid-queued", **fields)


def test_a_file_added_while_it_is_transcribed_is_organized_once_it_is_done(api, fake, fake_language_model):
    fake.hold = threading.Event()
    task = start_transcribing(api, fake, LINES, "uid-early")
    assert fake.started.wait(TIMEOUT)
    fake_language_model.script = [extraction(decisions=[item("預算定為 80 萬。", 1, 2)]), summary()]

    meeting_id = add_meeting(api, task)
    assert meeting(api, meeting_id)["status"] == "transcribing"
    assert fake_language_model.asked == []

    fake.hold.set()
    done = organized(api, meeting_id)
    assert done["status"] == "completed"
    assert [entry["text"] for entry in done["minutes"]["decisions"]] == ["預算定為 80 萬。"]


def test_a_meeting_does_not_wait_for_the_next_check_once_its_file_is_done(api, fake, fake_language_model, monkeypatch):
    monkeypatch.setattr(schedule, "CHECK_SECONDS", 3600)
    fake.hold = threading.Event()
    meeting_id = add_meeting(api, start_transcribing(api, fake, LINES, "uid-at-once"))
    fake_language_model.script = [NOTHING]

    fake.hold.set()

    assert organized(api, meeting_id)["status"] == "completed"


def test_meetings_added_together_are_organized_once_after_every_file_is_transcribed(api, fake, fake_language_model):
    fake.holds = [threading.Event() for _ in range(3)]
    fake.examine = lambda _audio: fake_language_model.loads
    fake_language_model.script = [NOTHING] * 3
    tasks = [start_transcribing(api, fake, LINES, f"uid-together-{n}") for n in range(3)]
    meetings = [add_meeting(api, task) for task in tasks]

    seen, looked = [], []
    for hold, task in zip(fake.holds, tasks, strict=True):
        wait_until(lambda task=task: file_status(api, task) == "PROCESSING")
        seen.append([status(api, meeting_id) for meeting_id in meetings])
        looked.append(fake_language_model.looked)
        hold.set()
        until_ended(task)

    assert looked == [0, 0, 0]
    assert seen == [
        ["transcribing", "transcribing", "transcribing"],
        ["waiting_for_files", "transcribing", "transcribing"],
        ["waiting_for_files", "waiting_for_files", "transcribing"]]
    assert [organized(api, meeting_id)["status"] for meeting_id in meetings] == ["completed"] * 3
    assert (fake.examined, fake_language_model.loads) == ([0, 0, 0], 1)


def test_once_started_every_waiting_meeting_is_organized_before_the_next_file(api, fake, fake_language_model):
    tasks = [transcribe(api, fake, LINES, f"uid-round-{n}") for n in range(2)]
    fake_language_model.script = [NOTHING] * 2
    fake_language_model.hold = threading.Event()
    first, second = (add_meeting(api, task) for task in tasks)
    assert fake_language_model.waiting.wait(TIMEOUT)

    fake.examine = lambda _audio: [status(api, meeting_id) for meeting_id in (first, second)]
    queued = start_transcribing(api, fake, LINES, "uid-round-next")
    assert [status(api, meeting_id) for meeting_id in (first, second)] == ["organizing", "waiting"]

    fake_language_model.hold.set()
    until_ended(queued)
    assert fake.examined == [["completed", "completed"]]


def test_the_meetings_people_ask_for_come_first_then_the_ones_waiting_longest(api, fake, fake_language_model):
    lines = ["先談預算。", "再談測試。", "然後談合約。", "最後談上線。"]
    tasks = [transcribe(api, fake, [(0.5, 2.0, 0, line)], f"uid-order-{n}") for n, line in enumerate(lines)]
    fake.holds = [threading.Event()] * (len(tasks) + 1)
    running = start_transcribing(api, fake, LINES, "uid-order-running")
    meetings = [add_meeting(api, task) for task in tasks]
    assert [status(api, meeting_id) for meeting_id in meetings] == ["waiting_for_files"] * 4
    fake_language_model.script = [NOTHING] * 4

    assert organize(api, meetings[2])["status"] == "waiting"
    organize(api, meetings[1])
    organize(api, meetings[2])
    assert fake_language_model.loads == 0
    fake.holds[-1].set()

    assert [organized(api, meeting_id)["status"] for meeting_id in meetings] == ["completed"] * 4
    assert file_status(api, running) == "COMPLETED"
    assert order_asked(fake_language_model, lines) == [lines[2], lines[1], lines[0], lines[3]]


def test_a_meeting_people_ask_for_goes_between_the_running_file_and_the_ones_queued_behind_it(
        api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    running, queued = two_files_ahead(api, fake)
    meeting_id = add_meeting(api, task)
    fake_language_model.script = [extraction(decisions=[item("預算定為 80 萬。", 1)]), summary()]
    fake.examine = lambda _audio: (status(api, meeting_id), fake_language_model.loaded)

    organize(api, meeting_id)
    fake.hold.set()

    assert [until_ended(file)[-1]["status_code"] for file in (running, queued)] == ["COMPLETED"] * 2
    assert fake.examined == [("completed", False)]


def test_files_are_still_transcribed_while_the_meetings_cannot_be_read(
        api, fake, fake_language_model, test_engine, app_log):
    task = transcribe(api, fake, LINES)
    running, queued = two_files_ahead(api, fake)
    meeting_id = add_meeting(api, task)
    fake_language_model.script = [NOTHING]

    with reads_fail(test_engine, "meeting_minutes"):
        fake.hold.set()
        assert [until_ended(file)[-1]["status_code"] for file in (running, queued)] == ["COMPLETED"] * 2

    assert organized(api, meeting_id)["status"] == "completed"
    assert any("no such table" in line for line in app_log)
    assert not any("[SQL:" in line for line in app_log)


def test_after_half_an_hour_a_meeting_goes_between_two_files_without_disturbing_the_running_one(
        api, fake, fake_language_model, from_now):
    task = transcribe(api, fake, LINES)
    running, queued = two_files_ahead(api, fake)
    meeting_id = add_meeting(api, task)
    fake_language_model.script = [NOTHING]
    fake.examine = lambda _audio: (status(api, meeting_id), fake_language_model.loaded)

    from_now(minutes=29)
    assert status(api, meeting_id) == "waiting_for_files"
    from_now(minutes=30)
    assert status(api, meeting_id) == "waiting"
    assert file_status(api, running) == "PROCESSING"
    fake.hold.set()

    assert [until_ended(file)[-1]["status_code"] for file in (running, queued)] == ["COMPLETED"] * 2
    assert fake.examined == [("completed", False)]
    assert (fake.cancelled, fake_language_model.loads) == (0, 1)


def test_the_half_hour_counts_from_the_last_file_or_from_when_it_was_added_whichever_is_later(
        api, fake, fake_language_model, db_session):
    tasks = [transcribe(api, fake, LINES, f"uid-since-{n}") for n in range(2)]
    two_files_ahead(api, fake)
    just_added, just_transcribed = (add_meeting(api, task) for task in tasks)
    an_hour_ago = datetime.now() - timedelta(hours=1)
    first_log, second_log = (db_session.get(TranscriptionLog, uuid.UUID(task)) for task in tasks)
    version = db_session.scalar(
        select(MeetingMinutes).where(MeetingMinutes.meeting_id == uuid.UUID(just_transcribed)))

    first_log.completed_at = version.created_at = an_hour_ago
    db_session.commit()
    assert [status(api, each) for each in (just_added, just_transcribed)] == ["waiting_for_files"] * 2

    second_log.completed_at = an_hour_ago
    db_session.commit()
    assert status(api, just_transcribed) == "waiting"


def test_a_meeting_of_two_files_waits_for_both(api, fake, fake_language_model, db_session):
    done = transcribe(api, fake, LINES, "uid-part-1")
    running, queued = two_files_ahead(api, fake)
    meeting_id = add_meeting(api, done)
    db_session.add(MeetingFile(meeting_id=uuid.UUID(meeting_id), task_uuid=uuid.UUID(queued), seq=1))
    db_session.commit()
    fake_language_model.script = [NOTHING]

    organize(api, meeting_id)
    assert status(api, meeting_id) == "transcribing"
    fake.hold.set()

    assert organized(api, meeting_id)["status"] == "completed"
    assert file_status(api, queued) == "COMPLETED"


def test_a_file_still_arriving_is_waited_for_until_it_is_transcribed_too(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING]
    fake.examine = lambda _audio: fake_language_model.loads
    with half_sent_upload() as arriving:
        meeting_id = add_meeting(api, task)
        assert status(api, meeting_id) == "waiting_for_files"
        filename = arriving.finish()

    assert status(api, meeting_id) == "waiting_for_files"
    fake.script = [LINES]
    until_ended(send_task(api, "uid-arrived", filename=filename))

    assert organized(api, meeting_id)["status"] == "completed"
    assert fake.examined == [0]


def test_an_upload_cut_off_halfway_is_not_waited_for(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING]
    with half_sent_upload():
        meeting_id = add_meeting(api, task)
        assert status(api, meeting_id) == "waiting_for_files"

    assert organized(api, meeting_id)["status"] == "completed"


def test_a_file_that_arrived_is_waited_for_one_minute_when_nobody_sends_it_to_be_transcribed(
        api, fake, fake_language_model, from_now):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING]
    upload(api)
    meeting_id = add_meeting(api, task)
    from_now(seconds=45)
    assert status(api, meeting_id) == "waiting_for_files"

    from_now(seconds=60)

    assert organized(api, meeting_id)["status"] == "completed"


def test_a_file_that_was_refused_is_not_waited_for(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING]
    assert post_task(api, "uid-refused", provider="nobody").status_code == 400

    assert organized(api, add_meeting(api, task))["status"] == "completed"


def test_a_file_between_its_record_and_the_queue_is_waited_for(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING]
    fake.script = [LINES]
    fake.examine = lambda _audio: fake_language_model.loads
    with ThreadPoolExecutor(1) as page, dispatch_held() as (recorded, go_on):
        page.submit(send_task, api, "uid-not-queued-yet")
        assert recorded.wait(TIMEOUT)
        meeting_id = add_meeting(api, task)
        assert status(api, meeting_id) == "waiting_for_files"
        go_on.set()

    assert organized(api, meeting_id)["status"] == "completed"
    assert fake.examined == [0]


def test_a_file_whose_result_could_not_be_recorded_is_not_waited_for(api, fake, fake_language_model, test_engine):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING]
    with result_unwritable(test_engine, "stuck.wav"):
        stuck = start_transcribing(api, fake, LINES, "uid-stuck", name="stuck.wav")
        until_ended(stuck)
    assert file_status(api, stuck) == "PROCESSING"

    assert organized(api, add_meeting(api, task))["status"] == "completed"


def test_files_transcribed_in_the_cloud_are_not_waited_for(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING] * 2
    fake.model_capabilities = replace(fake.model_capabilities, queue=DEFAULT_QUEUE)
    fake.hold = threading.Event()
    in_the_cloud = start_transcribing(api, fake, LINES, "uid-cloud")
    wait_until(lambda: file_status(api, in_the_cloud) == "PROCESSING")

    assert organized(api, add_meeting(api, task))["status"] == "completed"
    its_own = add_meeting(api, in_the_cloud)
    assert status(api, its_own) == "transcribing"

    fake.hold.set()
    assert organized(api, its_own)["status"] == "completed"


def test_a_closed_language_model_holds_back_neither_the_files_nor_sleep_and_the_meeting_goes_on_once_it_is_open(
        api, fake, fake_language_model, system_power):
    task = transcribe(api, fake, LINES)
    system_power.end_grace()
    fake_language_model.opened = False

    meeting_id = add_meeting(api, task)
    wait_until(lambda: status(api, meeting_id) == "language_model_not_open")
    looked = fake_language_model.looked
    wait_until(lambda: fake_language_model.looked >= looked + 3)
    assert (status(api, meeting_id), system_power.awake) == ("language_model_not_open", False)

    transcribe(api, fake, LINES, "uid-meanwhile")
    wait_until(lambda: status(api, meeting_id) == "language_model_not_open")
    system_power.end_grace()
    assert (fake_language_model.loads, system_power.awake, len(system_power.reasons)) == (0, False, 2)

    fake_language_model.script = [NOTHING]
    fake_language_model.opened = True
    assert organized(api, meeting_id)["status"] == "completed"


def test_a_language_model_closed_halfway_is_waited_for_and_the_meetings_start_over_once_it_is_open(
        api, fake, fake_language_model, monkeypatch):
    monkeypatch.setattr(schedule, "CHECK_SECONDS", 3600)
    tasks = [transcribe(api, fake, LINES, f"uid-halfway-{n}") for n in range(2)]
    fake_language_model.hang()
    meetings = [add_meeting(api, task) for task in tasks]
    assert fake_language_model.waiting.wait(TIMEOUT)

    fake_language_model.opened = False
    wait_until(lambda: [status(api, meeting_id) for meeting_id in meetings] == ["language_model_not_open"] * 2)

    fake_language_model.hold = None
    fake_language_model.script = [NOTHING] * 2
    fake_language_model.opened = True
    transcribe(api, fake, LINES, "uid-halfway-next")
    assert [organized(api, meeting_id)["status"] for meeting_id in meetings] == ["completed"] * 2


def test_a_meeting_that_cannot_be_recorded_is_tried_again_later_and_does_not_block_the_queue(
        api, fake, fake_language_model, test_engine, app_log):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING]
    with writes_fail(test_engine, "meeting_minutes", "UPDATE", when="NEW.status = 'failed'"):
        with writes_fail(test_engine, "minutes_files", "INSERT"):
            meeting_id = add_meeting(api, task)
            wait_until(lambda: any("記不下結果" in line for line in app_log))
            transcribe(api, fake, LINES, "uid-while-full")
            assert status(api, meeting_id) == "waiting"

        assert organized(api, meeting_id)["status"] == "completed"


def test_a_meeting_whose_failure_cannot_be_recorded_either_is_organized_later_by_itself(
        api, fake, fake_language_model, test_engine, app_log):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [BREAKS, BREAKS, NOTHING]
    with writes_fail(test_engine, "meeting_minutes", "UPDATE", when="NEW.status = 'failed'"):
        meeting_id = add_meeting(api, task)
        wait_until(lambda: any("記不下結果" in line for line in app_log))

    assert organized(api, meeting_id)["status"] == "completed"


def test_cancelling_drops_the_request_lets_the_queue_go_on_and_the_meeting_can_be_organized_later(
        api, fake, fake_language_model):
    tasks = [transcribe(api, fake, LINES, f"uid-cancel-{n}") for n in range(2)]
    fake_language_model.hang()
    first, second = (add_meeting(api, task) for task in tasks)
    assert fake_language_model.waiting.wait(TIMEOUT)
    queued = start_transcribing(api, fake, LINES, "uid-cancel-queued")

    assert cancel(api, first)["status"] == "cancelled"
    wait_until(lambda: fake_language_model.dropped == 1)
    fake_language_model.script = [NOTHING] * 2
    fake_language_model.hold.set()

    assert organized(api, second)["status"] == "completed"
    assert until_ended(queued)[-1]["status_code"] == "COMPLETED"
    assert status(api, first) == "cancelled"
    organize(api, first)
    assert organized(api, first)["status"] == "completed"
    assert cancel(api, first)["status"] == "completed"


def test_a_meeting_cancelled_while_waiting_is_not_organized(api, fake, fake_language_model):
    lines = ["先談預算。", "再談測試。"]
    tasks = [transcribe(api, fake, [(0.5, 2.0, 0, line)], f"uid-not-yet-{n}") for n, line in enumerate(lines)]
    two_files_ahead(api, fake)
    first, second = (add_meeting(api, task) for task in tasks)
    fake_language_model.script = [NOTHING]

    assert cancel(api, first)["status"] == "cancelled"
    fake.hold.set()

    assert organized(api, second)["status"] == "completed"
    assert (status(api, first), order_asked(fake_language_model, lines)) == ("cancelled", [lines[1]])


@pytest.mark.parametrize("cancelled", [False, True], ids=["failed", "cancelled"])
def test_a_meeting_whose_file_was_not_transcribed_says_so_and_the_others_go_on(
        api, fake, fake_language_model, cancelled):
    task = transcribe(api, fake, LINES)
    fake.hold = threading.Event()
    file = start_transcribing(api, fake, LINES, "uid-not-transcribed")
    meeting_id, other = add_meeting(api, file), add_meeting(api, task)
    fake_language_model.script = [NOTHING]
    assert status(api, meeting_id) == "transcribing"

    if cancelled:
        api.post(f"/api/v1/tasks/{file}/cancel")
    else:
        fake.script = [Fail()]
        fake.hold.set()

    assert organized(api, other)["status"] == "completed"
    assert status(api, meeting_id) == "transcription_failed"
    assert add_meeting(api, file) == meeting_id


def test_a_file_queued_to_be_translated_cannot_be_added_and_is_told_why(api, fake, fake_language_model):
    _, queued = two_files_ahead(api, fake, target_lang="en")

    response = api.post("/api/v1/meetings", json={"task_uuid": queued})

    assert (response.status_code, "翻譯" in response.json()["detail"]) == (409, True)


def test_deleting_the_file_of_a_waiting_meeting_leaves_nothing_to_organize(api, fake, fake_language_model):
    lines = ["先談預算。", "再談測試。"]
    tasks = [transcribe(api, fake, [(0.5, 2.0, 0, line)], f"uid-deleted-{n}") for n, line in enumerate(lines)]
    two_files_ahead(api, fake)
    first, second = (add_meeting(api, task) for task in tasks)
    fake_language_model.script = [NOTHING]

    assert api.delete(f"/api/v1/history/{tasks[0]}").status_code == 200
    fake.hold.set()

    assert organized(api, second)["status"] == "completed"
    assert api.get(f"/api/v1/meetings/{first}").status_code == 404
    assert order_asked(fake_language_model, lines) == [lines[1]]


@contextmanager
def app_opened_again():
    """關掉 app 再打開，照啟動時的先後。"""
    closed = run_mode.get()
    run_mode.close()
    closed.close(wait=True)
    schedule.stop()
    opened = recording_broadcasts(InProcessRunMode(concurrency=1))
    run_mode.use(opened)
    try:
        main.end_unfinished_tasks()
        main.resume_meetings()
        yield
    finally:
        opened.close(wait=True)


def test_meetings_go_on_by_themselves_after_the_app_is_closed_and_opened_again(api, fake, fake_language_model):
    tasks = [transcribe(api, fake, LINES, f"uid-closed-{n}") for n in range(2)]
    fake_language_model.hang()
    organizing, waiting = (add_meeting(api, task) for task in tasks)
    assert fake_language_model.waiting.wait(TIMEOUT)
    interrupted = add_meeting(api, start_transcribing(api, fake, LINES, "uid-closed-queued"))

    with app_opened_again():
        fake_language_model.script = [NOTHING] * 2
        fake_language_model.hold.set()
        assert [organized(api, meeting_id)["status"] for meeting_id in (organizing, waiting)] == ["completed"] * 2
        assert status(api, interrupted) == "transcription_failed"


def set_version(db_session, meeting_id: str, version: int, status: str) -> None:
    db_session.execute(update(MeetingMinutes).where(
        MeetingMinutes.meeting_id == uuid.UUID(meeting_id), MeetingMinutes.version == version).values(status=status))
    db_session.commit()


def test_versions_an_older_app_stopped_for_a_closed_language_model_go_on_unless_there_is_a_newer_one(
        api, fake, fake_language_model, db_session):
    lines = ["先談預算。", "再談測試。"]
    tasks = [transcribe(api, fake, [(0.5, 2.0, 0, line)], f"uid-older-{n}") for n, line in enumerate(lines)]
    fake_language_model.opened = False
    stopped, organized_since = (add_meeting(api, task) for task in tasks)
    cancel(api, organized_since)
    organize(api, organized_since)
    cancel(api, organized_since)
    set_version(db_session, stopped, 1, "language_model_not_open")
    set_version(db_session, organized_since, 1, "language_model_not_open")
    fake_language_model.script = [NOTHING]
    fake_language_model.opened = True

    with app_opened_again():
        assert organized(api, stopped)["status"] == "completed"
        transcribe(api, fake, LINES, "uid-older-next")
        assert status(api, organized_since) == "cancelled"
        assert order_asked(fake_language_model, lines) == [lines[0]]


def test_the_computer_stays_awake_while_a_meeting_is_organized(api, fake, fake_language_model, system_power):
    task = transcribe(api, fake, LINES)
    system_power.end_grace()
    fake_language_model.script = [NOTHING]
    fake_language_model.hang()
    meeting_id = add_meeting(api, task)
    assert fake_language_model.waiting.wait(TIMEOUT)
    assert system_power.awake

    fake_language_model.hold.set()
    organized(api, meeting_id)
    system_power.end_grace()
    assert not system_power.awake


@pytest.mark.usefixtures("google_key")
def test_a_meeting_goes_on_once_its_file_is_recovered_from_a_failed_batch(api, fake, fake_language_model):
    fake.model_capabilities = replace(fake.model_capabilities, supports_batch=True, remove_silence=False)
    fake.script = [LINES]
    fake.batch_polls = ["FAILED"]
    fake.poll_holds = [threading.Event()]
    batch = {"batch_id": "batch-recovered", **batch_request(api, ["weekly.wav"], source_lang="zh")}
    assert api.post("/api/v1/tasks/batches", json=batch).status_code == 200
    assert fake.polling.wait(TIMEOUT)
    [sent] = [batch for batch in current_tasks(api)["batches"] if batch["batch_id"] == "batch-recovered"]
    meeting_id = add_meeting(api, sent["files"][0]["task_uuid"])
    assert status(api, meeting_id) == "transcribing"
    fake.poll_holds[0].set()
    wait_until(lambda: status(api, meeting_id) == "transcription_failed")

    fake_language_model.script = [NOTHING]
    wait_until(lambda: api.post("/api/v1/batch/batch-recovered/recover", json={}).status_code == 200)

    assert organized(api, meeting_id)["status"] == "completed"
