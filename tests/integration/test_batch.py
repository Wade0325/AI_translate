import json
import re
import threading
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.batch import NOT_SUBMITTED
from app.api.transcription import SUBMISSION_FAILED_TEXT, TASK_GONE
from app.core.default_prompt import build_prompt
from app.core.error_codes import ErrorCode
from app.core.task_status import TaskStatus
from app.core.version import APP_VERSION
from app.repositories.correction_repository import Correction, CorrectionField, CorrectionRepository
from app.exceptions import TransientError
from app.runtime import run_mode
from app.tasks import batch_core
from tests.support.db_faults import (
    NOT_NULL,
    assert_logged_without,
    rejected_row,
    result_unwritable,
    writes_fail,
)
from tests.support.fake_provider import FAKE_MODEL, Fail, Restart
from tests.support.older_batches import (
    SPANS,
    OlderFile,
    finished_by_previous_release,
    sent_between_115_and_116,
    sent_by_previous_release,
    start_this_version,
    unreadable_older_batch,
)
from tests.support.synthetic_audio import VOICED, synthetic_audio
from tests.support.task_api import (
    batch_request,
    download,
    ends,
    flat_times,
    last_heard,
    leftovers,
    listed,
    listed_batch_ids,
    ping,
    receive,
    receive_until,
    recover,
    run_batch,
    shown,
    stored_segments,
    submit_batch,
    task_record,
    upload,
)
from tests.support.waiting import TIMEOUT, wait_until

LINES = [(0.2, 1.5, 0, "おはよう。"), (3.0, 3.6, 1, "こんにちは。"), (5.5, 6.2, 0, "またね。")]
RESTORED = [0.2, 1.5, 5.4, 6.0, 10.3, 11.0]

NAMES = ["batch-a.wav", "batch-b.wav", "batch-c.wav"]


pytestmark = pytest.mark.usefixtures("google_key")


@pytest.fixture
def batch_fake(fake):
    fake.model_capabilities = replace(fake.model_capabilities, supports_batch=True)
    return fake


@pytest.fixture
def quick_polls(monkeypatch):
    monkeypatch.setattr(batch_core, "FIRST_POLL_SECONDS", 0.01)


@pytest.fixture
def no_google_key(db_session):
    from sqlalchemy import func

    from app.database.models import ModelConfiguration

    rows = db_session.query(ModelConfiguration).filter(
        func.lower(ModelConfiguration.provider) == "google").all()
    saved = [(row, row.api_keys) for row in rows]
    for row in rows:
        row.api_keys = "[]"
    db_session.commit()
    yield
    for row, keys in saved:
        row.api_keys = keys
    db_session.commit()


def of_file(messages: list[dict], file_uid: str) -> list[dict]:
    return [m for m in messages if m.get("file_uid") == file_uid]


def codes(messages: list[dict]) -> list[str]:
    return [m["status_code"] for m in messages]


def transcribe_single(api: TestClient, file_uid: str, name: str) -> list[dict]:
    filename = upload(api, name)
    with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws:
        ws.send_json({"filename": filename, "original_filename": name, "provider": "fake",
                      "model": FAKE_MODEL, "source_lang": "ja"})
        return receive_until(ws, TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)


def record(api: TestClient, task_uuid: str) -> dict:
    return api.get(f"/api/v1/history/{task_uuid}").json()


def test_each_of_three_files_has_segments_pricing_and_broadcasts(api, in_process_run_mode, batch_fake):
    batch_fake.model_capabilities = replace(batch_fake.model_capabilities, pricing="per_token")
    batch_fake.usage = (200_000, 40_000)
    batch_fake.script = [[(0.2, 1.5, 0, "一つ目。")], [(0.2, 1.5, 1, "二つ目。")],
                         [(0.2, 1.5, 0, "三つ目。")]]

    messages = run_batch(api, in_process_run_mode, "batch-three", NAMES)

    for name, text in zip(NAMES, ["一つ目。", "二つ目。", "三つ目。"], strict=True):
        own = of_file(messages, name)
        assert codes(own)[-1] == TaskStatus.COMPLETED
        assert set(codes(own)[:-1]) == {TaskStatus.PROCESSING}
        task_uuid = own[-1]["task_uuid"]
        assert {m["task_uuid"] for m in own} == {task_uuid}
        assert own[-1]["result"]["cost"] == pytest.approx(0.15)
        assert text in own[-1]["result"]["transcripts"]["srt"]
        assert [s["text"] for s in stored_segments(api, task_uuid)] == [text]
        saved = record(api, task_uuid)
        assert saved["status"] == TaskStatus.COMPLETED
        assert saved["is_batch"] is True
        assert (saved["total_tokens"], saved["cost"]) == (240_000, pytest.approx(0.15))
        assert saved["service_tier_used"] == "batch"
        assert saved["audio_duration_seconds"] == pytest.approx(12.0, abs=0.1)
    assert codes(messages)[-1] == TaskStatus.BATCH_COMPLETED


def test_status_says_only_what_each_step_is_doing(
        api, in_process_run_mode, batch_fake, quick_polls, app_log):
    batch_fake.script = [[(0.2, 1.5, 0, "一つ目。")], [(0.2, 1.5, 1, "二つ目。")]]
    batch_fake.batch_polls = ["RUNNING"]

    messages = run_batch(api, in_process_run_mode, "batch-statuses", NAMES[:2])

    assert [m["status_text"] for m in messages if not m.get("file_uid")] == [
        "準備中", "等待批次結果", "假供應商 處理中", "整理結果中", "完成"]
    for number, name in enumerate(NAMES[:2], start=1):
        assert [m["status_text"] for m in of_file(messages, name)] == [
            "準備中", f"上傳到 假供應商 中 {number}/2", f"整理結果中 {number}/2", "整理結果中", "計算費用中", "完成"]
    log = "\n".join(app_log)
    assert re.search(r"^批次已送出: fake-batches/1（2 個檔案）$", log, re.MULTILINE)
    assert re.search(r"^批次 batch-statuses 還在處理，已等待 \d+ 秒，狀態: JOB_STATE_RUNNING$", log, re.MULTILINE)
    assert re.search(r"^批次 batch-statuses: 2/2 個檔案完成，耗時 \d+\.\d 秒$", log, re.MULTILINE)


def test_a_file_ends_like_a_single_file_task(api, in_process_run_mode, batch_fake):
    batch_fake.model_capabilities = replace(batch_fake.model_capabilities, pricing="per_token")
    batch_fake.usage = (200_000, 40_000)
    batch_fake.script = [list(LINES), list(LINES)]

    single = transcribe_single(api, "uid-like-single", "like-single.wav")[-1]
    batched = of_file(run_batch(api, in_process_run_mode, "batch-like-single", ["batched.wav"]),
                      "batched.wav")[-1]

    assert codes([single, batched]) == [TaskStatus.COMPLETED] * 2
    segments = stored_segments(api, batched["task_uuid"])
    assert segments == stored_segments(api, single["task_uuid"])
    assert flat_times(segments) == pytest.approx(RESTORED)
    for fmt in ("srt", "vtt", "lrc", "txt"):
        content = download(api, batched["task_uuid"], fmt)
        assert content == download(api, single["task_uuid"], fmt)
        assert content == batched["result"]["transcripts"][fmt]
    assert (single["result"]["cost"], batched["result"]["cost"]) == (
        pytest.approx(0.30), pytest.approx(0.15))
    assert (single["result"]["speaker_count"], batched["result"]["speaker_count"]) == (2, 2)


def test_a_file_that_stopped_early_is_recorded_like_a_single_file_task(
        api, in_process_run_mode, batch_fake, monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "tail_loss_min_seconds", 2.0)
    batch_fake.script = [[(0.2, 1.5, 0, "おはよう。")], list(LINES)]
    names = ["stopped-early.wav", "to-the-end.wav"]

    messages = run_batch(api, in_process_run_mode, "batch-tail-loss", names)

    stopped, whole = ends(messages, names)
    assert codes([stopped, whole]) == [TaskStatus.COMPLETED] * 2
    assert stopped["result"]["tail_loss_from_seconds"] == pytest.approx(1.5)
    assert whole["result"]["tail_loss_from_seconds"] is None
    assert record(api, stopped["task_uuid"])["tail_loss_from_seconds"] == pytest.approx(1.5)
    assert record(api, whole["task_uuid"])["tail_loss_from_seconds"] is None
    again = api.post("/api/v1/batch/batch-tail-loss/recover", json={}).json()
    assert [f["result"] for f in again["files"]] == [stopped["result"], whole["result"]]


def test_results_recovered_after_a_correction_are_the_corrected_version(
        api, in_process_run_mode, batch_fake, db_session):
    batch_fake.script = [list(LINES)]
    names = ["corrected-later.wav"]
    (end,) = ends(run_batch(api, in_process_run_mode, "batch-corrected", names), names)
    first, second, _ = stored_segments(api, end["task_uuid"])
    CorrectionRepository.record_operation(db_session, end["task_uuid"], [
        Correction(first["seg_key"], CorrectionField.TEXT, "おはようございます。"),
        Correction(second["seg_key"], CorrectionField.TEXT, ""),
    ])

    (again,) = api.post("/api/v1/batch/batch-corrected/recover", json={}).json()["files"]
    transcripts = again["result"]["transcripts"]
    assert transcripts["txt"] == "おはようございます。\nまたね。"
    assert transcripts == {fmt: download(api, end["task_uuid"], fmt) for fmt in ("lrc", "srt", "vtt", "txt")}


def test_silence_after_the_last_segment_is_not_tail_loss_even_when_it_is_not_cut(
        api, in_process_run_mode, batch_fake, monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "tail_loss_min_seconds", 2.0)
    batch_fake.script = [[(0.2, 15.0, 0, "前半。"), (15.2, 30.0, 1, "後半。")]]

    end = of_file(run_batch(api, in_process_run_mode, "batch-tail-silence", ["long-talk.wav"],
                            voiced=[(0.0, 30.0)], length=33.0), "long-talk.wav")[-1]

    assert batch_fake.durations == [pytest.approx(33.0, abs=0.01)]
    assert end["status_code"] == TaskStatus.COMPLETED
    assert end["result"]["tail_loss_from_seconds"] is None


