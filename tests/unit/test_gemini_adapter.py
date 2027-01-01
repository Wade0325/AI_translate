import json
import socket
import threading
from contextlib import suppress

import httpx
import numpy as np
import pytest
import soundfile as sf
from google.genai import types

from app.core.error_codes import ErrorCode, MaybeBilledError
from app.exceptions import GeminiPermanentError, GeminiTransientError, TranscriptionCancelledError
from app.provider.base import ProgressAndCancel, TranscribeRequest
from app.provider.google.gemini import GeminiClient
from app.provider.google.provider import FLEX_MAX_RETRIES, GeminiProvider
from app.runtime import run_mode
from tests.support.fake_gemini_api import FakeGeminiApi
from tests.support.fake_genai import (
    Blocked,
    FakeGenaiClient,
    Reply,
    disconnected,
    invalid_argument,
    rate_limited,
    server_error,
    unavailable,
)

MODEL = "gemini-4-hydrogen"
PROGRESS = ProgressAndCancel(report=lambda text: None, cancel_requested=lambda: False)


@pytest.fixture
def genai():
    return FakeGenaiClient()


@pytest.fixture
def gemini(genai):
    return GeminiProvider(MODEL, client=genai, sleep=lambda seconds: None)


@pytest.fixture
def google():
    return FakeGeminiApi()


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "voice.wav"
    path.write_bytes(b"RIFF fake wav")
    return path


def over_http(google: FakeGeminiApi, model: str = MODEL) -> GeminiProvider:
    return GeminiProvider(model, client=google.client(), sleep=lambda seconds: None)


def request(**overrides) -> TranscribeRequest:
    return TranscribeRequest(model=MODEL, prompt="請轉錄這段音檔", **overrides)


def transcript(result) -> list[tuple]:
    return [(s["start"], s["speaker"], s["text"]) for s in result.segments]


def test_lists_no_preview_models():
    previews = [model for model in GeminiProvider.capabilities() if "preview" in model]

    assert not previews, f"Gemini 的模型清單有 preview 模型：{previews}"


class TestTranscribe:
    def test_returns_transcript_and_usage(self, gemini, genai, audio):
        genai.replies = [Reply(text="[00:01.00]こんにちは", input_tokens=1000, output_tokens=200)]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert result.success
        assert transcript(result) == [(1.0, None, "こんにちは")]
        assert (result.input_tokens, result.output_tokens, result.total_tokens) == (1000, 200, 1200)
        assert result.service_tier_used == "standard"

    def test_the_model_version_the_response_names_is_reported(self, gemini, genai, audio):
        genai.replies = [Reply(model_version="gemini-4-hydrogen-002")]

        assert gemini.transcribe(audio, request(), PROGRESS).model_versions == ["gemini-4-hydrogen-002"]

    def test_waits_until_gemini_has_processed_the_upload(self, gemini, genai, audio):
        genai.processing_polls = 3

        assert gemini.transcribe(audio, request(), PROGRESS).success

    def test_blocked_response_is_a_failure(self, gemini, genai, audio):
        genai.replies = [Blocked()]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert not result.success
        assert "PROHIBITED_CONTENT" in result.text
        assert result.error_code == ErrorCode.GEMINI_BLOCKED


