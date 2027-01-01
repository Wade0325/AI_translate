import json
import sys
import threading
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.default_prompt import USER_TEXT_OMITTED, build_user_text_prompt, speaker_instruction
from app.core.error_codes import ErrorCode
from app.core.task_status import TaskStatus
from app.core.version import APP_VERSION
from app.runtime import run_mode
from tests.support.fake_genai import FakeGenaiClient, Reply, invalid_argument, unavailable
from tests.support.run_modes import run_mode_with
from tests.support.synthetic_audio import VOICED
from tests.support.task_api import receive_until, stored_segments, task_record, upload
from tests.support.waiting import TIMEOUT, wait_until

MODEL = "gemini-4-hydrogen"

JSON_TEMPLATE = '請轉錄{source_lang}音檔，每一行寫成 {"speaker": "S0", "text": "…"}'
JSON_TEMPLATE_SENT = '請轉錄日文音檔，每一行寫成 {"speaker": "S0", "text": "…"}'


@pytest.fixture
def api(gemini, embedder, api):
    return api


def transcribe(api: TestClient, run_mode, name: str, voiced=VOICED, **fields) -> list[dict]:
    filename = upload(api, name, voiced)
    with api.websocket_connect(f"/api/v1/ws/{name}") as ws:
        ws.send_json({"filename": filename, "original_filename": name,
                      "provider": "Google", "model": MODEL, "source_lang": "ja", **fields})
        messages = receive_until(ws, TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)
    wait_until(lambda: not run_mode.is_alive(messages[-1]["task_uuid"]))
    return messages


def history(api: TestClient, original_filename: str) -> dict:
    items = api.get("/api/v1/history", params={"keyword": original_filename}).json()["items"]
    assert len(items) == 1, items
    return items[0]


def listed_gemini_models(api: TestClient) -> list[str]:
    providers = api.get("/api/v1/providers").json()
    return [m["model"] for p in providers if p["provider"] == "google" for m in p["models"]]


@pytest.mark.parametrize("service_tier", [None, "flex"])
def test_every_listed_model_transcribes_with_a_thinking_level_gemini_accepts(
        api, in_process_run_mode, genai, service_tier):
    from app.core.config import get_settings

    models = listed_gemini_models(api)
    pricing = {p["model"]: p for p in api.get("/api/v1/history/usage").json()["pricing"]}
    discount = get_settings().flex_cost_discount if service_tier == "flex" else 1.0
    assert models

    for model in models:
        name = f"gemini-{model}-{service_tier or 'standard'}.wav"
        genai.replies = [Reply(text="[00:01.00]おはよう。")]

        end = transcribe(api, in_process_run_mode, name, model=model, service_tier=service_tier)[-1]

        assert end["status_code"] == TaskStatus.COMPLETED, (model, end["status_text"])
        price = pricing[model]
        expected = (1000 * price["input_audio"] + 200 * price["output_text"]) / 1_000_000 * discount
        assert history(api, name)["cost"] == pytest.approx(expected), model
    assert [model for model, _ in genai.thinking] == models
    assert all(level for _, level in genai.thinking), genai.thinking


@pytest.mark.parametrize("model", ["gemini-3.5-flash", "gemini-2.5-flash", "gemini-2.5-pro"])
def test_a_model_taken_off_the_list_is_rejected_and_nothing_reaches_gemini(api, genai, model):
    filename = upload(api, "gemini-retired.wav")
    with api.websocket_connect("/api/v1/ws/uid-gemini-retired") as ws:
        ws.send_json({"filename": filename, "original_filename": "gemini-retired.wav",
                      "provider": "Google", "model": model, "source_lang": "ja"})
        end = receive_until(ws, TaskStatus.FAILED)[-1]

    assert f"模型 {model} 不屬於供應商" in end["status_text"]
    assert genai.display_names == []
    assert genai.generated == []


