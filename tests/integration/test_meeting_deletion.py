import threading
import uuid

from sqlalchemy import select, update

from app.core.config import get_settings
from app.database.models import Base, MeetingFile, MeetingMinutes, MinutesItem
from app.meetings import schedule
from app.runtime import run_mode
from tests.support.fake_provider import Fail
from tests.support.meeting_api import (
    add_meeting, correct, extraction, item, meeting, name, organized, quotes, rows_of, start_transcribing, summary,
    transcribe)
from tests.support.task_api import run_task, stored_segments, task_record, until_ended
from tests.support.waiting import TIMEOUT, wait_until

LINES = [
    (0.5, 2.0, 0, "那预算就八十万，不要再往上加了。"),
    (2.2, 3.0, 1, "好，八十万我这边可以。"),
    (3.2, 5.0, 0, "怡君你下周三以前，再请三家供应商报一次价。"),
]

MINUTES = [extraction(decisions=[item("預算定為 80 萬。", 1, 2)], action_items=[item("請供應商重新報價", 3, assignee="P2")]),
           summary(("預算定為 80 萬。", [1]))]


def what_is_deleted(api, path: str) -> dict:
    response = api.get(f"/api/v1/{path}/deletion")
    assert response.status_code == 200, response.text
    return response.json()


def test_what_deleting_a_meeting_deletes_is_told_first(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    correct(api, task, 0, text="那預算就七十萬。")
    correct(api, task, 1, text="")
    correct(api, task, 2, speaker="S1")
    correct(api, task, 2, speaker="S0")
    fake_language_model.script = list(MINUTES)
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)

    expected = {"retained_audio": 1, "transcripts": 1, "corrected_segments": 2, "minutes": True, "minutes_items": 0}
    assert what_is_deleted(api, f"meetings/{meeting_id}") == expected


def test_what_deleting_a_file_deletes_is_told_first_whether_it_is_a_meeting_or_not(
        api, fake, fake_language_model, monkeypatch):
    task = transcribe(api, fake, LINES)
    correct(api, task, 0, text="那預算就七十萬。")
    expected = {"retained_audio": 1, "transcripts": 1, "corrected_segments": 1, "minutes": False, "minutes_items": 0}
    assert what_is_deleted(api, f"history/{task}") == expected

    fake_language_model.script = list(MINUTES)
    organized(api, add_meeting(api, task))
    monkeypatch.setattr(get_settings(), "language_model_url", "")

    assert what_is_deleted(api, f"history/{task}") == {**expected, "minutes": True}
    assert api.get(f"/api/v1/history/{uuid.uuid4()}/deletion").status_code == 404


def test_while_a_file_is_transcribed_neither_asking_nor_deleting_goes_through(
        api, fake, fake_language_model, db_session):
    fake.hold = threading.Event()
    task = start_transcribing(api, fake, LINES, "uid-not-ended")
    meeting_id = add_meeting(api, task)
    before = rows_of(db_session, Base.metadata.tables)

    refused = [api.request(method, f"/api/v1/{path}") for method, path in (
        ("GET", f"history/{task}/deletion"), ("DELETE", f"history/{task}"),
        ("GET", f"meetings/{meeting_id}/deletion"), ("DELETE", f"meetings/{meeting_id}"),
        ("DELETE", f"meetings/{meeting_id}/audio"))]

    assert {(response.status_code, response.json()["detail"]) for response in refused} == {
        (409, "任務還沒結束，結束或取消之後才能刪除")}
    assert rows_of(db_session, Base.metadata.tables) == before
    fake.hold.set()
    until_ended(task)
    assert api.delete(f"/api/v1/meetings/{meeting_id}").status_code == 200


def test_deleting_a_meeting_leaves_nothing_of_it(api, fake, fake_language_model, db_session, data_dir):
    before = rows_of(db_session, Base.metadata.tables)
    task = transcribe(api, fake, LINES)
    correct(api, task, 0, text="那預算就七十萬。")
    name(api, task, "S0", "王小明")
    fake_language_model.script = list(MINUTES)
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)
    (data_dir / "audio_store" / f"{task}_mono16k.wav").touch()

    assert api.delete(f"/api/v1/meetings/{meeting_id}").status_code == 200

    assert rows_of(db_session, Base.metadata.tables) == before
    assert list((data_dir / "audio_store").iterdir()) == []
    assert api.get(f"/api/v1/meetings/{meeting_id}").status_code == 404
    assert api.get(f"/api/v1/history/{task}").status_code == 404