class TestLrcIsParsedOnce:
    def test_each_timestamped_line_is_a_segment_and_other_lines_are_dropped(
            self, gemini, genai, audio):
        genai.replies = [Reply(text=(
            "```lrc\n"
            "[00:01.500]おはよう。\n"
            "這一行沒有時間戳\n"
            "\n"
            "[01:02.25]こんにちは。\n"
            "[01:05]またね。\n"
            "```"))]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert transcript(result) == [
            (1.5, None, "おはよう。"), (62.25, None, "こんにちは。"), (65.0, None, "またね。")]
        assert result.text == ""

    def test_lines_break_only_at_newlines(self, gemini, genai, audio):
        genai.replies = [Reply(text="[00:01.00]おはよう\u2028ございます。\r\n[00:02.00]はい。\r\n")]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert transcript(result) == [(1.0, None, "おはよう\u2028ございます。"), (2.0, None, "はい。")]

    def test_timestamp_may_have_hours(self, gemini, genai, audio):
        genai.replies = [Reply(text="[00:00:01.500]おはよう。\n[01:02:03.25]またね。")]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert transcript(result) == [(1.5, None, "おはよう。"), (3723.25, None, "またね。")]

    @pytest.mark.parametrize("first, second", [
        ("Speaker 1:", "Speaker 2:"),
        ("Speaker A:", "Speaker B:"),
        ("Speaker 1：", "Speaker 2："),
    ], ids=["numbers", "letters", "full-width-colon"])
    def test_speaker_codes_become_speaker_ids(self, gemini, genai, audio, first, second):
        genai.replies = [Reply(text=(
            f"[00:01.00]{first} おはよう。\n"
            f"[00:02.00]{second} こんにちは。\n"
            f"[00:03.00]{first} またね。\n"
            "[00:04.00][拍手]"))]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert transcript(result) == [
            (1.0, "S0", "おはよう。"), (2.0, "S1", "こんにちは。"), (3.0, "S0", "またね。"),
            (4.0, None, "[拍手]")]

    def test_code_before_the_timestamp_and_list_markers(self, gemini, genai, audio):
        genai.replies = [Reply(text=(
            "Speaker 1: [00:01.00]おはよう。\n"
            "- [00:02.00]Speaker 2: こんにちは。\n"
            "  * Speaker 1: [00:03.00] またね。\n"
            "• [00:04.00]はい。"))]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert transcript(result) == [
            (1.0, "S0", "おはよう。"), (2.0, "S1", "こんにちは。"), (3.0, "S0", "またね。"),
            (4.0, None, "はい。")]

    @pytest.mark.parametrize("code, variant", [
        ("Speaker 1:", "speaker 1:"),
        ("Speaker 1:", "SPEAKER 1:"),
        ("Speaker 1:", "**Speaker 1:**"),
        ("Speaker 1:", "**Speaker 1**:"),
        ("Speaker 1:", "Speaker 01:"),
        ("Speaker 1:", "Speaker １:"),
        ("Speaker A:", "speaker a:"),
    ], ids=["lower", "upper", "bold", "bold-before-colon", "leading-zero", "full-width-digit",
            "lower-letter"])
    def test_variants_of_a_code_are_the_same_speaker(self, gemini, genai, audio, code, variant):
        genai.replies = [Reply(text=(
            f"[00:01.00]{code} おはよう。\n"
            "[00:02.00]Speaker 9: はい。\n"
            f"[00:03.00]{variant} またね。"))]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert transcript(result) == [
            (1.0, "S0", "おはよう。"), (2.0, "S1", "はい。"), (3.0, "S0", "またね。")]

    def test_words_that_only_look_like_a_code_stay_in_the_text(self, gemini, genai, audio):
        genai.replies = [Reply(text="[00:01.00]Speakers: are loud.\n[00:02.00]Speaker1: はい。")]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert transcript(result) == [(1.0, None, "Speakers: are loud."), (2.0, "S0", "はい。")]

    def test_speaker_ids_follow_the_order_codes_first_appear(self, gemini, genai, audio):
        genai.replies = [Reply(text=(
            "[00:01.00]Speaker 2: おはよう。\n"
            "[00:02.00]Speaker 0: はい。\n"
            "[00:03.00]Speaker 2: またね。"))]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert transcript(result) == [
            (1.0, "S0", "おはよう。"), (2.0, "S1", "はい。"), (3.0, "S0", "またね。")]

    def test_line_without_text_is_dropped(self, gemini, genai, audio):
        genai.replies = [Reply(text=(
            "[00:01.00]Speaker 1: おはよう。\n"
            "[00:02.00]\n"
            "[00:03.00]Speaker 3: \n"
            "[00:04.00]Speaker 2: はい。"))]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert transcript(result) == [(1.0, "S0", "おはよう。"), (4.0, "S1", "はい。")]

    def test_end_time_only_from_a_timestamp_line_right_after_the_text(self, gemini, genai, audio):
        genai.replies = [Reply(text=(
            "[00:01.00]おはよう。\n"
            "\n"
            "[00:02.50]\n"
            "[00:03.00]\n"
            "[00:04.00]はい。\n"
            "[00:03.50]\n"
            "[00:06.00]またね。\n"
            "（笑い）\n"
            "[00:07.00]"))]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert [(s["text"], s["end"]) for s in result.segments] == [
            ("おはよう。", 2.5), ("はい。", None), ("またね。", None)]

    @pytest.mark.parametrize("reason, code", [
        (types.FinishReason.SAFETY, ErrorCode.GEMINI_BLOCKED),
        (types.FinishReason.RECITATION, ErrorCode.GEMINI_BLOCKED),
        (types.FinishReason.MAX_TOKENS, ErrorCode.NO_TRANSCRIPT),
    ])
    def test_empty_response_that_stopped_early_is_a_failure(
            self, gemini, genai, audio, reason, code):
        genai.replies = [Reply(text="", finish_reason=reason)]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert not result.success
        assert reason.name in result.text
        assert result.error_code == code

    def test_dropped_lines_are_logged_as_a_count_without_their_content(
            self, gemini, genai, audio, app_log):
        genai.replies = [Reply(text=(
            "```lrc\n"
            "[00:01.00]おはよう。\n"
            "秘密の話\n"
            "\n"
            "[00:02.00]Speaker 3:\n"
            "```"))]

        gemini.transcribe(audio, request(), PROGRESS)

        assert any("丟掉 4 行" in message for message in app_log)
        assert not any("秘密の話" in message for message in app_log)

    @pytest.mark.parametrize("text", [
        "",
        "這段音檔聽不出任何語音。",
        "[00:05.00]\n[00:06.00]Speaker 1:",
    ], ids=["empty", "no-timestamps", "no-text"])
    def test_response_without_any_line_has_no_segments(self, gemini, genai, audio, text):
        genai.replies = [Reply(text=text, input_tokens=1000, output_tokens=200)]

        result = gemini.transcribe(audio, request(), PROGRESS)

        assert result.success
        assert result.segments == []
        assert "沒有任何帶時間戳" in result.text
        assert result.total_tokens == 1200