def test_a_batch_sent_before_silences_were_stored_still_skips_the_cut_silences(
        api, in_process_run_mode, batch_fake, db_session, monkeypatch):
    from app.core.config import get_settings
    from app.database.models import BatchFile
    monkeypatch.setattr(get_settings(), "tail_loss_min_seconds", 2.0)
    batch_fake.script = [[(0.2, 1.5, 0, "おはよう。"), (3.0, 4.6, 1, "またね。")]]
    batch_fake.batch_polls = [Restart()]
    submit_batch(api, in_process_run_mode, "batch-tail-older", ["older.wav"],
                 voiced=[(0.0, 2.0), (5.0, 7.0)], length=17.0)
    db_session.query(BatchFile).filter_by(batch_id="batch-tail-older").update({"silences_json": None})
    db_session.commit()

    end = of_file(recover(api, "batch-tail-older"), "older.wav")[-1]
    in_process_run_mode.close(wait=True)  # 等復原整個跑完再查 API

    assert end["status_code"] == TaskStatus.COMPLETED
    assert flat_times(stored_segments(api, end["task_uuid"]))[-1] == pytest.approx(7.0)
    assert end["result"]["tail_loss_from_seconds"] is None


SPEAKER_COUNT_NAMES = ["labelled.wav", "unlabelled.wav"]
SPEAKER_COUNT_REQUEST = {"speaker_count": 3,
                         "fields_per_file": {"unlabelled.wav": {"speaker_count": 1}}}
TWO_SPEAKERS_EACH = [[(0.2, 1.5, 0, "一つ目。"), (2.3, 3.6, 1, "はい。")],
                     [(0.2, 1.5, 0, "二つ目。"), (2.3, 3.6, 1, "うん。")]]


def test_each_file_follows_its_own_speaker_count(api, in_process_run_mode, batch_fake, db_session):
    from app.repositories.transcription_log_repository import TranscriptionLogRepository

    batch_fake.script = [list(script) for script in TWO_SPEAKERS_EACH]

    messages = run_batch(api, in_process_run_mode, "batch-speaker-count", SPEAKER_COUNT_NAMES,
                         **SPEAKER_COUNT_REQUEST)

    labelled, unlabelled = ends(messages, SPEAKER_COUNT_NAMES)
    db_session.expire_all()
    records = [TranscriptionLogRepository().get(db_session, end["task_uuid"]) for end in (labelled, unlabelled)]
    assert [(r.speaker_count, r.multi_speaker) for r in records] == [("3", None), ("1", None)]
    assert batch_fake.prompts == [build_prompt(source_lang="ja", speaker_count=3),
                                  build_prompt(source_lang="ja", speaker_count=1)]
    assert download(api, labelled["task_uuid"], "txt") == "[S0] 一つ目。\n[S1] はい。"
    assert download(api, unlabelled["task_uuid"], "txt") == "二つ目。\nうん。"
    for end in (labelled, unlabelled):
        for fmt in ("srt", "vtt", "lrc", "txt"):
            assert end["result"]["transcripts"][fmt] == download(api, end["task_uuid"], fmt)
    assert [s["speaker"] for s in stored_segments(api, unlabelled["task_uuid"])] == ["S0", "S1"]
    assert [(end["result"]["speaker_count"], end["result"]["selected_speaker_count"])
            for end in (labelled, unlabelled)] == [(2, 3), (1, 1)]


def test_batch_without_a_count_is_auto(api, in_process_run_mode, batch_fake, db_session):
    from app.repositories.transcription_log_repository import TranscriptionLogRepository

    batch_fake.script = [list(TWO_SPEAKERS_EACH[0])]

    end = of_file(run_batch(api, in_process_run_mode, "batch-speaker-auto", ["auto.wav"]), "auto.wav")[-1]

    db_session.expire_all()
    assert TranscriptionLogRepository().get(db_session, end["task_uuid"]).speaker_count == "auto"
    assert batch_fake.prompts == [build_prompt(source_lang="ja", speaker_count="auto")]
    assert end["result"]["transcripts"]["txt"] == "[S0] 一つ目。\n[S1] はい。"


def test_files_finished_from_recovery_keep_their_speaker_count(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(script) for script in TWO_SPEAKERS_EACH]
    batch_fake.batch_polls = [Restart()]
    submit_batch(api, in_process_run_mode, "batch-speaker-count-restarted", SPEAKER_COUNT_NAMES,
                 **SPEAKER_COUNT_REQUEST)

    recovered = ends(recover(api, "batch-speaker-count-restarted"), SPEAKER_COUNT_NAMES)
    in_process_run_mode.close(wait=True)

    assert [end["result"]["transcripts"]["txt"] for end in recovered] == [
        "[S0] 一つ目。\n[S1] はい。", "二つ目。\nうん。"]
    assert [download(api, end["task_uuid"], "txt") for end in recovered] == [
        "[S0] 一つ目。\n[S1] はい。", "二つ目。\nうん。"]
    assert [end["result"]["selected_speaker_count"] for end in recovered] == [3, 1]


def test_a_failed_file_does_not_stop_the_others(api, in_process_run_mode, batch_fake):
    batch_fake.script = [[(0.2, 1.5, 0, "一つ目。")], Fail("音檔無法解碼"), [(0.2, 1.5, 0, "三つ目。")]]

    messages = run_batch(api, in_process_run_mode, "batch-partial", NAMES)

    first, failed, third = ends(messages, NAMES)
    assert codes([first, failed, third]) == [
        TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.COMPLETED]
    assert "音檔無法解碼" in failed["status_text"]
    saved = record(api, failed["task_uuid"])
    assert saved["status"] == TaskStatus.FAILED
    assert "音檔無法解碼" in saved["error_message"]
    assert stored_segments(api, failed["task_uuid"]) == []
    assert [s["text"] for s in stored_segments(api, third["task_uuid"])] == ["三つ目。"]
    assert shown(api, "batch-partial") == ("COMPLETED", None, False)


def test_a_failed_file_is_still_billed_at_the_batch_discount(api, in_process_run_mode, batch_fake):
    batch_fake.model_capabilities = replace(batch_fake.model_capabilities, pricing="per_token")
    batch_fake.usage = (200_000, 40_000)
    batch_fake.script = [Fail("回應被阻擋")]

    [failed] = ends(run_batch(api, in_process_run_mode, "batch-failed-billed", ["billed.wav"]),
                    ["billed.wav"])

    assert failed["status_code"] == TaskStatus.FAILED
    saved = record(api, failed["task_uuid"])
    assert saved["status"] == TaskStatus.FAILED
    assert (saved["total_tokens"], saved["cost"]) == (240_000, pytest.approx(0.15))
    assert saved["service_tier_used"] == "batch"


@pytest.mark.parametrize("entry", ["run", "recovery"])
def test_a_result_that_cannot_be_placed_on_the_original_audio_is_still_billed(
        api, in_process_run_mode, batch_fake, entry):
    batch_fake.model_capabilities = replace(batch_fake.model_capabilities, pricing="per_token")
    batch_fake.usage = (200_000, 40_000)
    batch_fake.script = [[("0:00.2", 1.5, 0, "おはよう。")], list(LINES)]
    batch_id = f"batch-unplaced-{entry}"
    if entry == "run":
        messages = run_batch(api, in_process_run_mode, batch_id, NAMES[:2])
    else:
        batch_fake.batch_polls = [Restart()]
        submit_batch(api, in_process_run_mode, batch_id, NAMES[:2])
        messages = recover(api, batch_id)

    unplaced, other = ends(messages, NAMES[:2])
    assert codes([unplaced, other]) == [TaskStatus.FAILED, TaskStatus.COMPLETED]
    saved = record(api, unplaced["task_uuid"])
    assert saved["status"] == TaskStatus.FAILED
    assert "結果放不回原音檔的時間軸" in saved["error_message"]
    assert (saved["total_tokens"], saved["cost"]) == (240_000, pytest.approx(0.15))
    assert saved["service_tier_used"] == "batch"
    assert saved["audio_duration_seconds"] == pytest.approx(12.0, abs=0.1)


def test_records_store_the_listed_provider_name(api, in_process_run_mode, batch_fake, db_session):
    from app.repositories.transcription_log_repository import TranscriptionLogRepository

    batch_fake.script = [list(LINES)]
    end = of_file(run_batch(api, in_process_run_mode, "batch-spelling", ["spelling.wav"],
                            provider="FAKE"), "spelling.wav")[-1]

    db_session.expire_all()
    assert TranscriptionLogRepository().get(db_session, end["task_uuid"]).provider == "fake"


def test_each_file_sends_the_saved_template_and_its_supplement(
        api, in_process_run_mode, batch_fake, saved_prompt_template):
    saved_prompt_template("fake", '請轉錄{source_lang}音檔，每一行寫成 {"speaker": "S0", "text": "…"}')
    batch_fake.script = [list(LINES), list(LINES), list(LINES)]
    own_prompt = "這一檔有兩位說話者，分別標成 {A} 與 {B}"

    run_batch(api, in_process_run_mode, "batch-prompts", ["prompt-a.wav", "prompt-b.wav"],
              fields_per_file={"prompt-b.wav": {"prompt": own_prompt}},
              prompt="人名照寫：佐藤", source_lang="ja-JP")
    run_batch(api, in_process_run_mode, "batch-template-alone", ["prompt-c.wav"],
              source_lang="ja-JP")

    template = '請轉錄日文音檔，每一行寫成 {"speaker": "S0", "text": "…"}'
    assert batch_fake.prompts == [
        template + "\n\n人名照寫：佐藤", template + "\n\n" + own_prompt, template]


def test_supplement_is_sent_after_the_built_in_template(api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]

    run_batch(api, in_process_run_mode, "batch-built-in-template", ["prompt-d.wav"],
              fields_per_file={"prompt-d.wav": {"prompt": "說話者是兩位主持人"}},
              source_lang="ja-JP")

    assert batch_fake.prompts == [build_prompt(source_lang="ja-JP") + "\n\n說話者是兩位主持人"]