def test_deleting_only_the_recording_keeps_every_text_and_leaves_nothing_to_play(
        api, fake, fake_language_model, data_dir):
    task = transcribe(api, fake, LINES)
    correct(api, task, 0, text="那預算就七十萬。")
    fake_language_model.script = list(MINUTES)
    meeting_id = add_meeting(api, task)
    before = organized(api, meeting_id)
    assert before["files"] == [{"task_uuid": task, "audio_available": True}]
    (data_dir / "audio_store" / f"{task}_mono16k.wav").touch()

    response = api.delete(f"/api/v1/meetings/{meeting_id}/audio")

    after = {**before, "files": [{"task_uuid": task, "audio_available": False}]}
    assert (response.status_code, response.json()) == (200, after)
    assert meeting(api, meeting_id) == after
    assert list((data_dir / "audio_store").iterdir()) == []
    assert api.get(f"/api/v1/transcripts/{task}").json()["audio_available"] is False
    assert api.get(f"/api/v1/transcripts/{task}/audio").status_code == 404
    assert [segment["text"] for segment in stored_segments(api, task)] == ["那預算就七十萬。", LINES[1][3], LINES[2][3]]


def test_a_meeting_whose_recording_was_not_retained_works_all_the_same(
        api, fake, fake_language_model, db_session, data_dir, monkeypatch):
    monkeypatch.setattr(get_settings(), "retain_audio", False)
    before = rows_of(db_session, Base.metadata.tables)
    task = transcribe(api, fake, LINES)
    fake_language_model.script = list(MINUTES) * 2
    meeting_id = add_meeting(api, task)

    done = organized(api, meeting_id)

    assert (done["status"], done["files"]) == ("completed", [{"task_uuid": task, "audio_available": False}])
    assert what_is_deleted(api, f"meetings/{meeting_id}") == {
        "retained_audio": 0, "transcripts": 1, "corrected_segments": 0, "minutes": True, "minutes_items": 0}
    assert api.delete(f"/api/v1/meetings/{meeting_id}/audio").json() == done
    assert api.post(f"/api/v1/meetings/{meeting_id}/unmark").status_code == 200
    again = add_meeting(api, task)
    assert organized(api, again)["status"] == "completed"
    assert api.delete(f"/api/v1/meetings/{again}").status_code == 200
    assert rows_of(db_session, Base.metadata.tables) == before
    assert not (data_dir / "audio_store").exists()


def test_a_file_that_is_no_longer_a_meeting_keeps_its_text_and_its_recording(
        api, fake, fake_language_model, db_session):
    before = rows_of(db_session)
    task = transcribe(api, fake, LINES)
    correct(api, task, 0, text="那預算就七十萬。")
    fake_language_model.script = list(MINUTES)
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)

    assert api.post(f"/api/v1/meetings/{meeting_id}/unmark").status_code == 200

    assert rows_of(db_session) == before
    assert api.get(f"/api/v1/meetings/{meeting_id}").status_code == 404
    assert [segment["text"] for segment in stored_segments(api, task)] == ["那預算就七十萬。", LINES[1][3], LINES[2][3]]
    assert api.get(f"/api/v1/transcripts/{task}/audio").status_code == 200


def test_a_meeting_can_be_unmarked_while_it_is_organized_or_its_file_is_transcribed(
        api, fake, fake_language_model, db_session):
    before = rows_of(db_session)
    task = transcribe(api, fake, LINES, "uid-organizing")
    fake_language_model.hang()
    organizing = add_meeting(api, task)
    assert fake_language_model.waiting.wait(TIMEOUT)
    assert api.post(f"/api/v1/meetings/{organizing}/unmark").status_code == 200
    wait_until(lambda: fake_language_model.dropped == 1)
    fake_language_model.hold.set()

    fake.hold = threading.Event()
    task = start_transcribing(api, fake, LINES, "uid-transcribing")
    assert api.post(f"/api/v1/meetings/{add_meeting(api, task)}/unmark").status_code == 200
    fake.hold.set()

    assert until_ended(task)[-1]["status_code"] == "COMPLETED"
    assert rows_of(db_session) == before