def cancellable() -> tuple[threading.Event, ProgressAndCancel]:
    cancel = threading.Event()
    return cancel, ProgressAndCancel(report=lambda text: None, cancel_requested=cancel.is_set)


class TestCancel:
    def test_cancelled_before_upload_sends_nothing(self, gemini, genai, audio):
        cancel, progress = cancellable()
        cancel.set()

        with pytest.raises(TranscriptionCancelledError):
            gemini.transcribe(audio, request(), progress)

        assert genai.stored == {}
        assert genai.generated == []

    def test_cancelled_while_gemini_processes_the_upload_stops_waiting(self, genai, audio):
        cancel, progress = cancellable()
        gemini = GeminiProvider(MODEL, client=genai, sleep=lambda seconds: cancel.set())
        genai.processing_polls = 3

        with pytest.raises(TranscriptionCancelledError):
            gemini.transcribe(audio, request(), progress)
        assert [f.state for f in genai.stored.values()] == [types.FileState.PROCESSING]
        assert genai.generated == []

        gemini.release()
        assert genai.stored == {}

    @pytest.mark.parametrize("service_tier", [None, "flex"], ids=["standard", "flex"])
    def test_cancelled_after_the_upload_sends_no_generation(
            self, gemini, genai, audio, service_tier):
        progress = ProgressAndCancel(report=lambda text: None,
                                     cancel_requested=lambda: bool(genai.stored))

        with pytest.raises(TranscriptionCancelledError):
            gemini.transcribe(audio, request(service_tier=service_tier), progress)

        assert genai.generated == []

    def test_waiting_for_gemini_to_process_the_audio_stops_when_the_app_closes(
            self, genai, audio, in_process_run_mode):
        genai.processing_polls = 1
        run_mode.close()

        with pytest.raises(run_mode.RunModeClosedError):
            GeminiProvider(MODEL, client=genai).transcribe(audio, request(), PROGRESS)

        assert genai.generated == []

    def test_cancelled_while_waiting_to_retry_flex_sends_nothing_more(self, genai, audio):
        cancel, progress = cancellable()
        gemini = GeminiProvider(MODEL, client=genai, sleep=lambda seconds: cancel.set())
        genai.replies = [unavailable()]

        with pytest.raises(TranscriptionCancelledError):
            gemini.transcribe(audio, request(service_tier="flex"), progress)

        assert genai.generated == ["flex"]

    def test_cancelled_during_the_last_flex_attempt_does_not_fall_back_to_standard(
            self, gemini, genai, audio):
        genai.overloaded = {"flex"}
        progress = ProgressAndCancel(
            report=lambda text: None,
            cancel_requested=lambda: len(genai.generated) == FLEX_MAX_RETRIES)

        with pytest.raises(TranscriptionCancelledError):
            gemini.transcribe(audio, request(service_tier="flex"), progress)

        assert genai.generated == ["flex"] * FLEX_MAX_RETRIES