def test_single_file_completes_and_its_remote_file_is_deleted(api, in_process_run_mode, genai):
    genai.replies = [Reply(text="[00:01.00]おはよう。")]

    end = transcribe(api, in_process_run_mode, "gemini-single-ok.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert "おはよう。" in end["result"]["transcripts"]["srt"]
    assert genai.stored == {}


def test_status_tells_uploading_from_waiting_for_gemini(api, in_process_run_mode, genai):
    genai.replies = [Reply(text="[00:01.00]おはよう。")]

    messages = transcribe(api, in_process_run_mode, "gemini-single-status.wav")

    assert messages[-1]["status_code"] == TaskStatus.COMPLETED
    texts = [m["status_text"] for m in messages]
    assert [text for text in texts if "Gemini" in text] == ["上傳到 Gemini 中", "Gemini 處理中"]


def test_gemini_gets_neither_the_original_filename_nor_does_the_log(
        api, in_process_run_mode, genai, log_file):
    genai.replies = [Reply(text="[00:01.00]おはよう。")]
    filename = upload(api, "王小明的會議.wav")
    with api.websocket_connect("/api/v1/ws/uid-gemini-name") as ws:
        ws.send_json({"filename": filename, "original_filename": "王小明的會議.wav",
                      "provider": "Google", "model": MODEL, "source_lang": "ja"})
        end = receive_until(ws, TaskStatus.COMPLETED, TaskStatus.FAILED)[-1]
    wait_until(lambda: not in_process_run_mode.is_alive(end["task_uuid"]))

    assert end["status_code"] == TaskStatus.COMPLETED
    assert genai.display_names
    assert not any("王小明" in (name or "") for name in genai.display_names)
    assert "王小明" not in log_file()
    recorded = api.get(f"/api/v1/history/{end['task_uuid']}").json()
    assert recorded["original_filename"] == "王小明的會議.wav"


def test_single_file_stores_segments_labelled_like_the_local_provider(api, in_process_run_mode, genai):
    genai.replies = [Reply(text="[00:00.50]Speaker 1: おはよう。\n[00:03.00]Speaker 2: こんにちは。")]

    end = transcribe(api, in_process_run_mode, "gemini-single-speakers.wav", speaker_count=2)[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert genai.prompts[0].endswith(speaker_instruction(2).rstrip("\n"))
    assert "整份音檔共有 2 位說話者" in genai.prompts[0]
    assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (2, 2)
    segments = api.get(f"/api/v1/transcripts/{end['task_uuid']}").json()["segments"]
    assert [(s["speaker"], s["text"]) for s in segments] == [("S0", "おはよう。"), ("S1", "こんにちは。")]
    assert 4.5 <= segments[1]["start"] <= 7.5
    srt = api.get(f"/api/v1/history/{end['task_uuid']}/download/srt").text
    assert "[S0] おはよう。" in srt and "[S1] こんにちは。" in srt
    assert "Speaker" not in srt


def test_speaker_codes_gemini_writes_for_one_speaker_are_not_output(
        api, in_process_run_mode, genai):
    genai.replies = [Reply(text="[00:00.50]Speaker 1: おはよう。\n[00:03.00]Speaker 2: こんにちは。")]

    end = transcribe(api, in_process_run_mode, "gemini-single-speakers-off.wav", speaker_count=1)[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert "Speaker" not in genai.prompts[0] and "說話者" not in genai.prompts[0]
    assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (1, 1)
    task_uuid = end["task_uuid"]
    segments = api.get(f"/api/v1/transcripts/{task_uuid}").json()["segments"]
    assert [(s["speaker"], s["text"]) for s in segments] == [("S0", "おはよう。"), ("S1", "こんにちは。")]
    assert api.get(f"/api/v1/history/{task_uuid}/download/txt").text == "おはよう。\nこんにちは。"
    for fmt in ("lrc", "srt", "vtt", "txt"):
        content = api.get(f"/api/v1/history/{task_uuid}/download/{fmt}").text
        assert "[S" not in content and "Speaker" not in content
        assert content == end["result"]["transcripts"][fmt]


def test_auto_asks_for_labels_only_when_there_are_several_speakers(api, in_process_run_mode, genai):
    genai.replies = [Reply(text="[00:00.50]おはよう。\n[00:03.00]こんにちは。")]

    end = transcribe(api, in_process_run_mode, "gemini-auto-one-speaker.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert genai.prompts[0].endswith(speaker_instruction("auto").rstrip("\n"))
    assert "只有一位說話者時不要加標籤" in genai.prompts[0]
    assert end["result"]["transcripts"]["txt"] == "おはよう。\nこんにちは。"
    assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (1, "auto")


def test_subtitles_end_where_gemini_wrote_it_and_otherwise_follow_the_old_rule(
        api, in_process_run_mode, genai):
    genai.replies = [Reply(text="[00:00.50]おはよう。\n[00:01.50]\n[00:01.75]はい。")]

    end = transcribe(api, in_process_run_mode, "gemini-single-end-times.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert api.get(f"/api/v1/history/{end['task_uuid']}/download/srt").text == (
        "1\n00:00:00,500 --> 00:00:01,500\nおはよう。\n\n"
        "2\n00:00:01,750 --> 00:00:06,750\nはい。\n")


def test_single_file_failure_still_deletes_its_remote_file(api, in_process_run_mode, genai):
    genai.replies = [invalid_argument("音檔無法解碼")]

    end = transcribe(api, in_process_run_mode, "gemini-single-fail.wav")[-1]

    assert end["status_code"] == TaskStatus.FAILED
    assert "音檔無法解碼" in end["status_text"]
    assert (end["error_code"], end["error_message"]) == (
        ErrorCode.GEMINI_REQUEST_FAILED, "400 INVALID_ARGUMENT: 音檔無法解碼")
    assert genai.stored == {}


def test_reply_without_any_line_fails_but_its_usage_is_recorded(api, in_process_run_mode, genai):
    genai.replies = [Reply(text="")]

    end = transcribe(api, in_process_run_mode, "gemini-single-no-line.wav")[-1]

    assert end["status_code"] == TaskStatus.FAILED
    assert end["error_code"] == ErrorCode.NO_TRANSCRIPT
    record = history(api, "gemini-single-no-line.wav")
    assert record["status"] == TaskStatus.FAILED
    assert record["error_code"] == ErrorCode.NO_TRANSCRIPT
    assert record["total_tokens"] == 1200
    assert record["cost"] == pytest.approx(0.003)


def test_cancelling_a_running_task_stops_it_before_the_generation(
        api, in_process_run_mode, genai, gemini):
    name = "gemini-cancel.wav"
    polling, cancel_sent = threading.Event(), threading.Event()

    def sleep(seconds):
        polling.set()
        cancel_sent.wait(TIMEOUT)

    gemini.sleep = sleep
    genai.processing_polls = 3
    filename = upload(api, name)
    with api.websocket_connect(f"/api/v1/ws/{name}") as ws:
        ws.send_json({"filename": filename, "original_filename": name,
                      "provider": "Google", "model": MODEL, "source_lang": "ja"})
        assert polling.wait(TIMEOUT)
        assert api.post(f"/api/v1/transcription/{name}/cancel").json()["cancelled"] is True
        cancel_sent.set()
        end = receive_until(ws, TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)[-1]
    wait_until(lambda: not in_process_run_mode.is_alive(end["task_uuid"]))

    assert end["status_code"] == TaskStatus.CANCELLED
    assert genai.generated == []
    assert genai.stored == {}
    assert history(api, name)["status"] == TaskStatus.CANCELLED


def test_closing_while_gemini_processes_the_audio_uploads_nothing_more(
        api, in_process_run_mode, genai, gemini, monkeypatch):
    from app.core.config import get_settings

    name = "gemini-closing.wav"
    monkeypatch.setattr(get_settings(), "transcription_max_duration_seconds", 1)
    polling = threading.Event()

    def sleep(seconds):
        polling.set()
        run_mode.wait(TIMEOUT)

    def close():
        wait_until(lambda: not in_process_run_mode.is_alive(task_uuid))

    gemini.sleep = sleep
    genai.processing_polls = 1
    filename = upload(api, name)
    with run_mode_with(close=close), api.websocket_connect(f"/api/v1/ws/{name}") as ws:
        ws.send_json({"filename": filename, "original_filename": name,
                      "provider": "Google", "model": MODEL, "source_lang": "ja"})
        task_uuid = ws.receive_json()["task_uuid"]
        assert polling.wait(TIMEOUT)
        run_mode.close()

    assert len(genai.display_names) == 1
    assert genai.stored == {}
    assert history(api, name)["error_code"] == ErrorCode.INTERRUPTED


def test_single_file_is_retried_after_a_transient_error(
        api, in_process_run_mode, genai, quick_transient_retries):
    genai.replies = [unavailable(), Reply(text="[00:01.00]おはよう。")]

    messages = transcribe(api, in_process_run_mode, "gemini-single-transient.wav")

    assert TaskStatus.FAILED not in [m["status_code"] for m in messages]
    assert messages[-1]["status_code"] == TaskStatus.COMPLETED
    assert "おはよう。" in messages[-1]["result"]["transcripts"]["srt"]
    assert history(api, "gemini-single-transient.wav")["status"] == TaskStatus.COMPLETED
    assert genai.stored == {}


def test_single_file_prompt_with_braces_reaches_gemini_as_written(
        api, in_process_run_mode, genai, saved_prompt_template):
    saved_prompt_template("Google", JSON_TEMPLATE)
    genai.replies = [Reply(text="[00:01.00]おはよう。")]

    end = transcribe(api, in_process_run_mode, "gemini-single-braces.wav",
                     prompt="人名照寫：{佐藤}、{source_lang}", source_lang="ja-JP")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert genai.prompts == [JSON_TEMPLATE_SENT + "\n\n人名照寫：{佐藤}、{source_lang}"]


def test_the_task_records_its_environment_and_the_prompt_gemini_received(
        api, in_process_run_mode, genai, saved_prompt_template, db_session):
    saved_prompt_template("Google", JSON_TEMPLATE)
    genai.replies = [Reply(text="[00:01.00]おはよう。", model_version="gemini-4-hydrogen-002")]

    end = transcribe(api, in_process_run_mode, "gemini-environment.wav",
                     prompt="人名照寫：{佐藤}", source_lang="ja-JP")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    record = task_record(db_session, end["task_uuid"])
    assert record.sent_prompt == genai.prompts[0] == JSON_TEMPLATE_SENT + "\n\n人名照寫：{佐藤}"
    assert record.user_supplied_text_attached is False
    environment = json.loads(record.transcription_environment)
    assert (environment["app_version"], environment["provider"], environment["model"]) == (
        APP_VERSION, "google", MODEL)
    assert environment["model_revisions"] == {}
    assert environment["gpu"] is None
    assert environment["model_versions"] == ["gemini-4-hydrogen-002"]


def test_a_gemini_task_does_not_ask_torch_about_the_gpu(
        api, in_process_run_mode, genai, db_session, monkeypatch):
    torch = MagicMock()
    monkeypatch.setitem(sys.modules, "torch", torch)

    end = transcribe(api, in_process_run_mode, "gemini-no-gpu-query.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert json.loads(task_record(db_session, end["task_uuid"]).transcription_environment)["gpu"] is None
    assert torch.cuda.mock_calls == []


def test_a_gemini_task_does_not_keep_the_computer_awake(api, in_process_run_mode, genai, system_power):
    genai.replies = [Reply(text="[00:01.00]おはよう。")]

    end = transcribe(api, in_process_run_mode, "gemini-not-kept-awake.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert system_power.reasons == []


def test_the_log_file_still_has_no_prompt(api, in_process_run_mode, genai, log_file):
    end = transcribe(api, in_process_run_mode, "gemini-prompt-not-logged.wav",
                     prompt="王小明的會議，人名照寫")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert "王小明的會議" in genai.prompts[0]
    assert "王小明的會議" not in log_file()


USER_TEXT = "おはよう。\nこんにちは。"


def test_user_text_reaches_gemini_and_only_timestamps_are_asked_for(
        api, in_process_run_mode, genai, saved_prompt_template):
    saved_prompt_template("Google", JSON_TEMPLATE)
    genai.replies = [Reply(text="[00:00.50]おはよう。\n[00:03.00]こんにちは。")]

    end = transcribe(api, in_process_run_mode, "gemini-user-text.wav",
                     user_supplied_text=USER_TEXT)[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert genai.prompts == [build_user_text_prompt(USER_TEXT, source_lang="ja")]
    assert "こんにちは。" in end["result"]["transcripts"]["srt"]
    assert genai.stored == {}


def test_user_text_is_sent_but_only_its_attachment_is_recorded(
        api, in_process_run_mode, genai, db_session, log_file):
    genai.replies = [Reply(text="[00:00.50]おはよう。\n[00:03.00]こんにちは。")]

    end = transcribe(api, in_process_run_mode, "gemini-user-text-recorded.wav",
                     user_supplied_text=USER_TEXT, prompt="說話者是兩位主持人")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    record = task_record(db_session, end["task_uuid"])
    assert genai.prompts == [build_user_text_prompt(
        USER_TEXT, source_lang="ja", supplement="說話者是兩位主持人")]
    assert record.sent_prompt == genai.prompts[0].replace(USER_TEXT, USER_TEXT_OMITTED)
    for sentence in USER_TEXT.splitlines():
        assert sentence not in record.sent_prompt
        assert sentence not in log_file()
    assert "說話者是兩位主持人" in record.sent_prompt
    assert record.user_supplied_text_attached is True


def test_user_text_with_audio_longer_than_a_single_pass_is_not_uploaded(
        api, in_process_run_mode, genai, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "long_audio_split_threshold_seconds", 3)

    end = transcribe(api, in_process_run_mode, "gemini-user-text-long.wav",
                     user_supplied_text=USER_TEXT)[-1]

    assert end["status_code"] == TaskStatus.FAILED
    assert end["error_code"] == ErrorCode.UNSUPPORTED_REQUEST
    assert genai.display_names == []
    assert genai.prompts == []


@pytest.fixture
def three_chunks(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "long_audio_split_threshold_seconds", 3)


def stored(api: TestClient, task_uuid: str) -> list[tuple]:
    segments = api.get(f"/api/v1/transcripts/{task_uuid}").json()["segments"]
    return [(next(i for i, (lo, hi) in enumerate(VOICED) if lo - 0.5 <= s["start"] <= hi + 0.5),
             s["speaker"], s["text"]) for s in segments]


def test_chunked_transcription_records_the_one_prompt_the_task_built(
        api, in_process_run_mode, genai, three_chunks, db_session):
    genai.replies = [Reply(text="[00:00.50]おはよう。", model_version="gemini-4-hydrogen-002"),
                     Reply(text="[00:00.50]こんにちは。", model_version="gemini-4-hydrogen-002"),
                     Reply(text="[00:01.00]またね。", model_version="gemini-4-hydrogen-003")]

    end = transcribe(api, in_process_run_mode, "gemini-chunks-prompt.wav", prompt="人名照寫")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    record = task_record(db_session, end["task_uuid"])
    assert len(genai.prompts) == 3 and len(set(genai.prompts)) == 1
    assert record.sent_prompt == genai.prompts[0]
    assert json.loads(record.transcription_environment)["model_versions"] == [
        "gemini-4-hydrogen-002", "gemini-4-hydrogen-003"]


def test_chunk_without_any_line_is_skipped_and_the_others_are_kept(
        api, in_process_run_mode, genai, three_chunks):
    genai.replies = [Reply(text="[00:00.50]おはよう。"), Reply(text=""),
                     Reply(text="[00:01.00]またね。\n[00:01.80]")]

    end = transcribe(api, in_process_run_mode, "gemini-chunks-gap.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert stored(api, end["task_uuid"]) == [(0, None, "おはよう。"), (2, None, "またね。")]
    last = api.get(f"/api/v1/transcripts/{end['task_uuid']}").json()["segments"][-1]
    assert last["start"] + 0.7 < last["end"] < VOICED[2][1] + 0.5


TONE_A, TONE_B = 400, 700
TWO_SPEAKERS = [(0.0, 1.5, TONE_A), (1.5, 3.0, TONE_B), (7.0, 8.5, TONE_B), (8.5, 10.0, TONE_A)]


@pytest.fixture
def two_chunks(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "long_audio_split_threshold_seconds", 4)


def speakers(api: TestClient, task_uuid: str) -> list[tuple]:
    return [(s["speaker"], s["text"]) for s in stored_segments(api, task_uuid)]


def transcribe_two_speakers(api: TestClient, run_mode, genai: FakeGenaiClient, name: str) -> list[dict]:
    genai.replies = [
        Reply(text="[00:00.00]Speaker 1: おはよう。\n[00:01.50]Speaker 2: こんにちは。\n[00:03.00]"),
        Reply(text="[00:00.30]Speaker 1: はい。\n[00:01.80]Speaker 2: またね。\n[00:03.30]"),
    ]
    return transcribe(api, run_mode, name, speaker_count=2, voiced=TWO_SPEAKERS)


def test_speaker_numbers_follow_the_voice_across_chunks(
        api, in_process_run_mode, genai, embedder, two_chunks):
    messages = transcribe_two_speakers(api, in_process_run_mode, genai, "gemini-chunks-speakers.wav")

    end = messages[-1]
    assert end["status_code"] == TaskStatus.COMPLETED
    assert len(genai.prompts) == 2
    assert all("整份音檔共有 2 位說話者" in prompt and "這一段不一定每一位都出現" in prompt
               for prompt in genai.prompts)
    assert speakers(api, end["task_uuid"]) == [
        ("S0", "おはよう。"), ("S1", "こんにちは。"), ("S1", "はい。"), ("S0", "またね。")]
    assert "對齊說話者中" in [m["status_text"] for m in messages]
    assert embedder.opened == 1
    assert [spans for _, spans in embedder.calls] == [
        ((0.0, 1.5),), ((1.5, 3.0),), ((0.3, 1.8),), ((1.8, 3.3),)]


def test_without_the_embedder_later_chunks_get_new_numbers(
        api, in_process_run_mode, genai, embedder, two_chunks):
    embedder.open_error = OSError("連不上 Hugging Face")

    messages = transcribe_two_speakers(api, in_process_run_mode, genai, "gemini-chunks-no-embedder.wav")

    end = messages[-1]
    assert end["status_code"] == TaskStatus.COMPLETED
    assert speakers(api, end["task_uuid"]) == [
        ("S0", "おはよう。"), ("S1", "こんにちは。"), ("S2", "はい。"), ("S3", "またね。")]
    assert "說話者對齊失敗" in [m["status_text"] for m in messages]


def test_first_use_of_the_embedder_is_shown(api, in_process_run_mode, genai, embedder, two_chunks):
    embedder.notice = "下載 CAM++ 中（約 30 MB）"

    messages = transcribe_two_speakers(api, in_process_run_mode, genai, "gemini-chunks-first-use.wav")

    assert messages[-1]["status_code"] == TaskStatus.COMPLETED
    assert "下載 CAM++ 中（約 30 MB）" in [m["status_text"] for m in messages]


def test_audio_sent_in_one_request_needs_no_embedder(api, in_process_run_mode, genai, embedder):
    genai.replies = [Reply(text="[00:00.50]Speaker 1: おはよう。\n[00:03.00]Speaker 2: こんにちは。")]

    end = transcribe(api, in_process_run_mode, "gemini-one-request-speakers.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert speakers(api, end["task_uuid"]) == [("S0", "おはよう。"), ("S1", "こんにちは。")]
    assert embedder.opened == 0


def test_task_fails_only_when_no_chunk_has_any_line(
        api, in_process_run_mode, genai, three_chunks, monkeypatch):
    # 每一段都長過切段重試的下限（調成 1 秒），也不切段重試
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "transcription_max_duration_seconds", 1)
    genai.replies = [Reply(text=""), Reply(text="這段聽不出任何語音。"), Reply(text="[00:01.00]")]

    end = transcribe(api, in_process_run_mode, "gemini-chunks-empty.wav")[-1]

    assert end["status_code"] == TaskStatus.FAILED
    assert "Gemini 的回應沒有任何帶時間戳的文字" in end["status_text"]
    assert "Gemini 的回應沒有任何帶時間戳的文字" in history(
        api, "gemini-chunks-empty.wav")["error_message"]


@pytest.mark.parametrize("service_tier", ["standard", "flex"])
def test_a_chunk_gemini_never_answers_is_not_sent_again_whole_or_in_halves(
        api, in_process_run_mode, genai, three_chunks, monkeypatch, service_tier):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "transcription_max_duration_seconds", 1)
    name = f"gemini-chunks-no-answer-{service_tier}.wav"
    genai.replies = [Reply(text="[00:00.50]おはよう。"), httpx.ReadTimeout("The read operation timed out")]

    end = transcribe(api, in_process_run_mode, name, service_tier=service_tier)[-1]

    assert genai.generated == [service_tier] * 2
    assert (end["status_code"], end["error_code"]) == (TaskStatus.FAILED, ErrorCode.NETWORK)
    assert end["error_message"].startswith("分段轉錄的第 2 段（")
    assert end["error_message"].endswith("）：Gemini 一直沒有回應。這一次可能已經計費，所以沒有自動重送")
    assert history(api, name)["total_tokens"] == 1200