FIRST = [
    (0.5, 2.0, 0, "先谈甲案的预算。"),
    (2.2, 3.0, 1, "甲案的预算我同意。"),
    (3.2, 5.0, 0, "甲案的合约请你看。"),
]
SECOND = [
    (0.5, 2.0, 0, "再谈乙案的人力。"),
    (2.2, 3.0, 1, "乙案的人力不够。"),
    (3.2, 5.0, 0, "乙案延到月底。"),
]

ABOUT_BOTH = [
    extraction(
        decisions=[item("甲案預算照舊。", 1), item("[P2]和[P3]都同意。", 2, 4, matter="[P2]的意見"), item("乙案延到月底。", 6)],
        action_items=[item("把合約看完", 3, 6, assignee="P2", due_text="[P1]回來以前"),
                      item("一起排人力", 3, 6, assignee="P1、P3")]),
    summary(("甲案預算照舊。", [1]), ("乙案延到月底。", [3])),
]


def in_one_meeting(api, fake_language_model, db_session, first: str, second: str) -> str:
    """還沒有 API 能把兩個檔案放進同一場會議（#451），第二個直接寫進資料庫。"""
    fake_language_model.opened = False
    meeting_id = add_meeting(api, first)
    db_session.add(MeetingFile(meeting_id=uuid.UUID(meeting_id), task_uuid=uuid.UUID(second), seq=1))
    db_session.commit()
    fake_language_model.opened = True
    return meeting_id


def meeting_of_two_files(api, fake, fake_language_model, db_session) -> tuple[str, str, str]:
    first, second = transcribe(api, fake, FIRST, "uid-first"), transcribe(api, fake, SECOND, "uid-second")
    return in_one_meeting(api, fake_language_model, db_session, first, second), first, second


def organize(api, meeting_id: str) -> None:
    response = api.post(f"/api/v1/meetings/{meeting_id}/organize")
    assert response.status_code == 200, response.text


def everything_stored(db_session) -> str:
    db_session.expire_all()
    return "\n".join(str(tuple(row)) for table in Base.metadata.sorted_tables
                     for row in db_session.execute(table.select()))


def test_deleting_one_of_two_files_deletes_only_what_rests_on_it_in_every_version(
        api, fake, fake_language_model, db_session, data_dir):
    before = everything_stored(db_session).count("甲案")
    meeting_id, first, second = meeting_of_two_files(api, fake, fake_language_model, db_session)
    name(api, first, "S1", "陳怡君")
    name(api, second, "S0", "王小明")
    for _ in range(2):
        fake_language_model.script = list(ABOUT_BOTH)
        organize(api, meeting_id)
        assert organized(api, meeting_id)["status"] == "completed"
    db_session.add_all(MinutesItem(minutes_id=minutes_id, seq=99, kind="decision", text="自己加的。", author="user")
                       for minutes_id in db_session.scalars(select(MeetingMinutes.id)))
    db_session.commit()
    expected = {"retained_audio": 1, "transcripts": 1, "corrected_segments": 0, "minutes": False, "minutes_items": 2}
    assert what_is_deleted(api, f"history/{first}") == expected

    assert api.delete(f"/api/v1/history/{first}").status_code == 200

    left = meeting(api, meeting_id)
    assert ([file["task_uuid"] for file in left["files"]], left["status"]) == ([second], "completed")
    assert [path.name for path in (data_dir / "audio_store").iterdir()] == [f"{second}.wav"]
    stored = everything_stored(db_session)
    assert (first in stored, stored.count("甲案")) == (False, before)
    name(api, second, "S0", "王大明")
    for version in (2, 1):
        minutes = meeting(api, meeting_id)["minutes"]
        both, only_second, added = minutes["decisions"]
        assert (both["text"], both["matter"]) == ("陳怡君和王大明都同意。", "陳怡君的意見")
        assert quotes(both) == [("王大明", "再谈乙案的人力。")]
        assert quotes(only_second) == [("王大明", "乙案延到月底。")]
        assert (added["text"], added["citations"]) == ("自己加的。", [])
        alone, together = minutes["action_items"]
        assert (alone["assignee"], alone["text"], alone["due"]) == ("陳怡君", "把合約看完", "S0回來以前")
        assert quotes(alone) == [("王大明", "乙案延到月底。")]
        assert together["assignee"] == "S0、王大明"
        assert [sentence["text"] for sentence in minutes["summary"]] == ["乙案延到月底。"]
        db_session.execute(update(MeetingMinutes).where(MeetingMinutes.version == version).values(status="failed"))
        db_session.commit()