def processing_failed(genai):
    genai.processing_polls = 1
    genai.processing_fails = True


class TestRemoteFilesAreDeletedWhenTheTaskEnds:
    @pytest.mark.parametrize("setup", [
        lambda genai: None,
        lambda genai: genai.replies.append(Blocked()),
        lambda genai: genai.replies.append(invalid_argument()),
        processing_failed,
    ], ids=["succeeded", "blocked", "error", "processing-failed"])
    def test_release_deletes_every_uploaded_file(self, gemini, genai, audio, setup):
        gemini.transcribe(audio, request(), PROGRESS)
        setup(genai)
        with suppress(GeminiPermanentError):
            gemini.transcribe(audio, request(), PROGRESS)
        assert len(genai.stored) == 2

        gemini.release()

        assert genai.stored == {}

    @pytest.fixture
    def with_100_files(self, genai, tmp_path):
        gemini = GeminiProvider(MODEL, client=genai, clock=lambda: genai.waited)
        for i in range(100):
            gemini.upload(audio_file(tmp_path, f"{i}.wav"))
        return gemini

    def test_all_the_files_share_one_minute_when_gemini_never_answers(self, genai, with_100_files):
        genai.silent = {"files.delete"}

        with_100_files.release()

        assert genai.waited <= 60

    def test_every_file_is_deleted_as_long_as_gemini_answers(self, genai, with_100_files):
        genai.answer_seconds = 5

        with_100_files.release()

        assert genai.stored == {}


class TestFlex:
    def test_retries_retryable_errors_with_growing_waits(self, genai, audio):
        waits = []
        gemini = GeminiProvider(MODEL, client=genai, sleep=waits.append)
        genai.replies = [unavailable(), rate_limited(), Reply()]

        result = gemini.transcribe(audio, request(service_tier="flex"), PROGRESS)

        assert result.success
        assert result.service_tier_used == "flex"
        assert len(waits) == 2 and 0 < waits[0] < waits[1]

    def test_falls_back_to_standard_when_flex_stays_unavailable(self, gemini, genai, audio):
        genai.overloaded = {"flex"}

        result = gemini.transcribe(audio, request(service_tier="flex"), PROGRESS)

        assert result.success
        assert result.service_tier_used == "standard"

    @pytest.mark.parametrize("error", [invalid_argument(), httpx.ConnectTimeout("timed out")],
                             ids=["400", "never-connected"])
    def test_other_flex_errors_fall_back_without_retrying(self, gemini, genai, audio, error):
        genai.replies = [error, Reply()]

        result = gemini.transcribe(audio, request(service_tier="flex"), PROGRESS)

        assert result.service_tier_used == "standard"

    def test_transient_when_standard_is_unavailable_too(self, gemini, genai, audio):
        genai.overloaded = {"flex", "standard"}
        with pytest.raises(GeminiTransientError):
            gemini.transcribe(audio, request(service_tier="flex"), PROGRESS)

    @pytest.mark.parametrize("reply, tier_header, reported", [
        (Reply(), True, "flex"),
        (Reply(served="standard"), True, "standard"),
        (Reply(), False, "flex"),
    ], ids=["served-flex", "api-downgraded", "no-header"])
    def test_reports_the_processing_mode_actually_used(
            self, gemini, genai, audio, reply, tier_header, reported):
        genai.replies = [reply]
        genai.tier_header = tier_header

        result = gemini.transcribe(audio, request(service_tier="flex"), PROGRESS)

        assert result.service_tier_used == reported