def test_each_file_records_its_environment_and_the_prompt_it_was_sent(
        api, in_process_run_mode, batch_fake, db_session):
    batch_fake.script = [list(LINES), list(LINES)]
    names = ["environment-a.wav", "environment-b.wav"]

    messages = run_batch(api, in_process_run_mode, "batch-environment", names,
                         fields_per_file={"environment-b.wav": {"prompt": "人名照寫：佐藤"}})

    records = [task_record(db_session, end["task_uuid"]) for end in ends(messages, names)]
    assert [r.sent_prompt for r in records] == batch_fake.prompts
    assert batch_fake.prompts[1].endswith("\n\n人名照寫：佐藤")
    assert [r.user_supplied_text_attached for r in records] == [False, False]
    for r in records:
        environment = json.loads(r.transcription_environment)
        assert (environment["app_version"], environment["provider"], environment["model"]) == (
            APP_VERSION, "fake", FAKE_MODEL)


def test_files_finished_from_recovery_keep_their_environment_and_add_the_model_version(
        api, in_process_run_mode, batch_fake, db_session):
    batch_fake.script = [list(LINES)]
    batch_fake.model_version = "fake-model-002"
    batch_fake.batch_polls = [Restart()]
    name = "environment-restarted.wav"
    submitted = submit_batch(api, in_process_run_mode, "batch-environment-restarted", [name])
    task_uuid = of_file(submitted, name)[-1]["task_uuid"]
    started = json.loads(task_record(db_session, task_uuid).transcription_environment)

    [end] = ends(recover(api, "batch-environment-restarted"), [name])
    in_process_run_mode.close(wait=True)

    assert end["task_uuid"] == task_uuid
    record = task_record(db_session, task_uuid)
    assert json.loads(record.transcription_environment) == {
        **started, "model_versions": ["fake-model-002"]}
    assert record.sent_prompt == batch_fake.prompts[0]


@pytest.mark.parametrize("started, hours", [(True, 1), (False, 2)], ids=["started-recorded", "older-version"])
def test_the_processing_time_of_a_file_finished_from_recovery_starts_when_it_did(
        api, in_process_run_mode, batch_fake, db_session, started, hours):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_polls = [Restart()]
    name = f"started-{started}.wav"
    submitted = submit_batch(api, in_process_run_mode, f"batch-started-{started}", [name])
    task_uuid = of_file(submitted, name)[-1]["task_uuid"]
    now = datetime.now()
    record = task_record(db_session, task_uuid)
    record.request_timestamp = now - timedelta(hours=2)
    record.started_at = now - timedelta(hours=1) if started else None
    db_session.commit()

    recover(api, f"batch-started-{started}")
    in_process_run_mode.close(wait=True)

    assert task_record(db_session, task_uuid).processing_time_seconds == pytest.approx(hours * 3600, abs=60)


MOSTLY_VOICED = [(0.0, 10.0), (11.5, 21.5)]


@pytest.mark.parametrize("voiced, remove_silence, sent, times", [
    (VOICED, True, 7.2, RESTORED),
    (MOSTLY_VOICED, True, 21.5, [0.2, 1.5, 3.0, 3.6, 5.5, 6.2]),
    (VOICED, False, 12.0, [0.2, 1.5, 3.0, 3.6, 5.5, 6.2]),
], ids=["mostly-silent", "mostly-speech", "model-keeps-silences"])
def test_files_are_sent_through_their_speech_view(
        api, in_process_run_mode, batch_fake, data_dir, voiced, remove_silence, sent, times):
    batch_fake.model_capabilities = replace(
        batch_fake.model_capabilities, remove_silence=remove_silence)
    batch_fake.script = [list(LINES)]

    batch_id = f"batch-speech-view-{sent}"
    end = of_file(run_batch(api, in_process_run_mode, batch_id, ["view.wav"], voiced=voiced),
                  "view.wav")[-1]

    assert batch_fake.durations == [pytest.approx(sent, abs=0.01)]
    assert flat_times(stored_segments(api, end["task_uuid"])) == pytest.approx(times)
    assert leftovers(data_dir) == []


def test_every_file_fails_when_the_provider_cannot_be_opened(
        api, in_process_run_mode, batch_fake, data_dir):
    batch_fake.open_error = ValueError("API 金鑰無效")

    messages = run_batch(api, in_process_run_mode, "batch-bad-key", NAMES[:2])

    for end in ends(messages, NAMES[:2]):
        assert end["status_code"] == TaskStatus.FAILED
        assert "API 金鑰無效" in end["status_text"]
        saved = record(api, end["task_uuid"])
        assert saved["status"] == TaskStatus.FAILED
        assert "API 金鑰無效" in saved["error_message"]
    assert batch_fake.calls == []
    assert leftovers(data_dir) == []


def test_a_file_that_cannot_be_uploaded_fails_alone(api, in_process_run_mode, batch_fake):
    batch_fake.upload_errors = [None, RuntimeError("讀不到檔案")]
    batch_fake.script = [[(0.2, 1.5, 0, "一つ目。")], [(0.2, 1.5, 0, "三つ目。")]]

    messages = run_batch(api, in_process_run_mode, "batch-upload-fails", NAMES)

    first, failed, third = ends(messages, NAMES)
    assert codes([first, failed, third]) == [
        TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.COMPLETED]
    assert "檔案上傳失敗: 讀不到檔案" in record(api, failed["task_uuid"])["error_message"]
    assert len(batch_fake.prompts) == 2
    assert [s["text"] for s in stored_segments(api, third["task_uuid"])] == ["三つ目。"]


def test_a_file_whose_upload_is_gone_fails_alone(api, in_process_run_mode, batch_fake):
    batch_fake.script = [[(0.2, 1.5, 0, "一つ目。")], [(0.2, 1.5, 0, "三つ目。")]]

    messages = run_batch(api, in_process_run_mode, "batch-upload-gone", NAMES,
                         fields_per_file={NAMES[1]: {"filename": "swept-away.wav"}})

    first, gone, third = ends(messages, NAMES)
    assert codes([first, gone, third]) == [
        TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.COMPLETED]
    assert "找不到上傳的檔案" in gone["status_text"]
    assert len(batch_fake.prompts) == 2
    assert [s["text"] for s in stored_segments(api, third["task_uuid"])] == ["三つ目。"]


def test_a_batch_whose_uploads_are_all_gone_is_not_sent(api, batch_fake):
    names = NAMES[:2]
    with api.websocket_connect("/api/v1/batch/ws/batch-all-gone") as ws:
        ws.send_json({
            "files": [{"filename": f"swept-{name}", "original_filename": name, "file_uid": name}
                      for name in names],
            "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja"})
        messages = [receive(ws) for _ in names]

    assert [(m["file_uid"], m["status_code"]) for m in messages] == [
        (name, TaskStatus.FAILED) for name in names]
    assert all("找不到上傳的檔案" in m["status_text"] for m in messages)
    assert "batch-all-gone" not in listed_batch_ids(api)
    assert batch_fake.opened == 0


def test_every_file_fails_when_the_batch_cannot_be_submitted(api, in_process_run_mode, batch_fake):
    batch_fake.submit_errors = [RuntimeError("請求太大")]

    messages = run_batch(api, in_process_run_mode, "batch-not-submitted", NAMES[:2])

    for end in ends(messages, NAMES[:2]):
        assert end["status_code"] == TaskStatus.FAILED
        assert "送出批次失敗: 請求太大" in record(api, end["task_uuid"])["error_message"]
    assert TaskStatus.BATCH_SUBMITTED not in codes(messages)


def test_a_file_without_a_result_fails_instead_of_staying_in_progress(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES), list(LINES)]
    batch_fake.missing_results = 1

    messages = run_batch(api, in_process_run_mode, "batch-missing-result", NAMES[:2])

    first, missing = ends(messages, NAMES[:2])
    assert codes([first, missing]) == [TaskStatus.COMPLETED, TaskStatus.FAILED]
    assert "沒有回傳這個檔案的結果" in record(api, missing["task_uuid"])["error_message"]


def test_database_errors_are_not_passed_on(api, in_process_run_mode, batch_fake, app_log):
    batch_fake.script = [list(LINES)]
    run_batch(api, in_process_run_mode, "batch-twice", ["twice-a.wav"])

    messages = run_batch(api, in_process_run_mode, "batch-twice", ["twice-b.wav"])

    end = of_file(messages, "twice-b.wav")[-1]
    assert end["status_code"] == TaskStatus.FAILED
    assert (end["error_code"], end["error_message"]) == (ErrorCode.DATABASE, None)
    assert "資料庫出錯了" in messages[-1]["status_text"]
    assert not any("INSERT" in m["status_text"] for m in messages)
    assert not any("INSERT INTO" in entry for entry in app_log)


@pytest.mark.parametrize("entry", ["run", "recovery"])
def test_a_file_whose_result_cannot_be_stored_fails_alone_without_passing_on_the_row(
        api, in_process_run_mode, batch_fake, test_engine, app_log, entry):
    secret = "来期の人事はまだ内密に。"
    batch_id = f"batch-secret-row-{entry}"
    batch_fake.script = [list(LINES), [(0.2, 1.5, 0, secret)], list(LINES)]
    if entry == "recovery":
        batch_fake.batch_polls = [Restart()]
        submit_batch(api, in_process_run_mode, batch_id, NAMES)
    row = rejected_row("transcript_segments", f"1, 0f5c, 0-0, 0, 0.2, 1.5, S0, {secret}")
    with writes_fail(test_engine, "transcript_segments", "INSERT", row,
                     when="NEW.text LIKE '%内密%'"):
        messages = (run_batch(api, in_process_run_mode, batch_id, NAMES) if entry == "run"
                    else recover(api, batch_id))
        wait_until(lambda: not listed(api, batch_id)["is_alive"])

    first, failed, third = ends(messages, NAMES)
    assert codes([first, failed, third]) == [
        TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.COMPLETED]
    assert (failed["error_code"], failed["error_message"]) == (ErrorCode.DATABASE, None)
    saved = record(api, failed["task_uuid"])
    assert (saved["error_code"], saved["error_message"]) == (ErrorCode.DATABASE, None)
    for text in [m["status_text"] for m in messages]:
        for leaked in (secret, NOT_NULL, "INSERT"):
            assert leaked not in text
    assert_logged_without(app_log, secret)

    assert shown(api, batch_id) == (("FAILED", None, True) if entry == "run" else ("POLLING", False, True))
    [again] = ends(recover(api, batch_id), NAMES[1:2])
    assert again["result"]["transcripts"]["txt"] == secret
    assert shown(api, batch_id) == ("COMPLETED", None, False)