def being_organized(api, fake_language_model, meeting_id: str) -> None:
    fake_language_model.hang()
    organize(api, meeting_id)
    assert fake_language_model.waiting.wait(TIMEOUT)


ONLY_SECOND = [extraction(decisions=[item("乙案延到月底。", 3)]), summary()]


def organized_from_the_second_file(api, fake_language_model, meeting_id: str) -> None:
    done = organized(api, meeting_id)
    assert (done["status"], [entry["text"] for entry in done["minutes"]["decisions"]]) == (
        "completed", ["乙案延到月底。"])
    asked = [messages[-1].content for messages in fake_language_model.asked]
    assert ["甲案" in question for question in asked] == [True, False, False]


def test_deleting_one_of_two_files_while_they_are_organized_starts_over_with_the_other(
        api, fake, fake_language_model, db_session, monkeypatch):
    monkeypatch.setattr(schedule, "CHECK_SECONDS", 0.05)
    meeting_id, first, _ = meeting_of_two_files(api, fake, fake_language_model, db_session)
    being_organized(api, fake_language_model, meeting_id)

    assert api.delete(f"/api/v1/history/{first}").status_code == 200

    wait_until(lambda: fake_language_model.dropped == 1)
    fake_language_model.script = list(ONLY_SECOND)
    fake_language_model.hold.set()
    organized_from_the_second_file(api, fake_language_model, meeting_id)


def test_it_starts_over_although_the_first_round_ended_just_before_it_was_told_to_stop(
        api, fake, fake_language_model, db_session, monkeypatch):
    monkeypatch.setattr(schedule, "CHECK_SECONDS", 0.05)
    meeting_id, first, _ = meeting_of_two_files(api, fake, fake_language_model, db_session)
    being_organized(api, fake_language_model, meeting_id)
    mode = run_mode.get()
    stop = mode.request_cancel

    def told_too_late(minutes_id: str) -> None:
        fake_language_model.script = [ABOUT_BOTH[0], *ONLY_SECOND]
        fake_language_model.hold.set()
        until_ended("minutes")
        stop(minutes_id)

    monkeypatch.setattr(mode, "request_cancel", told_too_late)

    assert api.delete(f"/api/v1/history/{first}").status_code == 200

    organized_from_the_second_file(api, fake_language_model, meeting_id)


def test_deleting_the_file_that_was_not_transcribed_lets_the_meeting_go_on_at_once(
        api, fake, fake_language_model, db_session, monkeypatch):
    monkeypatch.setattr(schedule, "CHECK_SECONDS", 3600)
    transcribed = transcribe(api, fake, SECOND, "uid-transcribed")
    fake.script = [Fail()]
    failed = run_task(api, "uid-failed")[-1]["task_uuid"]
    meeting_id = in_one_meeting(api, fake_language_model, db_session, transcribed, failed)
    organize(api, meeting_id)
    assert meeting(api, meeting_id)["status"] == "transcription_failed"
    fake_language_model.script = list(ONLY_SECOND)

    assert api.delete(f"/api/v1/history/{failed}").status_code == 200

    assert organized(api, meeting_id)["status"] == "completed"


def test_only_the_recordings_are_not_deleted_while_a_batch_still_has_one_of_the_files(
        api, fake, fake_language_model, db_session, data_dir):
    meeting_id, first, second = meeting_of_two_files(api, fake, fake_language_model, db_session)
    in_a_batch = task_record(db_session, second)
    in_a_batch.status, in_a_batch.is_batch = "PROCESSING", True
    db_session.commit()

    refused = api.delete(f"/api/v1/meetings/{meeting_id}/audio")

    assert (refused.status_code, refused.json()["detail"]) == (409, "任務還沒結束，結束或取消之後才能刪除")
    assert {path.stem for path in (data_dir / "audio_store").iterdir()} == {first, second}