class TestCacheWritesAreTurnedOff:
    @pytest.mark.parametrize("service_tier", [None, "flex"], ids=["standard", "flex"])
    def test_gemini_4_requests_turn_them_off(self, google, audio, service_tier):
        gemini = over_http(google, "gemini-4-hydrogen")

        assert gemini.transcribe(audio, request(service_tier=service_tier), PROGRESS).success

        [sent] = google.sent_to(":generateContent")
        assert sent["cacheControl"] == {"mode": "OFF"}

    @pytest.mark.parametrize("model", ["gemini-3.8-flash", "gemini-3.5-flash-lite"])
    def test_older_models_do_not_bill_them_and_may_not_know_the_field(self, google, audio, model):
        gemini = over_http(google, model)

        assert gemini.transcribe(audio, TranscribeRequest(model=model, prompt="請轉錄"), PROGRESS).success

        [sent] = google.sent_to(":generateContent")
        assert "cacheControl" not in sent

    def test_a_batch_goes_without_the_field_because_gemini_rejects_it(self, google, tmp_path):
        submit(over_http(google, "gemini-4-hydrogen"), tmp_path, ["轉錄 A", "轉錄 B"])

        [sent] = google.sent_to(":batchGenerateContent")
        assert len(sent["batch"]["inputConfig"]["requests"]["requests"]) == 2
        assert "cacheControl" not in json.dumps(sent)


class TestErrors:
    @pytest.mark.parametrize("error", [unavailable(), rate_limited()], ids=["503", "429"])
    def test_transient_errors_are_reported_as_transient(self, gemini, genai, audio, error):
        genai.replies = [error]
        with pytest.raises(GeminiTransientError):
            gemini.transcribe(audio, request(), PROGRESS)

    def test_transient_upload_error_is_reported_as_transient(self, gemini, genai, audio):
        genai.failing["files.upload"] = rate_limited()
        with pytest.raises(GeminiTransientError):
            gemini.transcribe(audio, request(), PROGRESS)

    @pytest.mark.parametrize("error, suggested", [
        (rate_limited(retry_delay="37s"), 37.0),
        (rate_limited(retry_delay="1.500s"), 1.5),
        (unavailable(retry_after="30"), 30.0),
    ], ids=["retry-info", "retry-info-fraction", "retry-after-header"])
    def test_transient_error_carries_the_suggested_wait(
            self, gemini, genai, audio, error, suggested):
        genai.replies = [error]
        with pytest.raises(GeminiTransientError) as raised:
            gemini.transcribe(audio, request(), PROGRESS)
        assert raised.value.retry_after == suggested

    def test_suggested_wait_on_an_upload_error_too(self, gemini, genai, audio):
        genai.failing["files.upload"] = rate_limited(retry_delay="20s")
        with pytest.raises(GeminiTransientError) as raised:
            gemini.transcribe(audio, request(), PROGRESS)
        assert raised.value.retry_after == 20.0

    @pytest.mark.parametrize("error", [unavailable(), rate_limited()], ids=["503", "429"])
    def test_transient_error_without_a_suggestion_carries_none(self, gemini, genai, audio, error):
        genai.replies = [error]
        with pytest.raises(GeminiTransientError) as raised:
            gemini.transcribe(audio, request(), PROGRESS)
        assert raised.value.retry_after is None

    @pytest.mark.parametrize("error, reason", [
        (unavailable(), "503 UNAVAILABLE"),
        (rate_limited(retry_delay="37s"), "429 RESOURCE_EXHAUSTED"),
    ], ids=["503", "429"])
    def test_transient_error_carries_a_short_reason(self, gemini, genai, audio, error, reason):
        genai.replies = [error]
        with pytest.raises(GeminiTransientError) as raised:
            gemini.transcribe(audio, request(), PROGRESS)
        assert raised.value.reason == reason

    def test_other_errors_are_permanent(self, gemini, genai, audio):
        genai.replies = [invalid_argument("API key not valid.")]
        with pytest.raises(GeminiPermanentError, match="API key not valid"):
            gemini.transcribe(audio, request(), PROGRESS)

    @pytest.mark.parametrize("error", [disconnected(), server_error()], ids=["disconnected", "500"])
    def test_a_lost_request_gemini_may_have_billed_is_not_transient(
            self, gemini, genai, audio, tmp_path, error):
        genai.replies = [error]
        with pytest.raises(GeminiPermanentError):
            gemini.transcribe(audio, request(), PROGRESS)

        genai.failing["batches.create"] = error
        with pytest.raises(GeminiPermanentError):
            submit(gemini, tmp_path, ["轉錄 A"])