@pytest.mark.parametrize("entry", ["run", "recovery"])
def test_a_batch_that_cannot_be_recorded_as_completed_keeps_its_files_without_passing_on_the_row(
        api, in_process_run_mode, batch_fake, test_engine, app_log, entry):
    filename, secret = "社長との面談_極秘.wav", "来期の人事はまだ内密に。"
    batch_id = f"batch-end-unrecorded-{entry}"
    batch_fake.script = [list(LINES), list(LINES)]
    if entry == "recovery":
        batch_fake.batch_polls = [Restart()]
        submit_batch(api, in_process_run_mode, batch_id, NAMES[:2])
    row = rejected_row("batch_jobs", f'{batch_id}, null, batches/1, COMPLETED, '
                                     f'{{"original_filename": "{filename}"}}, {{"text": "{secret}"}}')
    with writes_fail(test_engine, "batch_jobs", "UPDATE", row, when="NEW.status = 'COMPLETED'"):
        if entry == "run":
            messages = run_batch(api, in_process_run_mode, batch_id, NAMES[:2])
        else:
            messages = recover(api, batch_id)
            in_process_run_mode.close(wait=True)

    assert codes(ends(messages, NAMES[:2])) == [TaskStatus.COMPLETED, TaskStatus.COMPLETED]
    assert messages[-1]["status_code"] == TaskStatus.BATCH_COMPLETED
    assert "資料庫出錯了" in messages[-1]["status_text"]
    assert "轉錄結果沒有存進資料庫" not in messages[-1]["status_text"]
    assert listed(api, batch_id)["status"] == ("FAILED" if entry == "run" else "POLLING")
    for text in [m["status_text"] for m in messages]:
        for leaked in (filename, secret, NOT_NULL, "UPDATE", "batch_jobs"):
            assert leaked not in text
    assert_logged_without(app_log, filename, secret)


@pytest.mark.parametrize("entry", ["run", "recovery"])
def test_a_batch_with_a_result_missing_from_its_record_can_be_recovered(
        api, in_process_run_mode, batch_fake, test_engine, entry):
    batch_id = f"batch-result-unrecorded-{entry}"
    names = [f"{batch_id}-a.wav", f"{batch_id}-b.wav"]
    batch_fake.script = [list(LINES), list(LINES)]
    if entry == "recovery":
        batch_fake.batch_polls = [Restart()]
        submit_batch(api, in_process_run_mode, batch_id, names)
    with result_unwritable(test_engine, names[1]):
        messages = (run_batch(api, in_process_run_mode, batch_id, names) if entry == "run"
                    else recover(api, batch_id))
        wait_until(lambda: not listed(api, batch_id)["is_alive"])

    assert "資料庫出錯了" in messages[-1]["status_text"]
    assert shown(api, batch_id) == ("POLLING", False, True)
    again = recover(api, batch_id)
    assert codes(ends(again, names[1:])) == [TaskStatus.COMPLETED]
    assert listed(api, batch_id)["status"] == "COMPLETED"


def test_every_file_fails_when_the_whole_batch_fails(api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES), list(LINES)]
    batch_fake.batch_outcome = "EXPIRED"

    messages = run_batch(api, in_process_run_mode, "batch-expired", NAMES[:2])

    for end in ends(messages, NAMES[:2]):
        assert end["status_code"] == TaskStatus.FAILED
        assert "JOB_STATE_EXPIRED" in record(api, end["task_uuid"])["error_message"]
    assert "JOB_STATE_EXPIRED" in messages[-1]["status_text"]


def transient() -> TransientError:
    return TransientError("503 服務暫時無法使用", reason="503 UNAVAILABLE")


@pytest.mark.parametrize("step, logged", [
    ("upload_errors", "上傳 (1/1) 遇到暫時錯誤"),
    ("submit_errors", "送出批次遇到暫時錯誤"),
    ("batch_polls", "查詢批次狀態遇到暫時錯誤"),
])
def test_a_transient_error_is_retried_where_it_happened(
        api, in_process_run_mode, batch_fake, quick_transient_retries, app_log, step, logged):
    batch_fake.script = [list(LINES)]
    getattr(batch_fake, step).append(transient())

    messages = run_batch(api, in_process_run_mode, f"batch-transient-{step}", ["transient.wav"])

    assert of_file(messages, "transient.wav")[-1]["status_code"] == TaskStatus.COMPLETED
    assert [m["status_text"] for m in messages if "暫時錯誤" in m["status_text"]] == ["暫時錯誤，0.01 秒後重試（1/3）"]
    assert f"{logged}（503 UNAVAILABLE），0.01 秒後第 1 次重試（最多 3 次）: 503 服務暫時無法使用" in app_log
    assert len(batch_fake.calls) == (2 if step == "upload_errors" else 1)
    assert len(batch_fake.submitted) == 1


def test_submitting_that_keeps_hitting_transient_errors_fails_every_file(
        api, in_process_run_mode, batch_fake, data_dir, quick_transient_retries):
    batch_fake.submit_errors = [transient() for _ in range(4)]

    messages = run_batch(api, in_process_run_mode, "batch-submit-gives-up", NAMES[:2])

    for end in ends(messages, NAMES[:2]):
        assert end["status_code"] == TaskStatus.FAILED
        assert "送出批次失敗" in record(api, end["task_uuid"])["error_message"]
    assert messages[-1]["status_code"] == TaskStatus.BATCH_COMPLETED
    assert len(batch_fake.calls) == 2
    assert leftovers(data_dir) == []


def test_polling_that_keeps_failing_ends_the_files_as_failed(
        api, in_process_run_mode, batch_fake, quick_transient_retries):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_polls = [transient() for _ in range(4)]

    messages = run_batch(api, in_process_run_mode, "batch-transient-out", ["gives-up.wav"])

    end = of_file(messages, "gives-up.wav")[-1]
    assert end["status_code"] == TaskStatus.FAILED
    assert "查詢批次狀態失敗" in record(api, end["task_uuid"])["error_message"]


@pytest.mark.parametrize("model_withdrawn", [False, True], ids=["model-offered", "model-withdrawn"])
def test_recover_ends_files_on_the_original_timeline(
        api, in_process_run_mode, batch_fake, model_withdrawn):
    batch_id, name = f"batch-recover-{model_withdrawn}", f"recover-{model_withdrawn}.wav"
    batch_fake.batch_polls = [RuntimeError("連線中斷")]
    batch_fake.script = [list(LINES)]
    first_end = of_file(run_batch(api, in_process_run_mode, batch_id, [name]), name)[-1]
    assert first_end["status_code"] == TaskStatus.FAILED
    if model_withdrawn:
        batch_fake.withdrawn = True

    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        response = api.post(f"/api/v1/batch/{batch_id}/recover", json={})
        assert response.status_code == 200, response.text
        recovered = of_file(receive_until(ws, TaskStatus.BATCH_COMPLETED), name)[-1]
    in_process_run_mode.close(wait=True)

    assert recovered["status_code"] == TaskStatus.COMPLETED
    assert recovered["task_uuid"] == first_end["task_uuid"]
    assert record(api, recovered["task_uuid"])["status"] == TaskStatus.COMPLETED
    assert flat_times(stored_segments(api, recovered["task_uuid"])) == pytest.approx(RESTORED)
    polls = batch_fake.polls
    again = api.post(f"/api/v1/batch/{batch_id}/recover", json={}).json()
    assert [(f["file_uid"], f["status"]) for f in again["files"]] == [(name, TaskStatus.COMPLETED)]
    assert again["files"][0]["result"] == recovered["result"]
    assert batch_fake.polls == polls
    assert listed(api, batch_id)["status"] == "RETRIEVED"


RECORD_FIELDS = ("status", "error_message", "is_batch", "model_used", "source_language",
                 "audio_duration_seconds", "total_tokens", "cost", "service_tier_used")


def without_task_uuid(result: dict) -> dict:
    return {key: value for key, value in result.items() if key != "task_uuid"}


def test_a_restart_while_polling_is_finished_from_recovery_as_if_never_interrupted(
        api, in_process_run_mode, batch_fake, data_dir):
    batch_fake.model_capabilities = replace(batch_fake.model_capabilities, pricing="per_token")
    batch_fake.usage = (200_000, 40_000)
    script = [list(LINES), [(0.2, 1.5, 1, "二つ目。")]]
    batch_fake.script = list(script)
    uninterrupted = ends(run_batch(api, in_process_run_mode, "batch-not-restarted", NAMES[:2]),
                         NAMES[:2])

    restarted = ["restarted-a.wav", "restarted-b.wav"]
    batch_fake.script = list(script)
    batch_fake.batch_polls = [Restart()]
    started = submit_batch(api, in_process_run_mode, "batch-restarted", restarted)
    assert listed(api, "batch-restarted")["status"] == "POLLING"
    for name in restarted:
        assert record(api, of_file(started, name)[-1]["task_uuid"])["status"] == TaskStatus.PROCESSING

    recovered = ends(recover(api, "batch-restarted"), restarted)
    in_process_run_mode.close(wait=True)

    for before, after, name in zip(uninterrupted, recovered, restarted, strict=True):
        assert after["status_code"] == TaskStatus.COMPLETED
        assert after["task_uuid"] == of_file(started, name)[-1]["task_uuid"]
        assert without_task_uuid(after["result"]) == without_task_uuid(before["result"])
        assert stored_segments(api, after["task_uuid"]) == stored_segments(api, before["task_uuid"])
        for fmt in ("srt", "vtt", "lrc", "txt"):
            assert download(api, after["task_uuid"], fmt) == download(api, before["task_uuid"], fmt)
        saved, expected = record(api, after["task_uuid"]), record(api, before["task_uuid"])
        assert {key: saved[key] for key in RECORD_FIELDS} == {
            key: expected[key] for key in RECORD_FIELDS}
        assert api.get(f"/api/v1/transcripts/{after['task_uuid']}/audio").content == synthetic_audio()
    assert flat_times(stored_segments(api, recovered[0]["task_uuid"])) == pytest.approx(RESTORED)
    assert listed(api, "batch-restarted")["status"] == "COMPLETED"
    assert leftovers(data_dir) == []