class TestTimeLimits:
    @pytest.mark.parametrize("service_tier", [None, "flex"], ids=["standard", "flex"])
    def test_a_generation_gemini_never_answers_is_sent_once(self, google, audio, service_tier):
        google.silent = ":generateContent"

        with pytest.raises(MaybeBilledError, match="可能已經計費"):
            over_http(google).transcribe(audio, request(service_tier=service_tier), PROGRESS)

        assert len(google.sent_to(":generateContent")) == 1

    def test_a_batch_gemini_never_answers_is_submitted_once(self, google, tmp_path):
        google.silent = ":batchGenerateContent"

        with pytest.raises(MaybeBilledError, match="可能已經計費"):
            submit(over_http(google), tmp_path, ["轉錄 A"])

        assert google.limits(":batchGenerateContent") == [20 * 60]

    @pytest.mark.parametrize("service_tier", [None, "flex"], ids=["standard", "flex"])
    @pytest.mark.parametrize("length, limit", [(60, 16 * 60), (15 * 60, 20 * 60)])
    def test_a_generation_gets_more_time_for_longer_audio(
            self, google, tmp_path, service_tier, length, limit):
        audio = tmp_path / "silence.wav"
        sf.write(audio, np.zeros(length * 100), 100)

        over_http(google).transcribe(audio, request(service_tier=service_tier), PROGRESS)

        assert google.limits(":generateContent") == [limit]

    @pytest.mark.parametrize("addresses, most", [(8, 30), (16, 60)], ids=["ipv4", "with-ipv6"])
    def test_a_network_that_died_is_given_up_within_a_minute(self, monkeypatch, addresses, most):
        waited = []

        def connect(self, address):
            waited.append(self.gettimeout())
            raise TimeoutError("timed out")

        monkeypatch.setattr(socket.socket, "connect", connect)
        monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (f"192.0.2.{i}", port)) for i in range(addresses)])

        with pytest.raises(GeminiTransientError):
            GeminiProvider(MODEL, "not-a-key").poll_batch("batches/1")

        assert len(waited) == addresses
        assert sum(waited) <= most

    def test_an_unanswered_question_about_the_file_can_be_asked_again(self, google, audio):
        google.silent = "GET /v1beta/files/"

        with pytest.raises(GeminiTransientError):
            over_http(google).transcribe(audio, request(), PROGRESS)

    def test_asking_and_deleting_take_half_a_minute_at_most(self, google, tmp_path):
        gemini = over_http(google)
        gemini.poll_batch(submit(gemini, tmp_path, ["轉錄 A"]))
        gemini.release()

        assert google.limits("GET ") == [30, 30]
        assert google.limits("DELETE ") == [30]

    def test_the_connection_test_gives_up_after_half_a_minute(self, google, monkeypatch):
        google.silent = "GET /v1beta/models"
        connection = GeminiClient("not-a-key")
        monkeypatch.setattr(connection, "client", google.client())

        assert not connection.test_connection().success

        assert google.limits("GET ") == [30]

    @pytest.mark.parametrize("megabytes", [1, 20])
    def test_every_part_of_an_upload_has_time_enough_for_a_slow_line(self, google, tmp_path, megabytes):
        audio = tmp_path / "large.wav"
        audio.write_bytes(bytes(megabytes * 1024 * 1024))

        over_http(google).upload(audio)

        at_32_kb_per_second = [len(part.content) / (32 * 1024) for part in google.requests if "/upload/" in str(part.url)]
        assert sum(at_32_kb_per_second) >= megabytes * 32
        assert all(needed + 60 <= limit <= 6 * 60
                   for needed, limit in zip(at_32_kb_per_second, google.limits("/upload/"), strict=True))


def audio_file(tmp_path, name: str):
    path = tmp_path / name
    path.write_bytes(b"RIFF fake wav " + name.encode())
    return path


def submit(gemini, tmp_path, prompts) -> str:
    requests = [(gemini.upload(audio_file(tmp_path, f"{i}.wav")), prompt)
                for i, prompt in enumerate(prompts)]
    return gemini.submit_batch(requests, display_name="transcription-test")


class TestBatch:
    def test_polls_until_succeeded_with_one_result_per_request(self, gemini, genai, tmp_path):
        genai.batch_states = ["JOB_STATE_PENDING", "JOB_STATE_RUNNING", "JOB_STATE_SUCCEEDED"]
        name = submit(gemini, tmp_path, ["轉錄 A", "轉錄 B"])

        polls = [gemini.poll_batch(name) for _ in range(3)]

        assert [(p.state, p.done) for p in polls] == [
            ("JOB_STATE_PENDING", False),
            ("JOB_STATE_RUNNING", False),
            ("JOB_STATE_SUCCEEDED", True),
        ]
        final = polls[-1]
        assert final.succeeded
        assert [transcript(r) for r in final.results] == [
            [(0.0, None, "轉錄 A")], [(0.0, None, "轉錄 B")]]
        assert [(r.success, r.total_tokens, r.service_tier_used) for r in final.results] == [
            (True, 1200, "batch")] * 2
        assert [r.model_versions for r in final.results] == [[MODEL]] * 2

    def test_requests_ask_for_the_same_thinking_level_as_a_single_file(
            self, gemini, genai, tmp_path, audio):
        gemini.transcribe(audio, request(), PROGRESS)
        submit(gemini, tmp_path, ["轉錄 A", "轉錄 B"])

        single, *batched = genai.thinking
        assert single[1] is not None
        assert batched == [single, single]

    def test_each_request_numbers_its_own_speakers(self, gemini, genai, tmp_path):
        genai.batch_outcomes = {
            0: Reply(text="[00:01.00]Speaker 2: おはよう。"),
            1: Reply(text="[00:01.00]Speaker 1: はい。\n[00:02.00]Speaker 2: ええ。"),
        }

        results = gemini.poll_batch(submit(gemini, tmp_path, ["轉錄 A", "轉錄 B"])).results

        assert [transcript(r) for r in results] == [
            [(1.0, "S0", "おはよう。")], [(1.0, "S0", "はい。"), (2.0, "S1", "ええ。")]]

    @pytest.mark.parametrize("state", ["JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED"])
    def test_polls_until_failed(self, gemini, genai, tmp_path, state):
        genai.batch_states = ["JOB_STATE_RUNNING", state]
        name = submit(gemini, tmp_path, ["轉錄 A"])

        assert not gemini.poll_batch(name).done
        final = gemini.poll_batch(name)

        assert (final.state, final.done, final.succeeded, final.results) == (state, True, False, ())

    def test_failed_requests_are_reported_one_by_one(self, gemini, genai, tmp_path):
        genai.batch_outcomes = {0: types.JobError(code=3, message="音檔無法解碼"), 1: Blocked()}
        name = submit(gemini, tmp_path, ["轉錄 A", "轉錄 B", "轉錄 C"])

        results = gemini.poll_batch(name).results

        assert [r.success for r in results] == [False, False, True]
        assert "音檔無法解碼" in results[0].text
        assert "PROHIBITED_CONTENT" in results[1].text
        assert [r.error_code for r in results] == [
            ErrorCode.GEMINI_REQUEST_FAILED, ErrorCode.GEMINI_BLOCKED, None]
        assert transcript(results[2]) == [(0.0, None, "轉錄 C")]

    @pytest.mark.parametrize("operation", ["batches.create", "batches.get"])
    def test_transient_errors_are_reported_as_transient(self, gemini, genai, tmp_path, operation):
        genai.failing[operation] = unavailable()
        with pytest.raises(GeminiTransientError):
            gemini.poll_batch(submit(gemini, tmp_path, ["轉錄 A"]))

    @pytest.mark.parametrize("error", [
        disconnected(), httpx.ConnectError("getaddrinfo failed"), httpx.ReadTimeout("timed out"),
        server_error(), server_error(502, "BAD_GATEWAY"), server_error(504, "DEADLINE_EXCEEDED"),
    ], ids=["disconnected", "no-network", "timeout", "500", "502", "504"])
    def test_a_lost_poll_is_reported_as_transient(self, gemini, genai, tmp_path, error):
        genai.batch_states = [error, "JOB_STATE_SUCCEEDED"]
        name = submit(gemini, tmp_path, ["轉錄 A"])

        with pytest.raises(GeminiTransientError):
            gemini.poll_batch(name)

        assert gemini.poll_batch(name).succeeded

    def test_release_deletes_the_uploaded_files(self, gemini, genai, tmp_path):
        gemini.poll_batch(submit(gemini, tmp_path, ["轉錄 A", "轉錄 B"]))
        assert len(genai.stored) == 2

        gemini.release()

        assert genai.stored == {}