def test_recovery_keeps_polling_until_the_batch_ends(api, in_process_run_mode, batch_fake, quick_polls):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_polls = [Restart(), "RUNNING", "RUNNING"]
    submit_batch(api, in_process_run_mode, "batch-still-running", ["still-running.wav"])

    messages = recover(api, "batch-still-running")

    assert of_file(messages, "still-running.wav")[-1]["status_code"] == TaskStatus.COMPLETED
    assert [m["status_text"] for m in messages[:3]] == ["取回結果中", "假供應商 處理中", "假供應商 處理中"]
    assert batch_fake.polls == 4


def test_recovery_that_cannot_open_the_provider_can_be_tried_again(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_polls = [Restart()]
    started = submit_batch(api, in_process_run_mode, "batch-key-later", ["key-later.wav"])
    task_uuid = of_file(started, "key-later.wav")[-1]["task_uuid"]
    batch_fake.open_error = ValueError("API 金鑰無效")

    refused = recover(api, "batch-key-later")

    assert refused[-1]["status_text"] == "API Key 無效"
    wait_until(lambda: listed(api, "batch-key-later")["status"] == "POLLING")
    assert record(api, task_uuid)["status"] == TaskStatus.PROCESSING
    batch_fake.open_error = None
    end = of_file(recover(api, "batch-key-later"), "key-later.wav")[-1]
    assert (end["status_code"], end["task_uuid"]) == (TaskStatus.COMPLETED, task_uuid)


@pytest.mark.parametrize("in_process_run_mode", [2], indirect=True)
def test_two_watchers_end_each_file_once(api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    run_poll, recovery_poll = threading.Event(), threading.Event()
    batch_fake.poll_holds = [run_poll, recovery_poll]
    with api.websocket_connect("/api/v1/batch/ws/batch-two-watchers") as ws:
        ws.send_json(batch_request(api, ["two-watchers.wav"]))
        wait_until(lambda: batch_fake.polls == 1)
        response = api.post("/api/v1/batch/batch-two-watchers/recover",
                            json={})
        assert response.status_code == 200, response.text
        wait_until(lambda: batch_fake.polls == 2)

        recovery_poll.set()
        messages = receive_until(ws, TaskStatus.BATCH_COMPLETED)
        run_poll.set()
        messages += receive_until(ws, TaskStatus.BATCH_COMPLETED)
    in_process_run_mode.close(wait=True)

    [end] = [m for m in of_file(messages, "two-watchers.wav") if m["status_code"] != TaskStatus.PROCESSING]
    assert end["status_code"] == record(api, end["task_uuid"])["status"] == TaskStatus.COMPLETED
    assert listed(api, "batch-two-watchers")["status"] == "COMPLETED"


def test_a_recovery_queued_behind_the_running_batch_finds_it_completed(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    first_poll = threading.Event()
    batch_fake.poll_holds = [first_poll]
    with api.websocket_connect("/api/v1/batch/ws/batch-queued-recovery") as ws:
        ws.send_json(batch_request(api, ["queued-recovery.wav"]))
        assert batch_fake.polling.wait(TIMEOUT)
        response = api.post("/api/v1/batch/batch-queued-recovery/recover",
                            json={})
        assert response.status_code == 200, response.text
        first_poll.set()
        messages = receive_until(ws, TaskStatus.BATCH_COMPLETED)
    in_process_run_mode.close(wait=True)

    assert [m["status_code"] for m in of_file(messages, "queued-recovery.wav")
            if m["status_code"] != TaskStatus.PROCESSING] == [TaskStatus.COMPLETED]
    assert batch_fake.polls == 1
    assert listed(api, "batch-queued-recovery")["status"] == "COMPLETED"


def test_a_file_whose_record_was_deleted_does_not_hold_back_the_others(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES), list(LINES)]
    batch_fake.batch_polls = [Restart()]
    started = submit_batch(api, in_process_run_mode, "batch-deleted-record", NAMES[:2])
    deleted = of_file(started, NAMES[0])[-1]["task_uuid"]
    assert api.delete(f"/api/v1/history/{deleted}").status_code == 200

    recovered = recover(api, "batch-deleted-record")
    in_process_run_mode.close(wait=True)

    assert of_file(recovered, NAMES[1])[-1]["status_code"] == TaskStatus.COMPLETED
    for _ in range(2):
        files = api.post("/api/v1/batch/batch-deleted-record/recover",
                         json={}).json()["files"]
        assert [(f["file_uid"], f["status"]) for f in files] == [(NAMES[1], TaskStatus.COMPLETED)]


def test_files_whose_result_status_cannot_be_recorded_are_still_retrieved(
        api, in_process_run_mode, batch_fake, test_engine):
    batch_fake.script = [list(LINES), list(LINES)]
    batch_fake.batch_polls = [Restart()]
    submit_batch(api, in_process_run_mode, "batch-status-lost", NAMES[:2])

    with writes_fail(test_engine, "batch_files", "UPDATE"):
        recovered = recover(api, "batch-status-lost")
        in_process_run_mode.close(wait=True)

    assert [of_file(recovered, name)[-1]["status_code"] for name in NAMES[:2]] == [
        TaskStatus.COMPLETED] * 2
    files = api.post("/api/v1/batch/batch-status-lost/recover",
                     json={}).json()["files"]
    assert [f["file_uid"] for f in files] == NAMES[:2]


@pytest.mark.parametrize("sent_before_start", [True, False],
                         ids=["sent-before-this-version-started", "sent-after-it-started"])
def test_a_batch_sent_by_the_previous_release_is_finished_from_recovery(
        api, in_process_run_mode, batch_fake, db_session, test_engine, sent_before_start):
    batch_id = f"batch-older-{sent_before_start}"
    batch_fake.model_capabilities = replace(batch_fake.model_capabilities, pricing="per_token")
    batch_fake.usage = (200_000, 40_000)
    batch_fake.script = [list(LINES), [(0.2, 1.5, 1, "三つ目。")]]
    if not sent_before_start:
        start_this_version(test_engine)
    name = batch_fake.submit_batch([(None, "")] * 2, "older")
    task_uuids = sent_by_previous_release(db_session, batch_id, name, [
        OlderFile("older-a", SPANS), OlderFile("older-b", sent=False), OlderFile("older-c")])

    if sent_before_start:
        start_this_version(test_engine)
    messages = recover(api, batch_id)
    in_process_run_mode.close(wait=True)

    for file_uid in ("older-a", "older-c"):
        own = of_file(messages, file_uid)
        assert codes(own)[-1] == TaskStatus.COMPLETED
        assert set(codes(own)[:-1]) == {TaskStatus.PROCESSING}
        assert {m["task_uuid"] for m in own} == {task_uuids[file_uid]}
        saved = record(api, task_uuids[file_uid])
        assert saved["status"] == TaskStatus.COMPLETED
        assert (saved["total_tokens"], saved["cost"]) == (240_000, pytest.approx(0.15))
        assert saved["audio_duration_seconds"] == pytest.approx(12.0)
        assert own[-1]["result"]["cost"] == pytest.approx(0.15)
        for fmt in ("srt", "vtt", "lrc", "txt"):
            assert download(api, task_uuids[file_uid], fmt) == own[-1]["result"]["transcripts"][fmt]
    assert flat_times(stored_segments(api, task_uuids["older-a"])) == pytest.approx(RESTORED)
    assert flat_times(stored_segments(api, task_uuids["older-c"])) == pytest.approx([0.2, 1.5])
    assert of_file(messages, "older-b") == []
    assert record(api, task_uuids["older-b"])["status"] == TaskStatus.FAILED
    assert listed(api, batch_id)["status"] == "COMPLETED"


def test_an_upload_recorded_by_an_older_version_is_retained_after_recovery(
        api, in_process_run_mode, batch_fake, db_session, test_engine, data_dir):
    batch_fake.script = [list(LINES)]
    name = batch_fake.submit_batch([(None, "")], "older")
    path = data_dir / "temp_uploads" / upload(api, "kept.wav")
    task_uuids = sent_between_115_and_116(db_session, "batch-older-upload", name,
                                          [("kept", str(path))])

    start_this_version(test_engine)
    end = of_file(recover(api, "batch-older-upload"), "kept")[-1]
    in_process_run_mode.close(wait=True)

    assert (end["status_code"], end["task_uuid"]) == (TaskStatus.COMPLETED, task_uuids["kept"])
    assert flat_times(stored_segments(api, end["task_uuid"])) == pytest.approx(RESTORED)
    assert api.get(f"/api/v1/transcripts/{end['task_uuid']}/audio").content == synthetic_audio()
    assert leftovers(data_dir) == []


def test_results_of_a_batch_the_previous_release_finished_can_still_be_retrieved(
        api, batch_fake, db_session, test_engine):
    lrc = "[00:00.20]おはよう。\n[00:05.40]こんにちは。\n[00:10.30]またね。"
    task_uuids = sent_by_previous_release(db_session, "batch-older-done", "batches/older-done",
                                          [OlderFile("older-done", SPANS), OlderFile("older-garbled")])
    finished_by_previous_release(db_session, "batch-older-done", task_uuids,
                                 {"older-done": lrc, "older-garbled": None})

    start_this_version(test_engine)

    for _ in range(2):
        response = api.post("/api/v1/batch/batch-older-done/recover", json={})
        assert response.status_code == 200, response.text
        [retrieved] = response.json()["files"]
        assert (retrieved["file_uid"], retrieved["original_filename"], retrieved["status"]) == (
            "older-done", "older-done.wav", TaskStatus.COMPLETED)
        transcripts = retrieved["result"]["transcripts"]
        assert transcripts["lrc"] == lrc
        for fmt in ("srt", "vtt", "txt"):
            assert transcripts[fmt] == download(api, task_uuids["older-done"], fmt)
            assert "こんにちは。" in transcripts[fmt]
        assert retrieved["result"]["cost"] == pytest.approx(0.15)
    assert batch_fake.polls == 0
    assert listed(api, "batch-older-done")["status"] == "RETRIEVED"


def test_the_batch_list_names_each_file_of_a_batch_sent_by_the_previous_release(
        api, db_session, test_engine):
    sent_by_previous_release(db_session, "batch-older-listed", "batches/older-listed", [
        OlderFile("listed-a", SPANS), OlderFile("listed-b", sent=False), OlderFile("listed-c")])

    start_this_version(test_engine)
    start_this_version(test_engine)

    batch = listed(api, "batch-older-listed")
    assert batch["files"] == [{"file_uid": uid, "original_filename": f"{uid}.wav"}
                              for uid in ("listed-a", "listed-b", "listed-c")]
    assert batch["file_count"] == 3
    assert shown(api, "batch-older-listed") == ("POLLING", False, True)


@pytest.mark.parametrize("status", ["POLLING", "FAILED", "COMPLETED"])
def test_an_older_batch_whose_file_list_cannot_be_read_is_left_as_it_was(
        api, db_session, test_engine, status):
    from app.database.models import BatchJob

    batch_id = f"batch-unreadable-{status}"
    unreadable_older_batch(db_session, batch_id, status)

    start_this_version(test_engine)
    response = api.post(f"/api/v1/batch/{batch_id}/recover", json={})

    assert response.status_code == 400
    assert "舊版送出的" in response.json()["detail"]
    assert "讀不出它的檔案清單" in response.json()["detail"]
    db_session.expire_all()
    assert db_session.get(BatchJob, batch_id).status == status
    assert listed(api, batch_id)["recoverable"] is False


def test_an_unreadable_older_batch_does_not_hold_back_the_others(api, db_session, test_engine):
    unreadable_older_batch(db_session, "batch-garbled", file_list="{not json")
    sent_by_previous_release(db_session, "batch-after-garbled", "batches/after-garbled",
                             [OlderFile("after-garbled")])

    start_this_version(test_engine)

    assert listed(api, "batch-garbled")["files"] == []
    assert listed(api, "batch-after-garbled")["files"] == [
        {"file_uid": "after-garbled", "original_filename": "after-garbled.wav"}]


def test_a_new_batch_keeps_one_row_per_file_instead_of_json_columns(
        api, in_process_run_mode, batch_fake, db_session):
    from app.database.models import BatchFile, BatchJob

    batch_fake.upload_errors = [None, RuntimeError("讀不到檔案")]
    batch_fake.script = [list(LINES), Fail("音檔無法解碼")]

    messages = run_batch(api, in_process_run_mode, "batch-rows", NAMES)

    db_session.expire_all()
    job = db_session.get(BatchJob, "batch-rows")
    assert [job.file_mapping_json, job.file_durations_json, job.file_log_uuids_json,
            job.results_json] == [None] * 4
    rows = db_session.query(BatchFile).filter_by(batch_id="batch-rows").order_by(BatchFile.seq).all()
    assert [(row.file_uid, str(row.task_uuid), row.status) for row in rows] == [
        (end["file_uid"], end["task_uuid"], end["status_code"]) for end in ends(messages, NAMES)]
    assert [row.audio_duration_seconds for row in rows] == [pytest.approx(12.0, abs=0.1)] * 3
    assert [row.speech_view_json is not None for row in rows] == [True, False, True]


def test_the_batch_list_reads_each_file_from_the_new_table(api, in_process_run_mode, batch_fake):
    batch_fake.hold = threading.Event()
    batch_fake.script = [list(LINES), list(LINES)]
    with api.websocket_connect("/api/v1/batch/ws/batch-listed") as ws:
        ws.send_json(batch_request(api, NAMES[:2]))
        assert batch_fake.started.wait(TIMEOUT)
        uploading = listed(api, "batch-listed")
        batch_fake.hold.set()
        messages = receive_until(ws, TaskStatus.BATCH_COMPLETED)
    wait_until(lambda: not in_process_run_mode.is_alive(messages[-1]["task_uuid"]))

    files = [{"file_uid": name, "original_filename": name} for name in NAMES[:2]]
    assert set(uploading) == {"batch_id", "status", "file_count", "is_alive", "created_at",
                              "elapsed_seconds", "files", "session_id", "recoverable"}
    assert (uploading["status"], uploading["is_alive"], uploading["files"],
            uploading["recoverable"]) == ("UPLOADING", True, files, False)
    completed = listed(api, "batch-listed")
    assert (completed["status"], completed["file_count"], completed["files"],
            completed["recoverable"]) == ("COMPLETED", 2, files, False)


@pytest.mark.parametrize("in_process_run_mode", [2], indirect=True)
def test_a_batch_id_sent_again_leaves_the_running_batch_alone(api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    first_poll = threading.Event()
    batch_fake.poll_holds = [first_poll]
    with api.websocket_connect("/api/v1/batch/ws/batch-again") as ws:
        ws.send_json(batch_request(api, ["again-a.wav"]))
        assert batch_fake.polling.wait(TIMEOUT)

    second = of_file(run_batch(api, in_process_run_mode, "batch-again", ["again-b.wav"]),
                     "again-b.wav")[-1]

    assert second["status_code"] == TaskStatus.FAILED
    assert listed(api, "batch-again")["status"] == "POLLING"
    first_poll.set()
    wait_until(lambda: listed(api, "batch-again")["status"] == "COMPLETED")
    assert listed(api, "batch-again")["files"] == [
        {"file_uid": "again-a.wav", "original_filename": "again-a.wav"}]
    files = api.post("/api/v1/batch/batch-again/recover", json={}).json()["files"]
    assert [(f["file_uid"], f["status"]) for f in files] == [("again-a.wav", TaskStatus.COMPLETED)]


def test_a_batch_archived_while_running_still_finishes(api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    first_poll = threading.Event()
    batch_fake.poll_holds = [first_poll]
    with api.websocket_connect("/api/v1/batch/ws/batch-archived") as ws:
        ws.send_json(batch_request(api, ["archived.wav"]))
        assert batch_fake.polling.wait(TIMEOUT)
        assert api.post("/api/v1/batch/batch-archived/dismiss").status_code == 200
        first_poll.set()
        messages = receive_until(ws, TaskStatus.BATCH_COMPLETED)
    wait_until(lambda: not in_process_run_mode.is_alive(messages[-1]["task_uuid"]))

    assert of_file(messages, "archived.wav")[-1]["status_code"] == TaskStatus.COMPLETED
    assert listed(api, "batch-archived")["status"] == "COMPLETED"


def test_a_batch_archived_after_a_restart_can_still_be_recovered(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_polls = [Restart()]
    submit_batch(api, in_process_run_mode, "batch-archived-restarted", ["archived-restarted.wav"])
    assert api.post("/api/v1/batch/batch-archived-restarted/dismiss").status_code == 200

    messages = recover(api, "batch-archived-restarted")

    assert of_file(messages, "archived-restarted.wav")[-1]["status_code"] == TaskStatus.COMPLETED
    assert listed(api, "batch-archived-restarted")["status"] == "COMPLETED"


def send_rejected_batch(ws) -> None:
    ws.send_json({
        "files": [{"filename": "swept.wav", "original_filename": "swept.wav", "file_uid": "swept"}],
        "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja"})
    assert receive(ws)["status_code"] == TaskStatus.FAILED


def test_the_old_connection_disconnecting_later_keeps_the_new_one(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    path = "/api/v1/batch/ws/batch-old-disconnects"
    with ExitStack() as old_connection:
        send_rejected_batch(old_connection.enter_context(api.websocket_connect(path)))
        with api.websocket_connect(path) as ws:
            old_connection.close()
            ws.send_json(batch_request(api, ["reconnect.wav"]))
            messages = receive_until(ws, TaskStatus.BATCH_COMPLETED)
    wait_until(lambda: not in_process_run_mode.is_alive(messages[-1]["task_uuid"]))

    assert of_file(messages, "reconnect.wav")[-1]["status_code"] == TaskStatus.COMPLETED


def test_the_old_connection_failing_later_keeps_the_new_one(api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    path = "/api/v1/batch/ws/batch-old-fails"
    with api.websocket_connect(path) as old:
        send_rejected_batch(old)
        with api.websocket_connect(path) as ws:
            # 舊連線已經被伺服器關掉，它的處理流程接著又收到頁面的心跳：在關掉的連線上收訊息會丟例外
            ping(old)
            ws.send_json(batch_request(api, ["reconnect.wav"]))
            messages = receive_until(ws, TaskStatus.BATCH_COMPLETED)
    wait_until(lambda: not in_process_run_mode.is_alive(messages[-1]["task_uuid"]))

    assert of_file(messages, "reconnect.wav")[-1]["status_code"] == TaskStatus.COMPLETED


def test_a_batch_left_waiting_by_restarts_is_offered_for_recovery(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_polls = [Restart(), Restart()]
    submit_batch(api, in_process_run_mode, "batch-offered", ["offered.wav"])
    assert shown(api, "batch-offered") == ("POLLING", False, True)

    response = api.post("/api/v1/batch/batch-offered/recover", json={})
    assert response.status_code == 200, response.text
    wait_until(lambda: listed(api, "batch-offered")["is_alive"] is False)
    assert shown(api, "batch-offered") == ("RECOVERING", False, True)

    end = of_file(recover(api, "batch-offered"), "offered.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert shown(api, "batch-offered") == ("COMPLETED", None, False)


def test_recovery_without_a_google_key_points_to_settings_and_leaves_the_batch_waiting(
        api, in_process_run_mode, batch_fake, no_google_key):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_polls = [Restart()]
    submit_batch(api, in_process_run_mode, "batch-no-key", ["no-key.wav"])

    response = api.post("/api/v1/batch/batch-no-key/recover", json={})

    assert response.status_code == 400
    assert "API 金鑰" in response.json()["detail"]
    assert "Settings" in response.json()["detail"]
    assert shown(api, "batch-no-key") == ("POLLING", False, True)


def test_a_batch_still_being_watched_is_not_offered_for_recovery(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    first_poll = threading.Event()
    batch_fake.poll_holds = [first_poll]
    with api.websocket_connect("/api/v1/batch/ws/batch-watched") as ws:
        ws.send_json(batch_request(api, ["watched.wav"]))
        assert batch_fake.polling.wait(TIMEOUT)
        watched = shown(api, "batch-watched")
        first_poll.set()
        receive_until(ws, TaskStatus.BATCH_COMPLETED)

    assert watched == ("POLLING", True, False)


def test_a_watcher_that_goes_quiet_is_taken_for_stopped_until_it_is_heard_again(
        api, in_process_run_mode, batch_fake, db_session, quick_polls, quick_transient_retries):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_polls = ["RUNNING", transient()]
    holds = [threading.Event() for _ in range(3)]
    batch_fake.poll_holds = list(holds)
    with api.websocket_connect("/api/v1/batch/ws/batch-heartbeat") as ws:
        ws.send_json(batch_request(api, ["heartbeat.wav"]))
        wait_until(lambda: batch_fake.polls == 1)
        last_heard(db_session, "batch-heartbeat", minutes_ago=11)
        assert shown(api, "batch-heartbeat") == ("POLLING", False, True)

        holds[0].set()
        wait_until(lambda: batch_fake.polls == 2)
        assert shown(api, "batch-heartbeat") == ("POLLING", True, False)

        last_heard(db_session, "batch-heartbeat", minutes_ago=11)
        holds[1].set()
        wait_until(lambda: batch_fake.polls == 3)
        assert shown(api, "batch-heartbeat") == ("POLLING", True, False)

        holds[2].set()
        messages = receive_until(ws, TaskStatus.BATCH_COMPLETED)

    assert of_file(messages, "heartbeat.wav")[-1]["status_code"] == TaskStatus.COMPLETED


def test_a_long_upload_is_not_taken_for_stopped(api, in_process_run_mode, batch_fake, db_session):
    batch_fake.hold = threading.Event()
    batch_fake.script = [list(LINES)]
    with api.websocket_connect("/api/v1/batch/ws/batch-long-upload") as ws:
        ws.send_json(batch_request(api, ["long-upload.wav"]))
        assert batch_fake.started.wait(TIMEOUT)
        last_heard(db_session, "batch-long-upload", minutes_ago=11)
        uploading = shown(api, "batch-long-upload")
        batch_fake.hold.set()
        receive_until(ws, TaskStatus.BATCH_COMPLETED)

    assert uploading == ("UPLOADING", True, False)


def test_a_batch_whose_polling_broke_off_is_listed_as_failed_and_offered_for_recovery(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_polls = [RuntimeError("連線中斷")]
    run_batch(api, in_process_run_mode, "batch-broke-off", ["broke-off.wav"])
    assert shown(api, "batch-broke-off") == ("FAILED", None, True)

    end = of_file(recover(api, "batch-broke-off"), "broke-off.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert shown(api, "batch-broke-off") == ("COMPLETED", None, False)


def test_a_batch_that_failed_before_it_was_sent_is_listed_without_recovery(
        api, in_process_run_mode, batch_fake):
    batch_fake.upload_errors = [RuntimeError("讀不到檔案")]

    run_batch(api, in_process_run_mode, "batch-never-sent", ["never-sent.wav"])

    assert shown(api, "batch-never-sent") == ("FAILED", None, False)


def test_a_failed_batch_leaves_the_task_page_a_day_after_it_failed(
        api, in_process_run_mode, batch_fake, db_session):
    from app.database.models import BatchJob

    batch_fake.upload_errors = [RuntimeError("讀不到檔案")]
    run_batch(api, in_process_run_mode, "batch-failed-long-ago", ["failed-long-ago.wav"])

    for hours, still_shown in [(23, True), (25, False)]:
        db_session.query(BatchJob).filter_by(batch_id="batch-failed-long-ago").update(
            {BatchJob.updated_at: datetime.now() - timedelta(hours=hours)})
        db_session.commit()
        assert ("batch-failed-long-ago" in listed_batch_ids(api)) is still_shown, hours


def test_a_batch_the_provider_reports_as_failed_can_be_recovered_but_stays_failed(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_outcome = "EXPIRED"
    first = of_file(run_batch(api, in_process_run_mode, "batch-expired-again", ["expired.wav"]),
                    "expired.wav")[-1]
    assert first["status_code"] == TaskStatus.FAILED
    assert shown(api, "batch-expired-again") == ("FAILED", None, True)

    again = of_file(recover(api, "batch-expired-again"), "expired.wav")[-1]

    assert (again["status_code"], again["task_uuid"]) == (TaskStatus.FAILED, first["task_uuid"])
    assert record(api, first["task_uuid"])["status"] == TaskStatus.FAILED
    assert shown(api, "batch-expired-again") == ("FAILED", None, True)


def test_an_archived_batch_without_results_leaves_the_task_page(
        api, in_process_run_mode, batch_fake):
    batch_fake.upload_errors = [RuntimeError("讀不到檔案")]
    run_batch(api, in_process_run_mode, "batch-archived-failure", ["archived-failure.wav"])
    assert "batch-archived-failure" in listed_batch_ids(api)

    assert api.post("/api/v1/batch/batch-archived-failure/dismiss").status_code == 200

    assert "batch-archived-failure" not in listed_batch_ids(api)


@pytest.mark.parametrize("retain_audio", [True, False], ids=["retain", "no-retain"])
def test_audio_is_retained_and_nothing_is_left_behind(
        api, in_process_run_mode, batch_fake, monkeypatch, data_dir, retain_audio):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "retain_audio", retain_audio)
    batch_fake.script = [list(LINES), Fail("音檔無法解碼")]

    messages = run_batch(api, in_process_run_mode, f"batch-finishing-{retain_audio}", NAMES[:2])

    for end in ends(messages, NAMES[:2]):
        audio = api.get(f"/api/v1/transcripts/{end['task_uuid']}/audio")
        if retain_audio:
            assert audio.content == synthetic_audio()
        else:
            assert audio.status_code == 404
    assert leftovers(data_dir) == []
    assert batch_fake.released == 1


class SubmissionsSeen:
    def __init__(self, inner):
        self._inner = inner
        self.batches = 0

    def submit_batch(self, task_params_dict):
        task_id = self._inner.submit_batch(task_params_dict)
        self.batches += 1
        return task_id

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_a_batch_still_queued_when_the_app_closes_is_recorded_as_failed(
        api, in_process_run_mode, batch_fake, data_dir):
    batch_fake.hold = threading.Event()
    batch_fake.script = [list(LINES)]
    seen = SubmissionsSeen(run_mode.get())
    previous = run_mode.use(seen)
    try:
        with api.websocket_connect("/api/v1/batch/ws/batch-running") as running, \
                api.websocket_connect("/api/v1/batch/ws/batch-waiting") as waiting:
            running.send_json(batch_request(api, ["running.wav"]))
            assert batch_fake.started.wait(TIMEOUT)
            waiting.send_json(batch_request(api, ["waiting-at-close.wav"]))
            wait_until(lambda: seen.batches == 2)
            in_process_run_mode.close()
            batch_fake.hold.set()
            receive_until(running, TaskStatus.BATCH_COMPLETED)
    finally:
        run_mode.use(previous)
    in_process_run_mode.close(wait=True)

    [listed] = api.get("/api/v1/history",
                       params={"keyword": "waiting-at-close.wav"}).json()["items"]
    saved = record(api, listed["task_uuid"])
    assert saved["status"] == TaskStatus.FAILED
    assert "關閉" in saved["error_message"]
    assert saved["is_batch"] is True
    assert api.get(f"/api/v1/transcripts/{listed['task_uuid']}/audio").content == synthetic_audio()
    assert leftovers(data_dir) == []
    assert len(batch_fake.calls) == 1


def stop_while_uploading(api: TestClient, batch_id: str, names: list[str]) -> None:
    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        ws.send_json(batch_request(api, names))
        wait_until(lambda: listed_batch_ids(api).count(batch_id) == 1
                   and listed(api, batch_id)["is_alive"] is False)


def test_a_batch_stopped_while_uploading_is_recorded_as_failed_at_startup(
        api, in_process_run_mode, batch_fake, data_dir):
    names = ["stopped-a.wav", "stopped-b.wav", "stopped-c.wav"]
    batch_fake.upload_errors = [None, RuntimeError("讀不到檔案"), Restart()]
    stop_while_uploading(api, "batch-stopped-uploading", names)
    assert shown(api, "batch-stopped-uploading") == ("UPLOADING", False, False)
    records = {item["original_filename"]: item for item in api.get(
        "/api/v1/history", params={"keyword": "stopped-"}).json()["items"]}
    assert [records[name]["status"] for name in names] == [
        TaskStatus.PROCESSING, TaskStatus.FAILED, TaskStatus.PROCESSING]

    batch_core.end_stopped_uploads()

    assert shown(api, "batch-stopped-uploading") == ("FAILED", None, False)
    for name in names:
        saved = record(api, records[name]["task_uuid"])
        assert saved["status"] == TaskStatus.FAILED
        assert saved["is_batch"] is True
        assert api.get(
            f"/api/v1/transcripts/{saved['task_uuid']}/audio").content == synthetic_audio()
    assert "讀不到檔案" in record(api, records["stopped-b.wav"]["task_uuid"])["error_message"]
    for name in ("stopped-a.wav", "stopped-c.wav"):
        assert "上傳" in record(api, records[name]["task_uuid"])["error_message"]
    assert leftovers(data_dir) == []


@pytest.mark.parametrize("stopped", [False, True], ids=["upload-failed", "upload-interrupted"])
@pytest.mark.parametrize("retain_audio", [True, False], ids=["retain", "no-retain"])
def test_startup_ends_an_unrecorded_upload_failure(
        api, in_process_run_mode, batch_fake, test_engine, monkeypatch, data_dir, stopped, retain_audio):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "retain_audio", retain_audio)
    batch_id = f"stranded-{stopped}-{retain_audio}"
    names = [f"{batch_id}-a.wav", f"{batch_id}-b.wav"]
    batch_fake.script = [list(LINES)]
    batch_fake.upload_errors = [None, Restart() if stopped else RuntimeError("讀不到檔案")]
    with result_unwritable(test_engine, names[1]):
        if stopped:
            stop_while_uploading(api, batch_id, names)
            batch_core.end_stopped_uploads()
        else:
            run_batch(api, in_process_run_mode, batch_id, names)

    entries = {item["original_filename"]: item for item in api.get(
        "/api/v1/history", params={"keyword": batch_id}).json()["items"]}
    first, second = (entries[name] for name in names)
    assert shown(api, batch_id) == ("FAILED" if stopped else "COMPLETED", None, False)
    assert second["status"] == TaskStatus.PROCESSING

    batch_core.end_stopped_uploads()

    task_uuid = second["task_uuid"]
    saved = record(api, task_uuid)
    assert (saved["status"], saved["error_code"]) == (TaskStatus.FAILED, ErrorCode.INTERRUPTED)
    assert record(api, first["task_uuid"])["status"] == (TaskStatus.FAILED if stopped else TaskStatus.COMPLETED)
    audio = api.get(f"/api/v1/transcripts/{task_uuid}/audio")
    if retain_audio:
        assert audio.content == synthetic_audio()
    else:
        assert audio.status_code == 404
    assert leftovers(data_dir) == []
    batch_core.end_stopped_uploads()
    assert record(api, task_uuid)["completed_at"] == saved["completed_at"]


def test_startup_leaves_an_unrecorded_upload_in_a_recoverable_batch(
        api, in_process_run_mode, batch_fake, test_engine):
    batch_id = "batch-recoverable-upload"
    names = ["recoverable-a.wav", "recoverable-b.wav"]
    batch_fake.upload_errors = [None, RuntimeError("讀不到檔案")]
    batch_fake.script = [list(LINES)]
    batch_fake.batch_outcome = "EXPIRED"
    with result_unwritable(test_engine, names[1]):
        messages = run_batch(api, in_process_run_mode, batch_id, names)
    task_uuid = of_file(messages, names[1])[-1]["task_uuid"]
    assert shown(api, batch_id) == ("FAILED", None, True)

    batch_core.end_stopped_uploads()

    assert shown(api, batch_id) == ("FAILED", None, True)
    assert record(api, task_uuid)["status"] == TaskStatus.PROCESSING


def test_a_batch_already_sent_is_left_for_recovery_at_startup(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    batch_fake.batch_polls = [Restart()]
    submit_batch(api, in_process_run_mode, "batch-sent-before-restart", ["sent.wav"])

    batch_core.end_stopped_uploads()

    assert shown(api, "batch-sent-before-restart") == ("POLLING", False, True)
    end = of_file(recover(api, "batch-sent-before-restart"), "sent.wav")[-1]
    assert end["status_code"] == TaskStatus.COMPLETED


def reattach_batch(api: TestClient, batch_id: str):
    return api.websocket_connect(f"/api/v1/batch/ws/{batch_id}/reattach")


def batch_level(batch_id: str, status_code: TaskStatus, status_text: str, **failure) -> dict:
    return {"client_id": batch_id, "status_code": status_code, "status_text": status_text,
            **failure}


def test_a_batch_still_uploading_keeps_reporting_to_the_new_connection(
        api, in_process_run_mode, batch_fake):
    batch_fake.hold = threading.Event()
    batch_fake.script = [list(LINES)]
    with api.websocket_connect("/api/v1/batch/ws/batch-reattach-uploading") as ws:
        ws.send_json(batch_request(api, ["uploading.wav"]))
        assert batch_fake.started.wait(TIMEOUT)
    with reattach_batch(api, "batch-reattach-uploading") as ws:
        first = receive(ws)
        batch_fake.hold.set()
        messages = receive_until(ws, TaskStatus.BATCH_COMPLETED)
    wait_until(lambda: not in_process_run_mode.is_alive(messages[-1]["task_uuid"]))

    assert first == batch_level("batch-reattach-uploading", TaskStatus.PROCESSING, "處理中")
    assert TaskStatus.BATCH_SUBMITTED in codes(messages)
    assert of_file(messages, "uploading.wav")[-1]["status_code"] == TaskStatus.COMPLETED


def test_files_that_ended_while_disconnected_are_reported_before_the_submission(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES)]
    batch_fake.upload_errors = [RuntimeError("讀不到檔案"), None]
    batch_fake.poll_holds = [threading.Event()]
    broadcast = submit_until_polling(api, "batch-reattach-polling", ["gone.wav", "sent.wav"])

    with reattach_batch(api, "batch-reattach-polling") as ws:
        state = [receive(ws), receive(ws)]
    batch_fake.poll_holds[0].set()
    wait_until(lambda: not in_process_run_mode.is_alive(broadcast[-1]["task_uuid"]))

    assert state == [
        of_file(broadcast, "gone.wav")[-1],
        batch_level("batch-reattach-polling", TaskStatus.BATCH_SUBMITTED, "等待批次結果"),
    ]
    assert state[0]["status_code"] == TaskStatus.FAILED


def submit_until_polling(api: TestClient, batch_id: str, names: list[str]) -> list[dict]:
    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as ws:
        ws.send_json(batch_request(api, names))
        messages = receive_until(ws, TaskStatus.BATCH_SUBMITTED)
    wait_until(lambda: shown(api, batch_id)[0] == "POLLING")
    return messages


def test_a_batch_that_ended_while_disconnected_is_reported_as_it_was_announced(
        api, in_process_run_mode, batch_fake):
    batch_fake.script = [list(LINES), Fail("模型壞掉了")]
    names = ["ended-a.wav", "ended-b.wav"]
    messages = run_batch(api, in_process_run_mode, "batch-reattach-ended", names)

    with reattach_batch(api, "batch-reattach-ended") as ws:
        state = [receive(ws) for _ in names]

    assert state == ends(messages, names)
    assert codes(state) == [TaskStatus.COMPLETED, TaskStatus.FAILED]


def test_a_batch_still_queued_is_reported_as_queued_then_its_turn(
        api, in_process_run_mode, batch_fake):
    batch_fake.hold = threading.Event()
    batch_fake.script = [list(LINES), list(LINES)]
    with api.websocket_connect("/api/v1/batch/ws/batch-ahead") as ahead:
        ahead.send_json(batch_request(api, ["ahead.wav"]))
        assert batch_fake.started.wait(TIMEOUT)
        with api.websocket_connect("/api/v1/batch/ws/batch-reattach-queued") as behind:
            request = batch_request(api, ["behind.wav"])
            request["files"].append(
                {"filename": "swept.wav", "original_filename": "swept.wav", "file_uid": "swept"})
            behind.send_json(request)
            assert receive(behind)["file_uid"] == "swept"
        with reattach_batch(api, "batch-reattach-queued") as ws:
            first = receive(ws)
            batch_fake.hold.set()
            messages = receive_until(ws, TaskStatus.BATCH_COMPLETED)
        receive_until(ahead, TaskStatus.BATCH_COMPLETED)
    wait_until(lambda: not in_process_run_mode.is_alive(messages[-1]["task_uuid"]))

    assert first == batch_level("batch-reattach-queued", TaskStatus.PROCESSING, "排隊中")
    assert of_file(messages, "behind.wav")[-1]["status_code"] == TaskStatus.COMPLETED


class HeldSubmission:
    def __init__(self, monkeypatch):
        from app.api import batch as batch_api

        self.entered = threading.Event()
        self.release = threading.Event()
        self.fail = False
        original = batch_api.start_batch_task_sync

        def held(payload_str, batch_id):
            self.entered.set()
            assert self.release.wait(TIMEOUT)
            if self.fail:
                raise RuntimeError("讀不到設定")
            return original(payload_str, batch_id)

        monkeypatch.setattr(batch_api, "start_batch_task_sync", held)


@pytest.mark.parametrize("dispatched", [True, False], ids=["dispatched", "not-dispatched"])
def test_a_batch_still_being_submitted_reports_how_the_submission_ends(
        api, in_process_run_mode, batch_fake, monkeypatch, dispatched):
    batch_fake.script = [list(LINES)]
    submission = HeldSubmission(monkeypatch)
    submission.fail = not dispatched
    batch_id = f"batch-reattach-submitting-{dispatched}"
    with api.websocket_connect(f"/api/v1/batch/ws/{batch_id}") as submitting:
        submitting.send_json(batch_request(api, ["submitting.wav"]))
        assert submission.entered.wait(TIMEOUT)
        with reattach_batch(api, batch_id) as ws:
            first = receive(ws)
            submission.release.set()
            messages = receive_until(ws, TaskStatus.BATCH_COMPLETED, TaskStatus.FAILED)
    if dispatched:
        wait_until(lambda: not in_process_run_mode.is_alive(messages[-1]["task_uuid"]))

    assert first == batch_level(batch_id, TaskStatus.PROCESSING, "提交中")
    if dispatched:
        assert of_file(messages, "submitting.wav")[-1]["status_code"] == TaskStatus.COMPLETED
    else:
        assert messages == [batch_level(batch_id, TaskStatus.FAILED, SUBMISSION_FAILED_TEXT,
                                        error_code=ErrorCode.SUBMIT_FAILED, error_message=None)]
        with reattach_batch(api, batch_id) as ws:
            assert receive(ws)["error_code"] == ErrorCode.SUBMIT_FAILED


def test_a_batch_the_server_never_received_is_not_taken_as_submitted(api, in_process_run_mode):
    with reattach_batch(api, "batch-never-received") as ws:
        message = receive(ws)

    assert message == batch_level(
        "batch-never-received", TaskStatus.FAILED, f"批次沒有送出: {NOT_SUBMITTED.detail}",
        error_code=ErrorCode.SUBMIT_FAILED, error_message=NOT_SUBMITTED.detail)
    assert "batch-never-received" not in listed_batch_ids(api)


@pytest.mark.parametrize("swept", [True, False], ids=["after-startup-sweep", "batch-left-uploading"])
def test_a_batch_stopped_while_uploading_is_reported_as_interrupted(
        api, in_process_run_mode, batch_fake, swept):
    names = ["restart-a.wav", "restart-b.wav", "restart-c.wav"]
    batch_fake.upload_errors = [None, RuntimeError("讀不到檔案"), Restart()]
    batch_id = f"batch-reattach-restarted-{swept}"
    stop_while_uploading(api, batch_id, names)
    if swept:
        batch_core.end_stopped_uploads()

    with reattach_batch(api, batch_id) as ws:
        state = {message["file_uid"]: message for message in (receive(ws) for _ in names)}

    assert {uid: m["status_code"] for uid, m in state.items()} == dict.fromkeys(
        names, TaskStatus.FAILED)
    assert "讀不到檔案" in state["restart-b.wav"]["error_message"]
    for name in ("restart-a.wav", "restart-c.wav"):
        assert state[name]["error_code"] == ErrorCode.INTERRUPTED
        assert state[name]["error_message"] == (
            batch_core.STOPPED_WHILE_UPLOADING if swept else TASK_GONE.detail)
