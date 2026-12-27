import json
import os
import re
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import groupby
from pathlib import Path
from urllib.parse import unquote
from uuid import uuid4

import pytest
import soundfile as sf
from gevent import GreenletExit
from starlette.websockets import WebSocketDisconnect

from app.api.transcription import (
    QUEUED_TEXT,
    SUBMISSION_FAILED_TEXT,
    TASK_GONE,
    start_transcription_task_sync,
)
from app.core.default_prompt import build_prompt, build_user_text_prompt
from app.core.error_codes import ErrorCode
from app.core.task_status import TaskStatus
from app.core.version import APP_VERSION
from app.exceptions import TransientError
from app.provider import registry
from app.transcription.local import weights
from app.runtime import run_mode
from app.tasks import lifecycle
from tests.support.db_faults import writes_fail
from tests.support.fake_provider import FAKE_MODEL, Empty, Fail, Listen, ServedAs
from tests.support import fake_cpu
from tests.support.fake_torch import RTX_4080, fake_torch
from tests.support.run_modes import run_mode_with
from tests.support.synthetic_audio import VOICED, synthetic_audio
from tests.support.synthetic_video import stream_types
from tests.support.task_api import (
    dispatched,
    download,
    flat_times,
    leftovers,
    ping,
    receive,
    stored_segments,
    task_record,
    upload,
)
from tests.support.waiting import cancel_when_dispatched, wait_until

TIMEOUT = 30
TERMINAL = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}


@pytest.fixture
def settings():
    from app.core.config import get_settings
    return get_settings()


class RecordingRunMode:
    def __init__(self, inner):
        self._inner = inner
        self.revoked = []

    def revoke(self, task_id, terminate=False):
        self.revoked.append((task_id, terminate))
        self._inner.revoke(task_id, terminate)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class RevokesLost:
    def __init__(self, inner):
        self._inner = inner

    def revoke(self, task_id, terminate=False):
        pass

    def __getattr__(self, name):
        return getattr(self._inner, name)


class CancelFlagsDown:
    def __init__(self, inner):
        self._inner = inner

    def clear_cancel(self, task_id):
        raise ConnectionError("Redis 連不上")

    def __getattr__(self, name):
        return getattr(self._inner, name)


class FinishingHeld:
    def __init__(self, inner):
        self._inner = inner
        self.reached = threading.Event()
        self.release = threading.Event()

    def clear_cancel(self, task_id):
        self.reached.set()
        self.release.wait(TIMEOUT)
        self._inner.clear_cancel(task_id)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class DispatchHeld:
    def __init__(self, inner):
        self._inner = inner
        self.reached = threading.Event()
        self.release = threading.Event()

    def submit_transcription(self, task_id, task_params_dict, queue):
        self.reached.set()
        self.release.wait(TIMEOUT)
        self._inner.submit_transcription(task_id, task_params_dict, queue)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class DispatchFails:
    ERROR = "Redis 連不上：redis://:secret-password@localhost:6379"

    def __init__(self, inner):
        self._inner = inner

    def submit_transcription(self, task_id, task_params_dict, queue):
        raise ConnectionError(self.ERROR)

    def submit_batch(self, task_params_dict):
        raise ConnectionError(self.ERROR)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class HandedOverWithAnError:
    def __init__(self, inner, started: threading.Event):
        self._inner = inner
        self._started = started

    def submit_transcription(self, task_id, task_params_dict, queue):
        self._inner.submit_transcription(task_id, task_params_dict, queue)
        self._started.wait(TIMEOUT)
        raise ConnectionError("Redis 沒有回應")

    def __getattr__(self, name):
        return getattr(self._inner, name)


@pytest.fixture
def run_mode_spy(in_process_run_mode):
    from app.runtime import run_mode

    spy = RecordingRunMode(in_process_run_mode)
    previous = run_mode.use(spy)
    yield spy
    in_process_run_mode.close(wait=True)
    run_mode.use(previous)


@pytest.fixture
def api(api, run_mode_spy, fake):
    return api


def receive_until_terminal(ws) -> list[dict]:
    messages = []
    while True:
        message = receive(ws)
        messages.append(message)
        if message["status_code"] in TERMINAL:
            return messages


def submit(ws, filename: str, provider: str = "fake", model: str = FAKE_MODEL,
           original_filename: str | None = None, **fields):
    ws.send_json({
        "filename": filename,
        "original_filename": original_filename or filename,
        "provider": provider,
        "model": model,
        "source_lang": "ja",
        **fields,
    })


def transcribe(api, file_uid: str, name: str = "voice.wav", voiced=VOICED,
               length: float | None = None, **fields) -> list[dict]:
    filename = upload(api, name, voiced, length)
    with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws:
        submit(ws, filename, original_filename=name, **fields)
        return receive_until_terminal(ws)


def cancel_after_the_provider_finished(api, fake, file_uid: str) -> dict:
    fake.ignores_cancel = True
    fake.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        cancel_when_dispatched(api, file_uid)
        receive_until_terminal(ws)
        fake.hold.set()
        return receive_until_terminal(ws)[-1]


def task_rejection(api, file_uid: str, filename: str | None = None, **submit_args) -> str:
    if filename is None:
        filename = upload(api)
    with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws:
        submit(ws, filename, **submit_args)
        message = receive(ws)
        with pytest.raises(WebSocketDisconnect) as closed:
            receive(ws)
    assert closed.value.code == 1008
    assert message["status_code"] == TaskStatus.FAILED
    assert api.post(f"/api/v1/transcription/{file_uid}/cancel").json()["cancelled"] is False
    return message["status_text"]


def batch_rejection(api, file_fields: dict | None = None, **fields) -> str:
    with api.websocket_connect("/api/v1/batch/ws/batch-reject") as ws:
        ws.send_json({
            "files": [{"filename": "a.wav", "original_filename": "a.wav", "file_uid": "f1",
                       **(file_fields or {})}],
            "provider": "fake",
            "model": FAKE_MODEL,
            "source_lang": "ja",
            **fields,
        })
        message = receive(ws)
    assert message["file_uid"] == "f1"
    assert message["status_code"] == TaskStatus.FAILED
    return message["status_text"]


def frozen_original(engine, task_uuid: str) -> str | None:
    from sqlalchemy.orm import sessionmaker

    from app.repositories.history_repository import HistoryRepository

    with sessionmaker(bind=engine)() as db:
        return HistoryRepository().get_log_by_uuid(db, task_uuid).lrc_content


def started_fields(db_session, task_uuid: str) -> tuple:
    record = task_record(db_session, task_uuid)
    environment = record.transcription_environment
    return (json.loads(environment) if environment else None, record.sent_prompt,
            record.user_supplied_text_attached)


def in_voiced_region(t: float) -> bool:
    return any(lo - 0.5 <= t <= hi + 0.5 for lo, hi in VOICED)


def retained_files(data_dir) -> list[str]:
    store = data_dir / "audio_store"
    return sorted(p.name for p in store.iterdir()) if store.exists() else []


def kept_uploads(data_dir) -> list[bytes]:
    return [(data_dir / "temp_uploads" / name).read_bytes() for name in leftovers(data_dir)]


def block_audio_store(data_dir) -> None:
    (data_dir / "audio_store").write_bytes(b"")


def run_startup_sweep(engine) -> None:
    from sqlalchemy.orm import sessionmaker

    from app.repositories.transcription_log_repository import TranscriptionLogRepository

    with sessionmaker(bind=engine)() as db:
        TranscriptionLogRepository().mark_stale_processing_failed(db, max_age_hours=0)


def codes(messages: list[dict]) -> list[str]:
    return [m["status_code"] for m in messages]


SCRIPT = [[
    (0.2, 1.5, 0, "おはよう。"),
    (2.3, 3.6, 1, "こんにちは。"),
    (4.4, 5.6, 0, "またね。"),
]]
TEXTS = ["おはよう。", "こんにちは。", "またね。"]
USER_TEXT = "おはよう。\nこんにちは。\nまたね。"


class TestSingleFileTask:
    @pytest.fixture(autouse=True)
    def _script(self, fake):
        fake.script = list(SCRIPT)

    def test_broadcasts_processing_then_completed(self, api, fake):
        messages = transcribe(api, "uid-complete")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert set(codes(messages)[:-1]) == {TaskStatus.PROCESSING}
        assert len(messages) > 1
        result = messages[-1]["result"]
        assert result["model"] == FAKE_MODEL
        assert result["audio_duration_seconds"] == pytest.approx(12.0, abs=0.1)
        assert len(fake.calls) == 1

    def test_status_says_only_what_it_is_doing_from_queued_to_done(self, api, fake):
        fake.reports = ["轉錄中 1/2 分鐘", "轉錄中 2/2 分鐘"]
        messages = transcribe(api, "uid-statuses")

        shown = [text for text, _ in groupby(m["status_text"] for m in messages)]
        assert shown == ["排隊中", "準備中", "分析靜音中", "轉錄中 1/2 分鐘", "轉錄中 2/2 分鐘", "還原時間中",
                         "整理結果中", "計算費用中", "完成"]

    def test_the_chosen_device_reaches_the_provider(self, api, fake):
        assert codes(transcribe(api, "uid-device", device="cpu"))[-1] == TaskStatus.COMPLETED
        assert fake.devices == ["cpu"]

    def test_without_a_device_the_provider_decides(self, api, fake):
        transcribe(api, "uid-no-device")
        assert fake.devices == [None]

    def test_result_counts_the_speakers_in_the_segments(self, api, fake):
        assert transcribe(api, "uid-speakers")[-1]["result"]["speaker_count"] == 2

    def test_result_counts_one_speaker_when_no_segment_has_one(self, api, fake):
        fake.script = [[(0.2, 1.5, None, "おはよう。"), (2.3, 3.6, None, "こんにちは。")]]
        assert transcribe(api, "uid-no-speakers")[-1]["result"]["speaker_count"] == 1

    @pytest.mark.parametrize("fmt", ["srt", "vtt", "lrc", "txt"])
    def test_every_output_format_downloads(self, api, fmt):
        task_uuid = transcribe(api, "uid-complete")[-1]["task_uuid"]

        response = api.get(f"/api/v1/history/{task_uuid}/download/{fmt}")
        assert response.status_code == 200
        for text in TEXTS:
            assert text in response.text

    def test_provider_releases_its_resources(self, api, fake):
        transcribe(api, "uid-complete")
        assert (fake.opened, fake.released) == (1, 1)

    @pytest.mark.parametrize("step", [Fail("模型壞掉了"), RuntimeError("模型壞掉了")],
                             ids=["failed-result", "raised"])
    def test_failure_is_reported_as_failed(self, api, fake, step):
        fake.script = [step]
        messages = transcribe(api, "uid-fail")

        assert codes(messages)[-1] == TaskStatus.FAILED
        assert "模型壞掉了" in messages[-1]["status_text"]
        record = api.get(f"/api/v1/history/{messages[-1]['task_uuid']}").json()
        assert record["status"] == TaskStatus.FAILED
        assert "模型壞掉了" in record["error_message"]
        assert record["completed_at"] > record["request_timestamp"]

    @pytest.mark.parametrize("pricing, cost", [("per_token", 0.30), ("free", 0.0)])
    def test_completed_task_is_recorded_and_priced(self, api, fake, pricing, cost):
        fake.model_capabilities = replace(fake.model_capabilities, pricing=pricing)
        fake.usage = (200_000, 40_000)
        done = transcribe(api, "uid-priced")[-1]

        assert done["result"]["tokens_used"] == 240_000
        assert done["result"]["cost"] == pytest.approx(cost)
        record = api.get(f"/api/v1/history/{done['task_uuid']}").json()
        assert record["status"] == TaskStatus.COMPLETED
        assert record["total_tokens"] == 240_000
        assert record["cost"] == pytest.approx(cost)
        assert record["audio_duration_seconds"] == pytest.approx(12.0, abs=0.1)
        assert record["service_tier_used"] == "standard"

    def test_flex_tier_applies_the_discount(self, api, fake, settings, monkeypatch):
        monkeypatch.setattr(settings, "flex_cost_discount", 0.5)
        fake.model_capabilities = replace(fake.model_capabilities, pricing="per_token")
        fake.usage = (200_000, 40_000)
        fake.service_tier = "flex"
        done = transcribe(api, "uid-flex")[-1]

        assert done["result"]["cost"] == pytest.approx(0.15)
        record = api.get(f"/api/v1/history/{done['task_uuid']}").json()
        assert record["cost"] == pytest.approx(0.15)
        assert record["service_tier_used"] == "flex"

    def test_task_finishing_after_the_startup_sweep_is_recorded_as_completed(
            self, api, fake, test_engine):
        fake.hold = threading.Event()
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-swept") as ws:
            submit(ws, filename)
            task_uuid = receive(ws)["task_uuid"]
            assert fake.started.wait(TIMEOUT)
            run_startup_sweep(test_engine)
            assert api.get(f"/api/v1/history/{task_uuid}").json()["status"] == TaskStatus.FAILED
            fake.hold.set()
            end = receive_until_terminal(ws)[-1]

        assert end["status_code"] == TaskStatus.COMPLETED
        assert api.get(f"/api/v1/history/{task_uuid}").json()["status"] == TaskStatus.COMPLETED
        assert [s["text"] for s in stored_segments(api, task_uuid)] == TEXTS
        lrc = api.get(f"/api/v1/history/{task_uuid}/download/lrc").text
        assert all(text in lrc for text in TEXTS)

    def test_provider_progress_reaches_the_screen_before_the_result(self, api, fake):
        fake.reports = ["假供應商：上傳中", "假供應商：轉錄中"]
        messages = transcribe(api, "uid-progress")

        texts = [m["status_text"] for m in messages]
        assert texts.index("假供應商：上傳中") < texts.index("假供應商：轉錄中") < len(texts) - 1
        assert messages[texts.index("假供應商：轉錄中")]["status_code"] == TaskStatus.PROCESSING

    def test_a_notice_rides_along_with_every_progress_until_the_provider_takes_it_away(self, api, fake):
        fake.notice = "其他程式佔用了很多記憶體"
        fake.reports = ["假供應商：上傳中", "假供應商：轉錄中"]
        messages = transcribe(api, "uid-notice")

        texts = [m["status_text"] for m in messages]
        first, last = texts.index("假供應商：上傳中"), texts.index("假供應商：轉錄中")
        assert [m.get("progress_notice") for m in messages[first:last + 1]] == ["其他程式佔用了很多記憶體"] * 2
        others = [m for m in (*messages[:first], *messages[last + 1:])
                  if m["status_code"] == TaskStatus.PROCESSING and m["status_text"] != QUEUED_TEXT]
        assert others and all(m["progress_notice"] is None for m in others)
        assert messages[-1]["status_code"] == TaskStatus.COMPLETED
        assert "progress_notice" not in messages[-1]


MOSTLY_VOICED = [(0.0, 10.0), (11.5, 21.5)]

EARLY_GAP = [(0.0, 5.0), (6.5, 21.5)]

LONG_GAP = [(0.0, 6.0), (14.0, 20.0)]

JUNCTIONS = pytest.mark.parametrize(
    "junction", [6.3 - 5e-7, 6.3 - 1e-9, 6.3, 6.3 + 1e-9, 6.3 + 5e-7],
    ids=["5e-7-before", "1e-9-before", "exactly", "1e-9-after", "5e-7-after"])


class TestSpeechView:
    def test_mostly_silent_audio_is_sent_without_its_silences(self, api, fake):
        fake.script = [[(0.2, 1.5, 0, "おはよう。"), (3.0, 3.6, 1, "こんにちは。"),
                        (5.5, 6.2, 0, "またね。")]]
        messages = transcribe(api, "uid-speech-only")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == [pytest.approx(7.2, abs=0.01)]
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["text"] for s in segments] == ["おはよう。", "こんにちは。", "またね。"]
        assert flat_times(segments) == pytest.approx([0.2, 1.5, 5.4, 6.0, 10.3, 11.0])

    def test_times_past_the_end_are_clamped_to_the_last_voiced_part(self, api, fake):
        fake.script = [[(6.5, 7.6, 0, "またね。")]]
        messages = transcribe(api, "uid-past-the-end")

        assert flat_times(stored_segments(api, messages[-1]["task_uuid"])) == pytest.approx(
            [11.3, 12.0])

    def test_mostly_speech_audio_is_sent_as_it_is(self, api, fake):
        fake.script = [[(0.5, 2.0, 0, "おはよう。"), (12.0, 13.5, 1, "こんにちは。")]]
        messages = transcribe(api, "uid-mostly-speech", voiced=MOSTLY_VOICED)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == [pytest.approx(21.5, abs=0.01)]
        assert flat_times(stored_segments(api, messages[-1]["task_uuid"])) == pytest.approx(
            [0.5, 2.0, 12.0, 13.5])

    def test_model_that_keeps_silences_gets_the_original_cut_at_silences(
            self, api, fake, data_dir):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, single_pass_seconds=5.0)
        fake.script = [[(0.5, 1.5, 0, "一つ目。")], [(2.0, 3.0, 1, "二つ目。")],
                       [(2.0, 3.0, 0, "三つ目。")]]
        messages = transcribe(api, "uid-keeps-silences")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([3.5, 5.0, 3.5], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert flat_times(segments) == pytest.approx([0.5, 1.5, 5.5, 6.5, 10.5, 11.5])
        assert [s["seg_key"] for s in segments] == ["a.0000", "b.a.0000", "b.b.0000"]
        assert leftovers(data_dir) == []

    def test_model_that_keeps_silences_leaves_mostly_speech_audio_to_silero(self, api, fake):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, single_pass_seconds=16.0)
        fake.script = [[(0.5, 2.0, 0, "前半。")], [(1.25, 2.75, 1, "後半。")]]
        messages = transcribe(api, "uid-keeps-silences-mostly-speech", voiced=EARLY_GAP)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([10.75, 10.75], abs=0.01)
        assert flat_times(stored_segments(api, messages[-1]["task_uuid"])) == pytest.approx(
            [0.5, 2.0, 12.0, 13.5])

    @JUNCTIONS
    def test_times_on_a_junction_stay_out_of_the_removed_silence(self, api, fake, junction):
        fake.script = [[(1.0, junction, 0, "前半。", [("前", 1.0, 3.0), ("半", 3.0, junction)]),
                        (junction, 8.0, 1, "後半。",
                         [("後", junction, junction), ("半", junction, 8.0)])]]
        task_uuid = transcribe(api, "uid-junction", voiced=LONG_GAP)[-1]["task_uuid"]

        first, second = stored_segments(api, task_uuid)
        assert flat_times([first, second]) == pytest.approx([1.0, 6.3, 13.7, 15.4])
        assert flat_times(first["words"] + second["words"]) == pytest.approx(
            [1.0, 3.0, 3.0, 6.3, 13.7, 13.7, 13.7, 15.4])
        assert download(api, task_uuid, "lrc") == "[00:01.00][S0] 前半。\n[00:13.70][S1] 後半。"
        srt = download(api, task_uuid, "srt")
        assert "00:00:01,000 --> 00:00:06,300\n[S0] 前半。" in srt
        assert '--> 00:00:15,400\n<font color="#FFDD55">[S1] 後半。</font>' in srt

    def test_times_just_outside_the_tolerance_are_restored_as_they_are(self, api, fake):
        fake.script = [[(1.0, 6.3 + 1e-5, 0, "前半。"), (6.3 - 1e-5, 8.0, 1, "後半。")]]
        task_uuid = transcribe(api, "uid-near-junction", voiced=LONG_GAP)[-1]["task_uuid"]

        assert flat_times(stored_segments(api, task_uuid)) == pytest.approx(
            [1.0, 13.7 + 1e-5, 6.3 - 1e-5, 15.4], abs=1e-9)

    @JUNCTIONS
    def test_sentence_ending_on_a_junction_is_not_split_at_its_reading_point(
            self, api, fake, junction):
        fake.script = [[(1.0, junction, 0, "今日は、ありがとう。",
                         [("今", 1.0, 1.2), ("日", 1.2, 1.4), ("は", 1.4, 1.8),
                          ("ありがとう", 5.3, junction)])]]
        task_uuid = transcribe(api, "uid-junction-end", voiced=LONG_GAP)[-1]["task_uuid"]

        assert download(api, task_uuid, "lrc") == "[00:01.00]今日は、ありがとう。"
        assert download(api, task_uuid, "srt") == (
            "1\n00:00:01,000 --> 00:00:06,300\n今日は、ありがとう。\n")

    def test_kept_artifacts_record_what_was_sent(self, api, fake, settings, monkeypatch, data_dir):
        monkeypatch.setattr(settings, "vad_keep_artifacts", True)
        fake.script = list(SCRIPT)
        transcribe(api, "uid-artifacts")

        [kept] = (data_dir / "vad_artifacts").iterdir()
        assert sf.info(str(kept / "speech_only.wav")).duration == pytest.approx(7.2, abs=0.01)
        voiced = json.loads((kept / "segments.json").read_text(encoding="utf-8"))
        assert flat_times(voiced) == pytest.approx([0.0, 2.3, 4.7, 7.3, 9.7, 12.0])
        [operation] = json.loads((kept / "manifest.json").read_text(encoding="utf-8"))["operations"]
        assert operation["used_for_transcription"] is True
        assert operation["speech_duration_seconds"] == pytest.approx(7.2)
        assert operation["total_duration_seconds"] == pytest.approx(12.0)

    def test_artifacts_that_cannot_be_saved_do_not_fail_the_task(
            self, api, fake, settings, monkeypatch, data_dir):
        monkeypatch.setattr(settings, "vad_keep_artifacts", True)
        (data_dir / "vad_artifacts").write_bytes(b"")
        fake.script = list(SCRIPT)
        messages = transcribe(api, "uid-artifacts-blocked")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert leftovers(data_dir) == []


class TestVideo:
    def test_video_is_transcribed_from_its_audio_only(self, api, fake, data_dir):
        fake.examine = stream_types
        fake.script = [[(0.5, 2.0, 0, "おはよう。"), (12.0, 13.5, 1, "こんにちは。")]]
        messages = transcribe(api, "uid-video", name="meeting.mp4", voiced=MOSTLY_VOICED)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.examined == [["audio"]]
        assert [path.suffix for path in fake.calls] == [".flac"]
        assert fake.durations == [pytest.approx(21.5, abs=0.1)]
        task_uuid = messages[-1]["task_uuid"]
        assert flat_times(stored_segments(api, task_uuid)) == pytest.approx([0.5, 2.0, 12.0, 13.5])
        retained = api.get(f"/api/v1/transcripts/{task_uuid}/audio")
        assert retained.headers["content-type"] == "audio/flac"
        assert 'filename="meeting.flac"' in retained.headers["content-disposition"]
        assert retained_files(data_dir) == [f"{task_uuid}.flac"]
        assert leftovers(data_dir) == []

    def test_video_with_silences_sends_only_the_speech(self, api, fake):
        fake.examine = stream_types
        fake.script = [[(0.2, 1.5, 0, "おはよう。")]]
        messages = transcribe(api, "uid-video-speech-only", name="meeting.mp4")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.examined == [["audio"]]
        # AAC 的編解碼讓長度差一點點，差多少看 ffmpeg 的版本
        assert fake.durations == [pytest.approx(7.2, abs=0.3)]


class TestVadTestEndpoint:
    def test_is_off_unless_dev_tools_are_on(self, api, data_dir):
        filename = upload(api)

        assert api.get("/api/v1/vad/enabled").json() == {"enabled": False}
        response = api.post("/api/v1/vad/test", json={"filename": filename})

        assert response.status_code == 404
        assert "DEV_TOOLS" in response.json()["detail"]
        assert not (data_dir / "vad_artifacts").exists()

    @pytest.mark.parametrize("voiced, cut", [(VOICED, True), (MOSTLY_VOICED, False)],
                             ids=["mostly-silent", "mostly-speech"])
    def test_reports_silence_removal_without_silero(
            self, api, settings, monkeypatch, voiced, cut):
        monkeypatch.setattr(settings, "dev_tools", True)
        assert api.get("/api/v1/vad/enabled").json() == {"enabled": True}
        filename = upload(api, voiced=voiced)
        response = api.post("/api/v1/vad/test",
                            json={"filename": filename, "original_filename": "voice.wav"})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["success"] is True
        extraction = body["speech_extraction"]
        assert extraction["would_use_speech_only"] is cut
        assert extraction["segment_count"] == len(voiced)
        assert body["split"]["success"] is False


EDGE_GAP = [(0.0, 0.5), (5.0, 12.0)]


class TestChunkedTranscriptionFollowsCapabilities:
    def test_longer_than_single_pass_is_split_at_silence(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.script = [
            [(0.2, 1.5, 0, "一つ目。")],
            [(0.2, 0.9, 1, "二つ目。"), (1.2, 2.0, 0, "三つ目。")],
        ]
        messages = transcribe(api, "uid-chunked", "voice.flac")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 2
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["text"] for s in segments] == ["一つ目。", "二つ目。", "三つ目。"]
        starts = [s["start"] for s in segments]
        assert starts == sorted(starts)
        assert all(in_voiced_region(t) for t in starts)
        assert [s["seg_key"] for s in segments] == ["a.0000", "b.0000", "b.0001"]
        assert "分段轉錄中" in [m["status_text"] for m in messages]

    def test_without_any_silence_the_audio_is_split_in_the_middle(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=15.0)
        fake.script = [[(0.5, 2.0, 0, "前半。")], [(1.25, 2.75, 1, "後半。")]]
        messages = transcribe(api, "uid-middle", voiced=MOSTLY_VOICED)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([10.75, 10.75], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert flat_times(segments) == pytest.approx([0.5, 2.0, 12.0, 13.5])
        assert [s["seg_key"] for s in segments] == ["a.0000", "b.0000"]

    @pytest.mark.parametrize("second, recorded, cost", [
        ("flex", "flex", 0.30),
        ("standard", "standard", 0.60),
    ], ids=["every-chunk-on-flex", "one-chunk-fell-back"])
    def test_flex_discount_only_when_every_chunk_ran_on_flex(
            self, api, fake, settings, monkeypatch, second, recorded, cost):
        monkeypatch.setattr(settings, "flex_cost_discount", 0.5)
        fake.model_capabilities = replace(
            fake.model_capabilities, single_pass_seconds=5.0, pricing="per_token")
        fake.usage = (200_000, 40_000)
        fake.service_tier = "flex"
        fake.script = [[(0.2, 0.8, 0, "一つ目。")], ServedAs(second, [(0.2, 0.8, 1, "二つ目。")])]
        done = transcribe(api, "uid-flex-chunks")[-1]

        assert done["result"]["cost"] == pytest.approx(cost)
        record = api.get(f"/api/v1/history/{done['task_uuid']}").json()
        assert record["service_tier_used"] == recorded
        assert record["cost"] == pytest.approx(cost)

    @pytest.mark.parametrize("split_retry, script, end", [
        (False, [[(0.2, 0.8, 0, "一つ目。")], [(0.2, 0.8, 1, "二つ目。")]], TaskStatus.COMPLETED),
        (False, [[(0.2, 0.8, 0, "一つ目。")], Fail("模型壞掉了")], TaskStatus.FAILED),
        (True, [Fail("回應被阻擋"), [(0.2, 0.8, 0, "一つ目。")], [(0.2, 0.8, 1, "二つ目。")],
                [(0.2, 0.8, 0, "三つ目。")]], TaskStatus.COMPLETED),
    ], ids=["completed", "failed", "split-retried"])
    def test_chunks_leave_no_temp_files(
            self, api, fake, settings, monkeypatch, data_dir, split_retry, script, end):
        fake.model_capabilities = replace(
            fake.model_capabilities, single_pass_seconds=5.0, split_retry_on_failure=split_retry)
        monkeypatch.setattr(settings, "transcription_max_duration_seconds", 2)
        fake.script = script
        messages = transcribe(api, "uid-chunk-files")

        assert codes(messages)[-1] == end
        assert leftovers(data_dir) == []

    def test_a_silence_too_close_to_an_edge_is_not_a_split_point(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.script = [[(0.2, 0.4, 0, "一つ目。")], [(0.5, 1.5, 1, "二つ目。")]]
        messages = transcribe(api, "uid-edge-silence", voiced=EDGE_GAP)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([4.05, 4.05], abs=0.01)

    def test_word_timings_follow_their_chunk(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.script = [[(0.2, 0.8, 0, "一つ目。")],
                       [(0.2, 1.2, 1, "二つ目。", [("二つ", 0.2, 0.6), ("目。", 0.6, 1.2)])]]
        messages = transcribe(api, "uid-chunk-words")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        second = stored_segments(api, messages[-1]["task_uuid"])[1]
        assert flat_times([second]) == pytest.approx([9.9, 10.9])
        assert flat_times(second["words"]) == pytest.approx([9.9, 10.3, 10.3, 10.9])

    def test_without_silence_removal_provider_times_are_kept(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
        fake.script = list(SCRIPT)
        messages = transcribe(api, "uid-no-vad")

        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx([line[0] for line in SCRIPT[0]])


def tail_loss_from(messages: list[dict]) -> float | None:
    return messages[-1]["result"]["tail_loss_from_seconds"]


def recorded_tail_loss_from(api, messages: list[dict]) -> float | None:
    return api.get(f"/api/v1/history/{messages[-1]['task_uuid']}").json()["tail_loss_from_seconds"]


class TestTailLoss:
    @pytest.fixture(autouse=True)
    def _threshold(self, settings, monkeypatch):
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 2.0)

    def test_provider_stopping_early_is_recorded_with_where_it_stopped(self, api, fake):
        fake.script = [[(0.2, 1.5, 0, "おはよう。")]]
        messages = transcribe(api, "uid-stopped-early")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert tail_loss_from(messages) == pytest.approx(1.5)
        assert recorded_tail_loss_from(api, messages) == pytest.approx(1.5)
        assert [s["text"] for s in stored_segments(api, messages[-1]["task_uuid"])] == ["おはよう。"]

    def test_task_that_reaches_the_end_has_no_tail_loss(self, api, fake):
        fake.script = list(SCRIPT)
        messages = transcribe(api, "uid-to-the-end")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert tail_loss_from(messages) is None
        assert recorded_tail_loss_from(api, messages) is None

    @pytest.mark.parametrize("remove_silence, script", [
        (True, [[(0.2, 1.5, 0, "おはよう。"), (3.0, 4.6, 1, "またね。")]]),
        (False, [[(0.2, 1.5, 0, "おはよう。"), (5.4, 7.0, 1, "またね。")]]),
    ], ids=["cuts-silences", "keeps-silences"])
    def test_silence_after_the_last_segment_is_not_tail_loss(
            self, api, fake, remove_silence, script):
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=remove_silence)
        fake.script = script
        messages = transcribe(api, "uid-trailing-silence", voiced=[(0.0, 2.0), (5.0, 7.0)],
                              length=17.0)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert flat_times(stored_segments(api, messages[-1]["task_uuid"]))[-1] == pytest.approx(7.0)
        assert tail_loss_from(messages) is None

    def test_chunk_that_stopped_early_counts_even_when_the_last_chunk_reaches_the_end(
            self, api, fake):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, single_pass_seconds=5.0)
        fake.script = [[(0.5, 1.5, 0, "一つ目。")], [(0.2, 0.8, 1, "二つ目。")],
                       [(2.0, 3.0, 0, "三つ目。")]]
        messages = transcribe(api, "uid-middle-chunk-stopped")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert flat_times(stored_segments(api, messages[-1]["task_uuid"]))[-1] == pytest.approx(11.5)
        assert tail_loss_from(messages) == pytest.approx(4.3)

    def test_segments_without_an_end_count_from_their_start(self, api, fake):
        fake.script = [[(0.2, None, 0, "おはよう。"), (1.0, None, 1, "こんにちは。")]]
        messages = transcribe(api, "uid-no-end-stopped")

        assert tail_loss_from(messages) == pytest.approx(1.0)


TONE_A, TONE_B = 440, 660
SPEAKING = [(3.5 * i, 3.5 * i + 1.5, tone)
            for i, tone in enumerate([TONE_A, TONE_B, TONE_B, TONE_A, TONE_A, TONE_B, TONE_A, TONE_B])]
SPEAKING_STARTS = [start for start, _, _ in SPEAKING]


def heard_tone(segment: dict) -> int:
    return int(segment["text"].removesuffix("Hz"))


class TestContinuation:
    @pytest.fixture(autouse=True)
    def _like_local(self, fake, settings, monkeypatch):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, continuation=True)
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 2.0)
        monkeypatch.setattr(settings, "continuation_overlap_seconds", 4.0)
        monkeypatch.setattr(settings, "continuation_min_progress_seconds", 2.0)

    @pytest.mark.parametrize("reports", [True, False], ids=["reported", "unaware"])
    def test_stopping_early_is_continued_to_the_end(self, api, fake, reports):
        fake.script = [Listen(stops_after=15.0, reports=reports)] * 3
        messages = transcribe(api, "uid-continued", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([26.0, 20.0, 13.0], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS, abs=0.01)
        assert flat_times(segments)[-1] == pytest.approx(26.0, abs=0.01)
        assert [s["seg_key"] for s in segments] == [
            "0000", "0001", "0002", "0003", "c1.0002", "c1.0003", "c2.0002", "c2.0003"]
        assert tail_loss_from(messages) is None
        assert recorded_tail_loss_from(api, messages) is None
        assert [m["status_text"] for m in messages if "接續" in m["status_text"]] == [
            "從 00:06 接續轉錄", "從 00:13 接續轉錄"]

    def test_task_with_user_text_is_not_continued(self, api, fake):
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-user-text-not-continued", voiced=SPEAKING,
                              user_supplied_text=USER_TEXT)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 1
        assert tail_loss_from(messages) == pytest.approx(12.0, abs=0.01)

    def test_speakers_of_the_continuation_are_matched_to_the_earlier_ones(self, api, fake):
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-continued-speakers", voiced=SPEAKING)

        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert len(segments) == len(SPEAKING)
        assert {(heard_tone(s), s["speaker"]) for s in segments} == {(400, "S0"), (700, "S1")}

    def test_gives_up_after_the_last_attempt_and_says_where_it_stopped(
            self, api, fake, settings, monkeypatch):
        monkeypatch.setattr(settings, "continuation_max_attempts", 1)
        fake.script = [Listen(stops_after=15.0)] * 2
        messages = transcribe(api, "uid-continued-once", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 2
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS[:6], abs=0.01)
        assert tail_loss_from(messages) == pytest.approx(19.0, abs=0.01)
        assert recorded_tail_loss_from(api, messages) == pytest.approx(19.0, abs=0.01)

    @pytest.mark.parametrize("again", [
        Listen(stops_after=5.0),
        Fail("模型壞掉了"),
        TransientError("503 服務暫時無法使用"),
    ], ids=["stuck", "failed", "transient-errors"])
    def test_continuation_that_fails_or_gets_stuck_keeps_what_was_transcribed(
            self, api, fake, settings, monkeypatch, quick_transient_retries, again):
        monkeypatch.setattr(settings, "transient_error_retries", 1)
        fake.script = [Listen(stops_after=15.0), again, again]
        messages = transcribe(api, "uid-continuation-gave-up", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == (3 if isinstance(again, TransientError) else 2)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS[:4], abs=0.01)
        assert tail_loss_from(messages) == pytest.approx(12.0, abs=0.01)

    def test_truncated_output_is_continued_even_with_less_than_the_threshold_left(
            self, api, fake, settings, monkeypatch):
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 10.0)
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-short-truncated-tail", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([26.0, 20.0, 13.0], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS, abs=0.01)
        assert tail_loss_from(messages) is None

    def test_output_that_ended_by_itself_keeps_the_threshold(self, api, fake, settings, monkeypatch):
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 10.0)
        fake.script = [Listen(stops_after=15.0, reports=False)] * 3
        messages = transcribe(api, "uid-short-untruncated-tail", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 1
        assert tail_loss_from(messages) is None

    @pytest.mark.parametrize("again, stopped", [
        (Listen(stops_after=15.0), 19.0),
        (Listen(stops_after=5.0), 12.0),
    ], ids=["attempts-used-up", "stuck"])
    def test_truncated_output_that_is_given_up_says_where_it_stopped(
            self, api, fake, settings, monkeypatch, again, stopped):
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 10.0)
        monkeypatch.setattr(settings, "continuation_max_attempts", 1)
        fake.script = [Listen(stops_after=15.0), again]
        messages = transcribe(api, "uid-short-truncated-tail-given-up", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 2
        assert tail_loss_from(messages) == pytest.approx(stopped, abs=0.01)
        assert recorded_tail_loss_from(api, messages) == pytest.approx(stopped, abs=0.01)

    def test_model_without_continuation_is_not_continued(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, continuation=False)
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-not-continued", voiced=SPEAKING)

        assert len(fake.calls) == 1
        assert tail_loss_from(messages) == pytest.approx(12.0, abs=0.01)

    def test_audio_that_ends_with_silence_is_not_continued(self, api, fake):
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-silent-end", voiced=SPEAKING[:4], length=26.0)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 1
        assert tail_loss_from(messages) is None

    def test_each_chunk_is_continued_on_its_own(self, api, fake, app_log):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=15.0)
        fake.script = [Listen(stops_after=10.0), Listen(), Listen()]
        messages = transcribe(api, "uid-chunk-continued", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([13.0, 8.5, 13.0], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS, abs=0.01)
        assert [s["seg_key"] for s in segments] == [
            "a.0000", "a.0001", "a.0002", "a.c1.0002", "b.0000", "b.0001", "b.0002", "b.0003"]
        assert tail_loss_from(messages) is None
        assert [m["status_text"] for m in messages if "接續" in m["status_text"]] == ["從 00:04 接續轉錄"]
        assert [line for line in app_log
                if line.startswith("分段轉錄的第 1 段（00:00–00:13）在 00:08 提早停止，從 00:04 起接續")]

    def test_cancel_during_a_continuation_cancels_the_task(self, api, fake, data_dir):
        resent = threading.Event()

        def hold_the_continuation(path):
            if len(fake.calls) == 2:
                fake.hold = threading.Event()
                resent.set()

        fake.examine = hold_the_continuation
        fake.script = [Listen(stops_after=15.0)] * 3
        filename = upload(api, voiced=SPEAKING)
        with api.websocket_connect("/api/v1/ws/uid-cancel-continuation") as ws:
            submit(ws, filename)
            assert resent.wait(TIMEOUT)
            cancel_when_dispatched(api, "uid-cancel-continuation")
            endpoint_end = receive_until_terminal(ws)[-1]
            task_end = receive_until_terminal(ws)[-1]

        assert codes([endpoint_end, task_end]) == [TaskStatus.CANCELLED] * 2
        assert len(fake.calls) == 2
        assert leftovers(data_dir) == []


def turns(*tones: int) -> list[tuple[float, float, int]]:
    return [(3.5 * i, 3.5 * i + 1.5, tone) for i, tone in enumerate(tones)]


TONE_C = 900


class TestSpeakersAcrossChunks:
    @pytest.fixture(autouse=True)
    def _like_local(self, fake):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, single_pass_seconds=20.0,
            align_speakers_across_chunks=True)

    def test_speakers_keep_their_numbers_in_the_next_chunk(self, api, fake, embedder, data_dir):
        fake.script = [Listen(), Listen()]
        messages = transcribe(api, "uid-chunk-speakers",
                              voiced=turns(TONE_A, TONE_B, TONE_B, TONE_A, TONE_B, TONE_A, TONE_B, TONE_A))

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([13.0, 13.0], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS, abs=0.01)
        assert [s["seg_key"] for s in segments] == [
            "a.0000", "a.0001", "a.0002", "a.0003", "b.0000", "b.0001", "b.0002", "b.0003"]
        assert {(heard_tone(s), s["speaker"]) for s in segments} == {(400, "S0"), (700, "S1")}
        assert "對齊說話者中" in [m["status_text"] for m in messages]
        assert embedder.opened == 1
        assert leftovers(data_dir) == []

    def test_someone_only_in_the_next_chunk_gets_a_new_number(self, api, fake, embedder):
        fake.script = [Listen(), Listen()]
        messages = transcribe(api, "uid-chunk-speaker-new",
                              voiced=turns(TONE_A, TONE_B, TONE_A, TONE_B, TONE_C, TONE_A, TONE_C, TONE_B))

        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [(heard_tone(s), s["speaker"]) for s in segments] == [
            (400, "S0"), (700, "S1"), (400, "S0"), (700, "S1"),
            (900, "S2"), (400, "S0"), (900, "S2"), (700, "S1")]

    def test_without_the_embedder_the_next_chunk_gets_new_numbers(self, api, fake, embedder, app_log):
        embedder.open_error = RuntimeError("權重壞了")
        fake.script = [Listen(), Listen()]
        messages = transcribe(api, "uid-chunk-speakers-no-embedder",
                              voiced=turns(TONE_A, TONE_B, TONE_B, TONE_A, TONE_B, TONE_A, TONE_B, TONE_A))

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [(heard_tone(s), s["speaker"]) for s in segments] == [
            (400, "S0"), (700, "S1"), (700, "S1"), (400, "S0"),
            (700, "S2"), (400, "S3"), (700, "S2"), (400, "S3")]
        assert "說話者對齊失敗" in [m["status_text"] for m in messages]
        assert "各段的說話者編號沒有對齊，後面的段改用新的編號: RuntimeError: 權重壞了" in "\n".join(app_log)

    def test_audio_transcribed_in_one_pass_is_left_as_it_is(self, api, fake, embedder):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=30.0)
        fake.script = [Listen()]
        messages = transcribe(api, "uid-one-pass-speakers",
                              voiced=turns(TONE_B, TONE_A, TONE_B, TONE_A))

        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [(heard_tone(s), s["speaker"]) for s in segments] == [
            (700, "S0"), (400, "S1"), (700, "S0"), (400, "S1")]
        assert embedder.opened == 0

    def test_model_without_it_keeps_each_chunks_own_numbers(self, api, fake, embedder):
        fake.model_capabilities = replace(
            fake.model_capabilities, align_speakers_across_chunks=False)
        fake.script = [Listen(), Listen()]
        messages = transcribe(api, "uid-chunks-own-numbers",
                              voiced=turns(TONE_A, TONE_B, TONE_B, TONE_A, TONE_B, TONE_A, TONE_B, TONE_A))

        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [(heard_tone(s), s["speaker"]) for s in segments][4:] == [
            (700, "S0"), (400, "S1"), (700, "S0"), (400, "S1")]
        assert embedder.opened == 0

    def test_new_number_from_a_continuation_is_matched_back(
            self, api, fake, embedder, settings, monkeypatch):
        fake.model_capabilities = replace(
            fake.model_capabilities, single_pass_seconds=30.0, continuation=True)
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 2.0)
        monkeypatch.setattr(settings, "continuation_overlap_seconds", 4.0)
        monkeypatch.setattr(settings, "continuation_min_progress_seconds", 2.0)
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-continuation-speakers", "voice.flac",
                              voiced=turns(TONE_A, TONE_B, TONE_A, TONE_A, TONE_B, TONE_A, TONE_B, TONE_A))

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS, abs=0.01)
        assert [(heard_tone(s), s["speaker"]) for s in segments] == [
            (400, "S0"), (700, "S1"), (400, "S0"), (400, "S0"),
            (700, "S1"), (400, "S0"), (700, "S1"), (400, "S0")]
        assert embedder.opened == 1


LONG_TURNS = [(0.0, 10.0, TONE_A), (12.0, 22.0, TONE_B), (24.0, 34.0, TONE_A), (36.0, 47.0, TONE_B)]
SPLIT_IN_FOUR = [(0.0, 10.0, 0, "一"), (12.0, 22.0, 1, "二"), (24.0, 34.0, 2, "三"), (36.0, 47.0, 3, "四")]


class TestSpeakerCountConvergence:
    @pytest.fixture(autouse=True)
    def _like_local(self, fake):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, align_speakers_across_chunks=True,
            converge_to_speaker_count=True)

    def test_audio_transcribed_in_one_pass_converges_to_the_chosen_count(
            self, api, fake, embedder, data_dir):
        fake.script = [SPLIT_IN_FOUR]
        messages = transcribe(api, "uid-converge-one-pass", "voice.flac", voiced=LONG_TURNS,
                              speaker_count=2)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["speaker"] for s in segments] == ["S0", "S1", "S0", "S1"]
        assert [(s["start"], s["end"], s["text"], s["seg_key"]) for s in segments] == [
            (start, end, text, f"{i:04d}") for i, (start, end, _, text) in enumerate(SPLIT_IN_FOUR)]
        assert (messages[-1]["result"]["speaker_count"],
                messages[-1]["result"]["selected_speaker_count"]) == (2, 2)
        assert "收斂說話者中" in [m["status_text"] for m in messages]
        assert embedder.opened == 1
        assert leftovers(data_dir) == []

    @pytest.mark.parametrize("speaker_count", ["auto", 1, 4, 5])
    def test_left_as_it_is_without_more_speakers_than_chosen(
            self, api, fake, embedder, speaker_count):
        fake.script = [SPLIT_IN_FOUR]
        messages = transcribe(api, f"uid-converge-none-{speaker_count}", voiced=LONG_TURNS,
                              speaker_count=speaker_count)

        assert [s["speaker"] for s in stored_segments(api, messages[-1]["task_uuid"])] == [
            "S0", "S1", "S2", "S3"]
        assert embedder.opened == 0

    def test_model_that_is_told_the_count_is_left_as_it_is(self, api, fake, embedder):
        fake.model_capabilities = replace(fake.model_capabilities, converge_to_speaker_count=False)
        fake.script = [SPLIT_IN_FOUR]
        messages = transcribe(api, "uid-converge-told", voiced=LONG_TURNS, speaker_count=2)

        assert [s["speaker"] for s in stored_segments(api, messages[-1]["task_uuid"])] == [
            "S0", "S1", "S2", "S3"]
        assert embedder.opened == 0

    @pytest.mark.parametrize("speaker_count, expected", [
        ("auto", ["S0", "S1", "S0", "S2", "S1"]),
        (2, ["S0", "S1", "S0", "S0", "S1"]),
    ])
    def test_chunks_are_aligned_first_then_converged(
            self, api, fake, embedder, speaker_count, expected):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=40.0)
        fake.script = [[(0.0, 10.0, 0, "一"), (12.0, 22.0, 1, "二")],
                       [(1.0, 11.0, 0, "三"), (13.0, 24.0, 1, "四"), (26.0, 30.0, 2, "五")]]
        messages = transcribe(api, f"uid-converge-chunks-{speaker_count}",
                              voiced=[(0.0, 10.0, TONE_A), (12.0, 22.0, TONE_B), (24.0, 34.0, TONE_A),
                                      (36.0, 47.0, TONE_A), (49.0, 53.0, TONE_B)],
                              speaker_count=speaker_count)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([23.0, 30.0], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["speaker"] for s in segments] == expected
        assert [s["seg_key"] for s in segments] == ["a.0000", "a.0001", "b.0000", "b.0001", "b.0002"]
        assert embedder.opened == 1

    @pytest.mark.parametrize("broken", ["open", "embed"])
    def test_without_the_embedder_the_numbers_are_left_as_they_are(
            self, api, fake, embedder, app_log, broken):
        if broken == "open":
            embedder.open_error = RuntimeError("權重壞了")
        else:
            embedder.embed_error = OSError("讀不到音檔")
        fake.script = [SPLIT_IN_FOUR]
        messages = transcribe(api, f"uid-converge-no-embedder-{broken}", voiced=LONG_TURNS,
                              speaker_count=2)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert [s["speaker"] for s in stored_segments(api, messages[-1]["task_uuid"])] == [
            "S0", "S1", "S2", "S3"]
        assert "說話者收斂失敗" in [m["status_text"] for m in messages]
        reason = "RuntimeError: 權重壞了" if broken == "open" else "OSError: 讀不到音檔"
        assert f"說話者沒有照所選人數收斂: {reason}" in "\n".join(app_log)
        assert (messages[-1]["result"]["speaker_count"],
                messages[-1]["result"]["selected_speaker_count"]) == (4, 2)

    def test_embedder_that_failed_to_align_is_not_tried_again(self, api, fake, embedder):
        embedder.open_error = RuntimeError("權重壞了")
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=40.0)
        fake.script = [[(0.0, 10.0, 0, "一"), (12.0, 22.0, 1, "二")],
                       [(1.0, 11.0, 0, "三"), (13.0, 24.0, 1, "四"), (26.0, 30.0, 2, "五")]]
        messages = transcribe(api, "uid-converge-after-failed-alignment",
                              voiced=[(0.0, 10.0, TONE_A), (12.0, 22.0, TONE_B), (24.0, 34.0, TONE_A),
                                      (36.0, 47.0, TONE_A), (49.0, 53.0, TONE_B)],
                              speaker_count=2)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert [s["speaker"] for s in stored_segments(api, messages[-1]["task_uuid"])] == [
            "S0", "S1", "S2", "S3", "S4"]
        texts = [m["status_text"] for m in messages]
        assert "說話者對齊失敗" in texts
        assert "說話者收斂失敗" in texts
        assert embedder.opened == 1


class TestSpeakerConfidence:
    PROBS = {"S0": {"S0": 0.9, "S1": 0.1}, "S1": {"S1": 0.6, "S0": 0.4}}

    def test_each_segment_keeps_the_probability_of_its_speaker(self, api, fake):
        fake.script = list(SCRIPT)
        fake.speaker_probs = self.PROBS
        messages = transcribe(api, "uid-speaker-confidence")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [(s["speaker"], s["speaker_confidence"]) for s in segments] == [
            ("S0", 0.9), ("S1", 0.6), ("S0", 0.9)]

    def test_unknown_without_probabilities(self, api, fake):
        fake.script = list(SCRIPT)
        messages = transcribe(api, "uid-speaker-confidence-unknown")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert [s["speaker_confidence"] for s in stored_segments(api, messages[-1]["task_uuid"])] == [
            None, None, None]

    def test_follows_the_numbers_matched_across_chunks(self, api, fake, embedder):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, single_pass_seconds=20.0,
            align_speakers_across_chunks=True)
        fake.script = [Listen(), Listen()]
        fake.speaker_probs = self.PROBS
        messages = transcribe(api, "uid-speaker-confidence-chunks",
                              voiced=turns(TONE_A, TONE_B, TONE_B, TONE_A, TONE_B, TONE_A, TONE_B, TONE_A))

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [(heard_tone(s), s["speaker"], s["speaker_confidence"]) for s in segments] == [
            (400, "S0", 0.9), (700, "S1", 0.6), (700, "S1", 0.6), (400, "S0", 0.9),
            (700, "S1", 0.9), (400, "S0", 0.6), (700, "S1", 0.9), (400, "S0", 0.6)]

    def test_follows_the_numbers_matched_in_a_continuation(self, api, fake, settings, monkeypatch):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, continuation=True)
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 2.0)
        monkeypatch.setattr(settings, "continuation_overlap_seconds", 4.0)
        monkeypatch.setattr(settings, "continuation_min_progress_seconds", 2.0)
        fake.script = [Listen(stops_after=15.0)] * 3
        fake.speaker_probs = self.PROBS
        messages = transcribe(api, "uid-speaker-confidence-continued", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["seg_key"] for s in segments] == [
            "0000", "0001", "0002", "0003", "c1.0002", "c1.0003", "c2.0002", "c2.0003"]
        assert [(heard_tone(s), s["speaker"], s["speaker_confidence"]) for s in segments] == [
            (400, "S0", 0.9), (700, "S1", 0.6), (700, "S1", 0.6), (400, "S0", 0.9),
            (400, "S0", 0.6), (700, "S1", 0.9), (400, "S0", 0.9), (700, "S1", 0.6)]

    def test_numbers_merged_by_converging_add_up(self, api, fake, embedder):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, align_speakers_across_chunks=True,
            converge_to_speaker_count=True)
        fake.script = [SPLIT_IN_FOUR]
        fake.speaker_probs = {"S0": {"S0": 0.6, "S2": 0.4}, "S1": {"S1": 0.7, "S0": 0.3},
                              "S2": {"S2": 0.5, "S9": 0.5}, "S3": {"S3": 0.8, "S1": 0.2}}
        messages = transcribe(api, "uid-speaker-confidence-converged", "voice.flac", voiced=LONG_TURNS,
                              speaker_count=2)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["speaker"] for s in segments] == ["S0", "S1", "S0", "S1"]
        assert [s["speaker_confidence"] for s in segments] == pytest.approx([1.0, 0.7, 0.5, 1.0])


class TestEmptyChunk:
    @pytest.fixture(autouse=True)
    def _like_local(self, fake):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, continuation=True, single_pass_seconds=5.0)

    def test_nearly_silent_empty_chunk_keeps_the_other_chunks_without_a_notice(self, api, fake):
        fake.script = [[(0.5, 1.5, 0, "一つ目。")], Empty(), [(2.0, 3.0, 0, "三つ目。")]]
        messages = transcribe(api, "uid-empty-chunk")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 3
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["text"] for s in segments] == ["一つ目。", "三つ目。"]
        assert [s["seg_key"] for s in segments] == ["a.0000", "b.b.0000"]
        assert tail_loss_from(messages) is None
        assert recorded_tail_loss_from(api, messages) is None

    def test_empty_chunk_with_sound_says_it_may_be_missing_from_its_start(
            self, api, fake, settings, monkeypatch):
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 2.0)
        fake.script = [[(0.5, 1.5, 0, "一つ目。")], Empty(), [(2.0, 3.0, 0, "三つ目。")]]
        messages = transcribe(api, "uid-empty-chunk-with-sound")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 3
        assert [s["text"] for s in stored_segments(api, messages[-1]["task_uuid"])] == [
            "一つ目。", "三つ目。"]
        assert tail_loss_from(messages) == pytest.approx(3.5)
        assert recorded_tail_loss_from(api, messages) == pytest.approx(3.5)

    @pytest.mark.parametrize("single_pass, script", [
        (5.0, [Empty("沒有內容"), Empty("另一段也沒有"), Empty()]),
        (600, [Empty("沒有內容")]),
    ], ids=["every-chunk", "not-chunked"])
    def test_task_without_any_segment_fails(self, api, fake, single_pass, script):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=single_pass)
        fake.script = list(script)
        messages = transcribe(api, f"uid-all-empty-{single_pass:g}")

        assert codes(messages)[-1] == TaskStatus.FAILED
        assert len(fake.calls) == len(script)
        assert (messages[-1]["error_code"], messages[-1]["error_message"]) == (
            ErrorCode.NO_TRANSCRIPT, "沒有內容")
        record = api.get(f"/api/v1/history/{messages[-1]['task_uuid']}").json()
        assert (record["error_code"], record["error_message"]) == (ErrorCode.NO_TRANSCRIPT, "沒有內容")

    def test_empty_chunk_that_reports_where_it_got_to_is_continued_from_there(
            self, api, fake, settings, monkeypatch):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=600)
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 2.0)
        monkeypatch.setattr(settings, "continuation_overlap_seconds", 4.0)
        monkeypatch.setattr(settings, "continuation_min_progress_seconds", 2.0)
        fake.script = [Empty(covered_until=12.0), Listen()]
        messages = transcribe(api, "uid-empty-continued", voiced=SPEAKING[4:])

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([26.0, 18.0], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS[4:], abs=0.01)
        assert tail_loss_from(messages) is None


class TestSplitRetryAfterFailure:
    @pytest.fixture(autouse=True)
    def _two_chunks(self, fake, settings, monkeypatch):
        fake.model_capabilities = replace(
            fake.model_capabilities, single_pass_seconds=5.0, split_retry_on_failure=True)
        monkeypatch.setattr(settings, "transcription_max_duration_seconds", 2)

    def test_only_the_failed_chunk_is_split_and_retried(self, api, fake):
        fake.script = [Fail("回應被阻擋"), [(0.2, 0.8, 0, "一つ目。")], [(0.2, 0.9, 1, "二つ目。")],
                       [(0.5, 1.5, 0, "三つ目。")]]
        messages = transcribe(api, "uid-split-retry")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([4.9, 2.3, 2.6, 2.3], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["seg_key"] for s in segments] == ["a.s0.0000", "a.s1.0000", "b.0000"]
        assert flat_times(segments) == pytest.approx([0.2, 0.8, 4.9, 5.6, 10.2, 11.2])

    def test_chunk_without_any_silence_is_split_in_the_middle(self, api, fake):
        fake.script = [[(0.2, 0.8, 0, "一つ目。")], Fail("回應被阻擋"), [(0.2, 0.8, 1, "二つ目。")],
                       [(0.2, 0.8, 0, "三つ目。")]]
        messages = transcribe(api, "uid-split-retry-middle")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([4.9, 2.3, 1.15, 1.15], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["seg_key"] for s in segments] == ["a.0000", "b.s0.0000", "b.s1.0000"]
        assert flat_times(segments) == pytest.approx([0.2, 0.8, 9.9, 10.5, 11.05, 11.65])

    def test_the_replaced_attempt_is_billed_too(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, pricing="per_token")
        fake.usage = (200_000, 40_000)
        fake.script = [Fail("回應被阻擋"), [(0.2, 0.8, 0, "一つ目。")], [(0.2, 0.9, 1, "二つ目。")],
                       [(0.5, 1.5, 0, "三つ目。")]]
        done = transcribe(api, "uid-split-retry-billed")[-1]

        assert done["result"]["tokens_used"] == 960_000
        assert done["result"]["cost"] == pytest.approx(1.20)
        record = api.get(f"/api/v1/history/{done['task_uuid']}").json()
        assert record["total_tokens"] == 960_000
        assert record["cost"] == pytest.approx(1.20)

    @pytest.mark.parametrize("split_retry, minimum", [(False, 2), (True, 3)],
                             ids=["model-without-split-retry", "chunk-under-the-minimum"])
    def test_failure_names_the_chunk_when_it_cannot_be_retried(
            self, api, fake, settings, monkeypatch, split_retry, minimum):
        fake.model_capabilities = replace(
            fake.model_capabilities, split_retry_on_failure=split_retry)
        monkeypatch.setattr(settings, "transcription_max_duration_seconds", minimum)
        fake.script = [[(0.2, 0.8, 0, "一つ目。")], Fail("模型壞掉了")]
        messages = transcribe(api, "uid-not-retried")

        assert codes(messages)[-1] == TaskStatus.FAILED
        assert len(fake.calls) == 2
        reason = "分段轉錄的第 2 段（00:09–00:12）：模型壞掉了"
        assert reason in messages[-1]["status_text"]
        assert reason in api.get(f"/api/v1/history/{messages[-1]['task_uuid']}").json()["error_message"]


INTERJECTION = [
    (0.5, 6.5, 1, "你拉不拉货。但是。",
     [("你", 0.5, 1.0), ("拉", 1.0, 1.5), ("不", 1.5, 2.0), ("拉", 2.0, 2.5),
      ("货", 2.5, 3.5), ("但", 4.0, 4.5), ("是", 4.5, 6.5)]),
    (3.0, 3.25, 0, "对", [("对", 3.0, 3.0)]),
]

class TestOutputFormatsFromSegments:
    @pytest.fixture
    def completed(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
        fake.script = [[(0.2, 2.6, 0, "おはよう。こんにちは。",
                         [("おはよう", 0.24, 0.9), ("こんにちは", 1.5, 2.56)])]]
        messages = transcribe(api, "uid-words")
        assert codes(messages)[-1] == TaskStatus.COMPLETED
        return messages[-1]

    @pytest.mark.parametrize("fmt, expected", [
        ("lrc", "[00:00.24]おはよう。\n[00:01.50]こんにちは。"),
        ("srt", "1\n00:00:00,240 --> 00:00:01,040\nおはよう。\n\n"
                "2\n00:00:01,500 --> 00:00:02,560\nこんにちは。\n"),
        ("vtt", "WEBVTT\n\n00:00:00.240 --> 00:00:01.040\nおはよう。\n\n"
                "00:00:01.500 --> 00:00:02.560\nこんにちは。\n"),
        ("txt", "おはよう。\nこんにちは。"),
    ])
    def test_downloads_break_and_end_lines_using_word_timings(
            self, api, completed, fmt, expected):
        assert download(api, completed["task_uuid"], fmt) == expected

    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_completion_broadcast_matches_the_download(self, api, completed, fmt):
        broadcast = completed["result"]["transcripts"][fmt]
        assert broadcast == download(api, completed["task_uuid"], fmt)

    def test_frozen_original_transcription_is_the_lrc_download_with_labels(self, api, completed, test_engine):
        task_uuid = completed["task_uuid"]
        assert download(api, task_uuid, "lrc") == "[00:00.24]おはよう。\n[00:01.50]こんにちは。"
        assert frozen_original(test_engine, task_uuid) == (
            "[00:00.24][S0] おはよう。\n[00:01.50][S0] こんにちは。")

    @pytest.fixture
    def across_cut_silence(self, api, fake):
        fake.script = [[(0.8, 8.2, 0, "今日は、ありがとう。",
                         [("今", 1.0, 1.2), ("日", 1.2, 1.4), ("は", 1.4, 1.8),
                          ("ありがとう", 7.0, 8.0)])]]
        messages = transcribe(api, "uid-gap", voiced=LONG_GAP)
        assert codes(messages)[-1] == TaskStatus.COMPLETED
        return messages[-1]

    def test_silence_removed_inside_a_sentence_counts_toward_12_seconds(
            self, api, across_cut_silence):
        assert download(api, across_cut_silence["task_uuid"], "lrc") == (
            "[00:01.00]今日は、\n[00:14.40]ありがとう。")

    def test_subtitle_end_times_are_restored_to_the_original_timeline(
            self, api, across_cut_silence):
        assert download(api, across_cut_silence["task_uuid"], "srt") == (
            "1\n00:00:01,000 --> 00:00:01,800\n今日は、\n\n"
            "2\n00:00:14,400 --> 00:00:15,400\nありがとう。\n")

    @pytest.mark.parametrize("fmt, expected", [
        ("srt", "1\n00:00:00,500 --> 00:00:03,500\n<font color=\"#FFDD55\">[S1] 你拉不拉货。</font>\n\n"
                "2\n00:00:03,000 --> 00:00:03,800\n[S0] 对\n\n"
                "3\n00:00:04,000 --> 00:00:06,500\n<font color=\"#FFDD55\">[S1] 但是。</font>\n"),
        ("vtt", "WEBVTT\n\n00:00:00.500 --> 00:00:03.500\n<c.yellow>[S1] 你拉不拉货。</c>\n\n"
                "00:00:03.000 --> 00:00:03.800\n[S0] 对\n\n"
                "00:00:04.000 --> 00:00:06.500\n<c.yellow>[S1] 但是。</c>\n"),
    ])
    def test_interjection_overlaps_and_subtitles_follow_start_times(
            self, api, fake, fmt, expected):
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
        fake.script = [list(INTERJECTION)]
        messages = transcribe(api, "uid-interjection")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert download(api, messages[-1]["task_uuid"], fmt) == expected

    @pytest.mark.parametrize("fmt, expected", [
        ("srt", "1\n00:00:00,250 --> 00:00:02,500\n[S0] おはよう。\n\n"
                "2\n00:00:02,500 --> 00:00:07,500\n<font color=\"#FFDD55\">[S1] こんにちは。</font>\n"),
        ("vtt", "WEBVTT\n\n00:00:00.250 --> 00:00:02.500\n[S0] おはよう。\n\n"
                "00:00:02.500 --> 00:00:07.500\n<c.yellow>[S1] こんにちは。</c>\n"),
    ])
    def test_segments_without_an_end_keep_the_old_subtitle_end_times(
            self, api, fake, fmt, expected):
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
        fake.script = [[(0.25, None, 0, "おはよう。"), (2.5, None, 1, "こんにちは。")]]
        messages = transcribe(api, "uid-no-end")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert download(api, messages[-1]["task_uuid"], fmt) == expected

    def test_segment_without_text_and_word_without_a_time(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
        fake.script = [[(0.2, 0.9, 0, None),
                        (1.0, 2.6, 1, "おはよう。こんにちは。",
                         [("おはよう", 1.04, 1.6), ("こんにちは", None, 2.56)])]]
        messages = transcribe(api, "uid-untimed", speaker_count=2)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert download(api, messages[-1]["task_uuid"], "lrc") == (
            "[00:01.00]おはよう。こんにちは。")


ONE_SPEAKER = [(0.2, 2.6, 0, "おはよう。こんにちは。", [("おはよう", 0.24, 0.9), ("こんにちは", 1.5, 2.56)])]

INTERJECTION_LABELLED = {
    "lrc": "[00:00.50][S1] 你拉不拉货。\n[00:04.00][S1] 但是。\n[00:03.00][S0] 对",
    "txt": "[S1] 你拉不拉货。\n[S1] 但是。\n[S0] 对",
    "srt": "1\n00:00:00,500 --> 00:00:03,500\n<font color=\"#FFDD55\">[S1] 你拉不拉货。</font>\n\n"
           "2\n00:00:03,000 --> 00:00:03,800\n[S0] 对\n\n"
           "3\n00:00:04,000 --> 00:00:06,500\n<font color=\"#FFDD55\">[S1] 但是。</font>\n",
    "vtt": "WEBVTT\n\n00:00:00.500 --> 00:00:03.500\n<c.yellow>[S1] 你拉不拉货。</c>\n\n"
           "00:00:03.000 --> 00:00:03.800\n[S0] 对\n\n"
           "00:00:04.000 --> 00:00:06.500\n<c.yellow>[S1] 但是。</c>\n",
}
INTERJECTION_UNLABELLED = {
    "lrc": "[00:00.50]你拉不拉货。\n[00:04.00]但是。\n[00:03.00]对",
    "txt": "你拉不拉货。\n但是。\n对",
    "srt": "1\n00:00:00,500 --> 00:00:03,000\n你拉不拉货。\n\n"
           "2\n00:00:03,000 --> 00:00:03,800\n对\n\n"
           "3\n00:00:04,000 --> 00:00:06,500\n但是。\n",
    "vtt": "WEBVTT\n\n00:00:00.500 --> 00:00:03.000\n你拉不拉货。\n\n"
           "00:00:03.000 --> 00:00:03.800\n对\n\n"
           "00:00:04.000 --> 00:00:06.500\n但是。\n",
}
ONE_SPEAKER_LABELLED_LRC = "[00:00.24][S0] おはよう。\n[00:01.50][S0] こんにちは。"


def make_old_task(engine, task_uuid: str, multi_speaker: bool | None) -> None:
    from sqlalchemy.orm import sessionmaker

    from app.repositories.history_repository import HistoryRepository

    with sessionmaker(bind=engine)() as db:
        record = HistoryRepository().get_log_by_uuid(db, task_uuid)
        record.speaker_count = None
        record.multi_speaker = multi_speaker
        db.commit()


def completed_again(engine, task_uuid: str) -> dict:
    from sqlalchemy.orm import sessionmaker

    from app.tasks.lifecycle import completed_result

    with sessionmaker(bind=engine)() as db:
        return completed_result(db, task_uuid)


class TestSpeakerCount:
    def finish(self, api, fake, file_uid: str, script, **fields) -> dict:
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
        fake.script = [list(script)]
        messages = transcribe(api, file_uid, **fields)
        assert codes(messages)[-1] == TaskStatus.COMPLETED
        return messages[-1]

    def downloads(self, api, task_uuid: str) -> dict:
        return {fmt: download(api, task_uuid, fmt) for fmt in ("lrc", "txt", "srt", "vtt")}

    def test_task_record_keeps_the_count_and_not_the_old_switch(self, api, fake, db_session):
        default = self.finish(api, fake, "uid-count-default", ONE_SPEAKER)
        three = self.finish(api, fake, "uid-count-three", ONE_SPEAKER, speaker_count=3)

        assert [(r.speaker_count, r.multi_speaker) for r in (
            task_record(db_session, default["task_uuid"]), task_record(db_session, three["task_uuid"]))
        ] == [("auto", None), ("3", None)]

    def test_auto_labels_several_speakers(self, api, fake):
        end = self.finish(api, fake, "uid-count-auto", INTERJECTION)

        assert self.downloads(api, end["task_uuid"]) == INTERJECTION_LABELLED
        assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (2, "auto")

    def test_auto_with_one_speaker_is_not_labelled(self, api, fake, test_engine):
        end = self.finish(api, fake, "uid-count-auto-one", ONE_SPEAKER)

        assert download(api, end["task_uuid"], "lrc") == "[00:00.24]おはよう。\n[00:01.50]こんにちは。"
        assert end["result"]["speaker_count"] == 1
        assert frozen_original(test_engine, end["task_uuid"]) == ONE_SPEAKER_LABELLED_LRC

    def test_one_speaker_treats_the_whole_audio_as_one_speaker(self, api, fake, test_engine):
        end = self.finish(api, fake, "uid-count-one", INTERJECTION, speaker_count=1)
        task_uuid = end["task_uuid"]

        assert self.downloads(api, task_uuid) == INTERJECTION_UNLABELLED
        assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (1, 1)
        assert [s["speaker"] for s in stored_segments(api, task_uuid)] == ["S1", "S0"]
        assert frozen_original(test_engine, task_uuid) == INTERJECTION_LABELLED["lrc"]

    def test_count_different_from_the_result(self, api, fake):
        end = self.finish(api, fake, "uid-count-mismatch", INTERJECTION, speaker_count=3)

        assert self.downloads(api, end["task_uuid"]) == INTERJECTION_LABELLED
        assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (2, 3)

    def test_count_with_only_one_speaker_in_the_result_is_not_labelled(self, api, fake):
        end = self.finish(api, fake, "uid-count-two-got-one", ONE_SPEAKER, speaker_count=2)

        assert download(api, end["task_uuid"], "txt") == "おはよう。\nこんにちは。"
        assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (1, 2)

    @pytest.mark.parametrize("speaker_count", ["auto", 1, 3])
    def test_completion_broadcast_matches_the_download(self, api, fake, test_engine, speaker_count):
        end = self.finish(api, fake, f"uid-count-broadcast-{speaker_count}", INTERJECTION,
                          speaker_count=speaker_count)

        assert end["result"]["transcripts"] == self.downloads(api, end["task_uuid"])
        assert completed_again(test_engine, end["task_uuid"])["transcripts"] == end["result"]["transcripts"]
        assert ({k: completed_again(test_engine, end["task_uuid"])[k]
                 for k in ("speaker_count", "selected_speaker_count")}
                == {k: end["result"][k] for k in ("speaker_count", "selected_speaker_count")})

    @pytest.mark.parametrize("multi_speaker, script, expected", [
        (True, INTERJECTION, INTERJECTION_LABELLED),
        (None, INTERJECTION, INTERJECTION_LABELLED),
        (False, INTERJECTION, INTERJECTION_UNLABELLED),
        (True, ONE_SPEAKER, {"lrc": ONE_SPEAKER_LABELLED_LRC}),
        (None, ONE_SPEAKER, {"lrc": ONE_SPEAKER_LABELLED_LRC}),
    ], ids=["switch-on", "before-the-switch", "switch-off", "switch-on-one-speaker",
            "before-the-switch-one-speaker"])
    def test_tasks_from_before_the_count_download_as_before(
            self, api, fake, test_engine, multi_speaker, script, expected):
        end = self.finish(api, fake, f"uid-old-{multi_speaker}-{len(script)}", script)
        make_old_task(test_engine, end["task_uuid"], multi_speaker)

        downloads = self.downloads(api, end["task_uuid"])
        assert {fmt: downloads[fmt] for fmt in expected} == expected
        again = completed_again(test_engine, end["task_uuid"])
        assert again["transcripts"] == downloads
        assert again["selected_speaker_count"] is None


MISMATCHES = [
    ("fake", "gemini-4-hydrogen"),
    ("local", FAKE_MODEL),
    ("google", "moss-align"),
    ("no-such-provider", FAKE_MODEL),
]


class TestModelMustBelongToProvider:
    @pytest.mark.parametrize("provider, model", MISMATCHES)
    def test_single_file_rejected_with_clear_error(self, api, fake, provider, model):
        reason = task_rejection(api, "uid-reject", provider=provider, model=model)

        assert model in reason or provider in reason
        assert fake.opened == 0

    @pytest.mark.parametrize("provider, model, reason", [
        ("local", "gemini-4-hydrogen", "不屬於"),
        ("fake", FAKE_MODEL, "不支援批次"),
    ])
    def test_batch_rejected_with_clear_error(self, api, fake, provider, model, reason):
        assert reason in batch_rejection(api, provider=provider, model=model)
        assert fake.opened == 0

    @pytest.mark.parametrize("submit_args", [
        {"provider": "fake", "model": "gemini-4-hydrogen"},
        {"provider": "local", "model": "moss-align", "prompt": "語助詞也要寫出來"},
    ], ids=["model-mismatch", "unsupported-input"])
    def test_rejected_task_leaves_no_upload_behind(self, api, data_dir, submit_args):
        task_rejection(api, "uid-reject-upload", **submit_args)

        assert leftovers(data_dir) == []

    def test_rejected_batch_leaves_no_upload_behind(self, api, data_dir):
        files = [upload(api, "a.wav"), upload(api, "b.wav")]
        with api.websocket_connect("/api/v1/batch/ws/batch-reject-uploads") as ws:
            ws.send_json({
                "files": [{"filename": f, "original_filename": f, "file_uid": f} for f in files],
                "provider": "local",
                "model": "gemini-4-hydrogen",
                "source_lang": "ja",
            })
            messages = [receive(ws) for _ in files]

        assert {m["status_code"] for m in messages} == {TaskStatus.FAILED}
        assert leftovers(data_dir) == []


class TestUploadGoneBeforeSubmit:
    def test_single_file_fails_instead_of_staying_in_progress(self, api, fake):
        fake.script = list(SCRIPT)
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-sent-elsewhere") as ws:
            submit(ws, filename)
            assert receive_until_terminal(ws)[-1]["status_code"] == TaskStatus.COMPLETED

        reason = task_rejection(api, "uid-upload-gone", filename=filename)

        assert "找不到上傳的檔案" in reason
        assert fake.opened == 1


class TestStoredProviderName:
    def test_task_record_stores_the_listed_name_whatever_the_request_spelling(
            self, api, fake, db_session):
        from app.repositories.transcription_log_repository import TranscriptionLogRepository

        fake.script = list(SCRIPT)
        task_uuid = transcribe(api, "uid-spelling", provider="FAKE")[-1]["task_uuid"]

        db_session.expire_all()
        assert TranscriptionLogRepository().get(db_session, task_uuid).provider == "fake"


class TestReTranscriptionBeforeTheOldConnectionEnds:
    PATH = "/api/v1/ws/uid-retranscribe"

    @pytest.fixture(autouse=True)
    def _script(self, fake):
        fake.script = list(SCRIPT) * 2

    def test_old_connection_disconnecting_afterwards_keeps_the_new_one(self, api):
        with ExitStack() as old_connection:
            old = old_connection.enter_context(api.websocket_connect(self.PATH))
            submit(old, upload(api))
            assert receive_until_terminal(old)[-1]["status_code"] == TaskStatus.COMPLETED

            with api.websocket_connect(self.PATH) as ws:
                old_connection.close()
                submit(ws, upload(api))
                assert receive_until_terminal(ws)[-1]["status_code"] == TaskStatus.COMPLETED

    def test_old_connection_failing_afterwards_keeps_the_new_one(self, api):
        with api.websocket_connect(self.PATH) as old:
            submit(old, upload(api))
            assert receive_until_terminal(old)[-1]["status_code"] == TaskStatus.COMPLETED

            with api.websocket_connect(self.PATH) as ws:
                ping(old)
                submit(ws, upload(api))
                assert receive_until_terminal(ws)[-1]["status_code"] == TaskStatus.COMPLETED


class TestQueuedAndNotSubmitted:
    def test_task_waiting_for_its_turn_reports_queued_until_it_starts(self, api, fake):
        fake.hold = threading.Event()
        fake.script = list(SCRIPT) * 2
        ahead_file, waiting_file = upload(api, "a.wav"), upload(api, "b.wav")

        with api.websocket_connect("/api/v1/ws/uid-ahead") as ahead, \
                api.websocket_connect("/api/v1/ws/uid-waiting-turn") as waiting:
            submit(ahead, ahead_file)
            assert fake.started.wait(TIMEOUT)
            submit(waiting, waiting_file)
            queued = receive(waiting)
            fake.hold.set()
            assert codes(receive_until_terminal(ahead))[-1] == TaskStatus.COMPLETED
            turn = receive_until_terminal(waiting)

        assert (queued["status_code"], queued["status_text"]) == (TaskStatus.PROCESSING, QUEUED_TEXT)
        assert turn[0]["status_text"] == "準備中"
        assert codes(turn)[-1] == TaskStatus.COMPLETED
        assert {m["task_uuid"] for m in [queued, *turn]} == {queued["task_uuid"]}

    def test_queued_reaches_the_page_before_the_task_is_handed_over(self, api, fake):
        fake.script = list(SCRIPT)
        held = DispatchHeld(run_mode.get())
        filename = upload(api)
        previous = run_mode.use(held)
        try:
            with api.websocket_connect("/api/v1/ws/uid-announced") as ws:
                submit(ws, filename)
                assert held.reached.wait(TIMEOUT)
                queued = receive(ws)
                held.release.set()
                rest = receive_until_terminal(ws)
        finally:
            run_mode.use(previous)

        assert queued["status_text"] == QUEUED_TEXT
        assert QUEUED_TEXT not in [m["status_text"] for m in rest]
        assert codes(rest)[-1] == TaskStatus.COMPLETED

    def test_error_while_handing_over_the_task_fails_it_with_a_fixed_message(
            self, api, data_dir, app_log):
        failing = DispatchFails(run_mode.get())
        filename = upload(api)
        previous = run_mode.use(failing)
        try:
            with api.websocket_connect("/api/v1/ws/uid-not-handed-over") as ws:
                submit(ws, filename)
                messages = [receive(ws), receive(ws)]
                with pytest.raises(WebSocketDisconnect) as closed:
                    receive(ws)
        finally:
            run_mode.use(previous)

        queued, failed = messages
        assert queued["status_text"] == QUEUED_TEXT
        assert (failed["status_code"], failed["status_text"]) == (
            TaskStatus.FAILED, SUBMISSION_FAILED_TEXT)
        assert (failed["error_code"], failed["error_message"]) == (ErrorCode.SUBMIT_FAILED, None)
        assert closed.value.code == 1011
        assert in_history(api, filename) == []
        assert leftovers(data_dir) == []
        cancel = api.post("/api/v1/transcription/uid-not-handed-over/cancel").json()
        assert cancel["reason"] == "not-started"
        assert "ConnectionError" in "\n".join(app_log)

    def test_task_whose_record_cannot_be_written_is_not_handed_over(
            self, api, fake, data_dir, test_engine, app_log):
        filename = upload(api)
        with writes_fail(test_engine, "transcription_logs", "INSERT"):
            with api.websocket_connect("/api/v1/ws/uid-no-record") as ws:
                submit(ws, filename)
                messages = [receive(ws), receive(ws)]
                with pytest.raises(WebSocketDisconnect):
                    receive(ws)

        queued, failed = messages
        assert queued["status_text"] == QUEUED_TEXT
        assert (failed["status_code"], failed["status_text"]) == (TaskStatus.FAILED, SUBMISSION_FAILED_TEXT)
        assert in_history(api, filename) == []
        assert fake.calls == []
        assert leftovers(data_dir) == []
        assert "database or disk is full" in "\n".join(app_log)

    def test_task_that_started_although_the_hand_over_reported_an_error_is_left_alone(
            self, api, fake, data_dir):
        fake.hold = threading.Event()
        fake.script = list(SCRIPT)
        filename = upload(api)
        previous = run_mode.use(HandedOverWithAnError(run_mode.get(), fake.started))
        try:
            with api.websocket_connect("/api/v1/ws/uid-delivered") as ws:
                submit(ws, filename)
                receive(ws)
                assert fake.started.wait(TIMEOUT)
                assert receive_until_terminal(ws)[-1]["status_text"] == SUBMISSION_FAILED_TEXT
        finally:
            run_mode.use(previous)

        assert [task["status"] for task in in_history(api, filename)] == [TaskStatus.PROCESSING]
        fake.hold.set()
        wait_until(lambda: [task["status"] for task in in_history(api, filename)] == [TaskStatus.COMPLETED])
        [task] = in_history(api, filename)
        assert api.get(f"/api/v1/transcripts/{task['task_uuid']}/audio").content == synthetic_audio()

    def test_malformed_request_fails_without_dispatching(self, api, fake):
        with api.websocket_connect("/api/v1/ws/uid-malformed") as ws:
            ws.send_json({"filename": "a.wav"})
            message = receive(ws)
            with pytest.raises(WebSocketDisconnect) as closed:
                receive(ws)

        assert (message["status_code"], message["status_text"]) == (
            TaskStatus.FAILED, SUBMISSION_FAILED_TEXT)
        assert closed.value.code == 1011
        assert fake.calls == []

    def test_batch_not_handed_over_fails_every_file_and_leaves_no_upload(
            self, api, fake, data_dir):
        fake.model_capabilities = replace(fake.model_capabilities, supports_batch=True)
        failing = DispatchFails(run_mode.get())
        files = [upload(api, "a.wav"), upload(api, "b.wav")]
        previous = run_mode.use(failing)
        try:
            with api.websocket_connect("/api/v1/batch/ws/batch-not-handed-over") as ws:
                ws.send_json({
                    "files": [{"filename": f, "original_filename": f, "file_uid": f} for f in files],
                    "provider": "fake",
                    "model": FAKE_MODEL,
                    "source_lang": "ja",
                })
                message = receive(ws)
                with pytest.raises(WebSocketDisconnect) as closed:
                    receive(ws)
        finally:
            run_mode.use(previous)

        assert message == {"client_id": "batch-not-handed-over", "status_code": TaskStatus.FAILED,
                           "status_text": SUBMISSION_FAILED_TEXT,
                           "error_code": ErrorCode.SUBMIT_FAILED, "error_message": None}
        assert closed.value.code == 1011
        assert leftovers(data_dir) == []


def in_history(api, keyword: str) -> list[dict]:
    return api.get("/api/v1/history", params={"keyword": keyword}).json()["items"][::-1]


def clock_stopped_at(moment: datetime) -> type[datetime]:
    class StoppedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    return StoppedClock


class TestQueuedTasksAreRecorded:
    def test_files_waiting_for_their_turn_are_listed_as_queued_in_the_order_they_were_sent(
            self, api, fake):
        fake.hold = threading.Event()
        fake.script = list(SCRIPT) * 3
        names = ["in-order-1.wav", "in-order-2.wav", "in-order-3.wav"]
        with ExitStack() as connections:
            cards = []
            for name in names:
                ws = connections.enter_context(api.websocket_connect(f"/api/v1/ws/uid-{name}"))
                submit(ws, upload(api, name), original_filename=name)
                dispatched(ws)
                cards.append(ws)
            assert fake.started.wait(TIMEOUT)

            assert [(task["original_filename"], task["status"]) for task in in_history(api, "in-order-")] == [
                (names[0], TaskStatus.PROCESSING), (names[1], TaskStatus.QUEUED), (names[2], TaskStatus.QUEUED)]

            fake.hold.set()
            ends = [receive_until_terminal(ws)[-1] for ws in cards]

        assert codes(ends) == [TaskStatus.COMPLETED] * 3
        listed = in_history(api, "in-order-")
        assert [(task["original_filename"], task["status"]) for task in listed] == [
            (name, TaskStatus.COMPLETED) for name in names]
        assert [task["task_uuid"] for task in listed] == [end["task_uuid"] for end in ends]

    def test_the_order_is_kept_when_the_clock_does_not_tick_between_submissions(
            self, api, fake, monkeypatch):
        monkeypatch.setattr(lifecycle, "datetime", clock_stopped_at(datetime(2026, 12, 25, 9, 30)))
        fake.hold = threading.Event()
        fake.script = list(SCRIPT) * 3
        names = ["same-tick-1.wav", "same-tick-2.wav", "same-tick-3.wav"]
        for name in names:
            with api.websocket_connect(f"/api/v1/ws/uid-{name}") as ws:
                submit(ws, upload(api, name), original_filename=name)
                dispatched(ws)

        listed = in_history(api, "same-tick-")
        assert [task["original_filename"] for task in listed] == names
        sent_at = [task["request_timestamp"] for task in listed]
        assert sent_at == sorted(set(sent_at))

    def test_a_page_that_is_slow_to_receive_does_not_hold_up_other_submissions(self, api, fake):
        fake.script = list(SCRIPT) * 2
        reached, received = threading.Event(), threading.Event()

        def slow_page() -> None:
            reached.set()
            received.wait(TIMEOUT)

        request = json.dumps({"filename": upload(api, "slow-page.wav"), "original_filename": "slow-page.wav",
                              "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja"})
        slow = threading.Thread(target=start_transcription_task_sync,
                                args=(request, "uid-slow-page", str(uuid4()), slow_page))
        slow.start()
        try:
            assert reached.wait(TIMEOUT)
            assert transcribe(api, "uid-not-held-up")[-1]["status_code"] == TaskStatus.COMPLETED
            assert in_history(api, "slow-page.wav") == []
        finally:
            received.set()
            slow.join(TIMEOUT)
        wait_until(lambda: [task["status"] for task in in_history(api, "slow-page.wav")] == [TaskStatus.COMPLETED])

    @pytest.fixture
    def behind_a_running_task(self, api, fake):
        fake.hold = threading.Event()
        fake.script = list(SCRIPT) * 2
        with api.websocket_connect("/api/v1/ws/uid-in-front") as ws:
            submit(ws, upload(api, "in-front.wav"))
            assert fake.started.wait(TIMEOUT)

            def finish() -> None:
                fake.hold.set()
                assert receive_until_terminal(ws)[-1]["status_code"] == TaskStatus.COMPLETED

            yield finish

    def test_the_processing_time_does_not_include_the_wait(self, api, db_session, behind_a_running_task):
        with api.websocket_connect("/api/v1/ws/uid-waited") as ws:
            submit(ws, upload(api, "waited.wav"))
            dispatched(ws)
            time.sleep(0.5)
            behind_a_running_task()
            end = receive_until_terminal(ws)[-1]

        record = task_record(db_session, end["task_uuid"])
        since_sent = (record.completed_at - record.request_timestamp).total_seconds()
        assert 0 < record.processing_time_seconds < since_sent - 0.4

    def test_cancelling_in_the_queue_is_recorded_at_once(self, api, fake, behind_a_running_task):
        with api.websocket_connect("/api/v1/ws/uid-cancel-at-once") as ws:
            submit(ws, upload(api, "cancel-at-once.wav"), original_filename="cancel-at-once.wav")
            reachable = run_mode.use(RevokesLost(run_mode.get()))
            try:
                cancel_when_dispatched(api, "uid-cancel-at-once")
                [task] = in_history(api, "cancel-at-once.wav")
            finally:
                run_mode.use(reachable)
            assert (task["status"], task["error_message"]) == (TaskStatus.CANCELLED, "使用者取消任務")
            assert task["completed_at"] is not None
            behind_a_running_task()

    def test_a_cancelled_task_does_not_start_even_when_it_cannot_see_the_cancel(
            self, api, fake, data_dir, behind_a_running_task):
        with api.websocket_connect("/api/v1/ws/uid-cancel-unseen") as ws:
            submit(ws, upload(api, "cancel-unseen.wav"), original_filename="cancel-unseen.wav")
            seen = run_mode.use(CancelFlagUnreadable(RevokesLost(run_mode.get())))
            try:
                cancel_when_dispatched(api, "uid-cancel-unseen")
                receive_until_terminal(ws)
                behind_a_running_task()
                own = receive_until_terminal(ws)
            finally:
                run_mode.use(seen)

        assert codes(own) == [TaskStatus.CANCELLED]
        assert len(fake.calls) == 1
        [task] = in_history(api, "cancel-unseen.wav")
        assert task["status"] == TaskStatus.CANCELLED
        assert api.get(f"/api/v1/transcripts/{task['task_uuid']}/audio").content == synthetic_audio()
        assert leftovers(data_dir) == []

    def test_a_withdrawn_task_does_not_come_back_when_its_turn_comes(
            self, api, fake, data_dir, behind_a_running_task):
        delivered = threading.Event()
        delivered.set()
        previous = run_mode.use(HandedOverWithAnError(run_mode.get(), delivered))
        try:
            with api.websocket_connect("/api/v1/ws/uid-withdrawn") as ws:
                submit(ws, upload(api, "withdrawn.wav"), original_filename="withdrawn.wav")
                assert receive_until_terminal(ws)[-1]["status_text"] == SUBMISSION_FAILED_TEXT
        finally:
            run_mode.use(previous)
        assert in_history(api, "withdrawn.wav") == []

        with api.websocket_connect("/api/v1/ws/uid-withdrawn") as ws:
            submit(ws, upload(api, "withdrawn.wav"), original_filename="withdrawn.wav")
            dispatched(ws)
            behind_a_running_task()
            end = receive_until_terminal(ws)[-1]

        assert end["status_code"] == TaskStatus.COMPLETED
        assert [task["task_uuid"] for task in in_history(api, "withdrawn.wav")] == [end["task_uuid"]]
        assert len(fake.calls) == 2
        assert leftovers(data_dir) == []

    @pytest.mark.parametrize("flag_seen", [True, False], ids=["cancel-seen", "cancel-unseen"])
    def test_a_record_deleted_while_its_task_still_waits_is_not_written_again(
            self, api, fake, data_dir, behind_a_running_task, flag_seen):
        name = f"deleted-{flag_seen}.wav"
        with api.websocket_connect("/api/v1/ws/uid-deleted") as ws:
            submit(ws, upload(api, name), original_filename=name)
            unreachable = RevokesLost(run_mode.get())
            previous = run_mode.use(unreachable if flag_seen else CancelFlagUnreadable(unreachable))
            try:
                cancel_when_dispatched(api, "uid-deleted")
                receive_until_terminal(ws)
                [task] = in_history(api, name)
                assert api.delete(f"/api/v1/history/{task['task_uuid']}").status_code == 200
                behind_a_running_task()
                transcribe(api, "uid-after-deleted")
            finally:
                run_mode.use(previous)

        assert len(fake.calls) == 2
        assert in_history(api, name) == []
        assert leftovers(data_dir) == []
        assert not [name for name in retained_files(data_dir) if name.startswith(task["task_uuid"])]


def reattach(api, file_uid: str, task_uuid: str):
    return api.websocket_connect(f"/api/v1/ws/{file_uid}/tasks/{task_uuid}")


class TestReattachAfterTheConnectionDrops:
    @pytest.fixture(autouse=True)
    def _script(self, fake):
        fake.script = list(SCRIPT) * 2

    @pytest.mark.parametrize("step", [None, Fail("模型壞掉了")], ids=["completed", "failed"])
    def test_task_that_ended_while_disconnected_is_reported_as_it_was_announced(
            self, api, fake, step):
        if step is not None:
            fake.script = [step]
        announced = transcribe(api, "uid-ended-offline")[-1]

        with reattach(api, "uid-ended-offline", announced["task_uuid"]) as ws:
            assert receive(ws) == announced

    def test_cancelled_task_is_reported_as_cancelled(self, api, fake):
        fake.hold = threading.Event()
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-cancelled-offline") as ws:
            submit(ws, filename)
            task_uuid = receive(ws)["task_uuid"]
            assert fake.started.wait(TIMEOUT)
        cancel_when_dispatched(api, "uid-cancelled-offline")

        with reattach(api, "uid-cancelled-offline", task_uuid) as ws:
            state = receive(ws)
        assert (state["status_code"], state["status_text"]) == (TaskStatus.CANCELLED, "已取消")

    def test_running_task_keeps_reporting_to_the_new_connection(self, api, fake):
        fake.hold = threading.Event()
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-running-offline") as ws:
            submit(ws, filename)
            task_uuid = receive(ws)["task_uuid"]
            assert fake.started.wait(TIMEOUT)

        with reattach(api, "uid-running-offline", task_uuid) as ws:
            state = receive(ws)
            fake.hold.set()
            rest = receive_until_terminal(ws)

        assert (state["status_code"], state["status_text"]) == (TaskStatus.PROCESSING, "處理中")
        assert codes(rest)[-1] == TaskStatus.COMPLETED
        assert {m["task_uuid"] for m in [state, *rest]} == {task_uuid}

    def test_queued_task_reports_queued_then_its_turn(self, api, fake):
        fake.hold = threading.Event()
        ahead_file, waiting_file = upload(api, "a.wav"), upload(api, "b.wav")
        with api.websocket_connect("/api/v1/ws/uid-ahead-offline") as ahead:
            submit(ahead, ahead_file)
            assert fake.started.wait(TIMEOUT)
            with api.websocket_connect("/api/v1/ws/uid-queued-offline") as waiting:
                submit(waiting, waiting_file)
                task_uuid = receive(waiting)["task_uuid"]

            with reattach(api, "uid-queued-offline", task_uuid) as ws:
                state = receive(ws)
                fake.hold.set()
                turn = receive_until_terminal(ws)
            receive_until_terminal(ahead)

        assert (state["status_code"], state["status_text"]) == (TaskStatus.PROCESSING, QUEUED_TEXT)
        assert codes(turn)[-1] == TaskStatus.COMPLETED
        assert {m["task_uuid"] for m in turn} == {task_uuid}

    def test_task_unknown_to_the_server_is_reported_as_interrupted(self, api):
        task_uuid = "4f6c1b0e-6d1a-4a8e-9a43-3f0a2f1d7c55"
        with reattach(api, "uid-unknown", task_uuid) as ws:
            state = receive(ws)

        assert state == {
            "client_id": "uid-unknown", "file_uid": "uid-unknown", "task_uuid": task_uuid,
            "status_code": TaskStatus.FAILED, "status_text": f"任務失敗: {TASK_GONE.detail}",
            "error_code": ErrorCode.INTERRUPTED, "error_message": TASK_GONE.detail,
        }

    @pytest.mark.parametrize("swept", [True, False], ids=["after-startup-sweep", "record-left-processing"])
    def test_task_lost_in_a_restart_is_reported_as_interrupted(self, api, fake, test_engine, swept):
        fake.hold = threading.Event()
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-restarted") as ws:
            submit(ws, filename)
            task_uuid = receive(ws)["task_uuid"]
            assert fake.started.wait(TIMEOUT)
        with run_mode_with(is_alive=lambda task_id: False):
            if swept:
                run_startup_sweep(test_engine)
            with reattach(api, "uid-restarted", task_uuid) as ws:
                state = receive(ws)
        fake.hold.set()

        assert (state["status_code"], state["error_code"]) == (TaskStatus.FAILED, ErrorCode.INTERRUPTED)
        assert state["task_uuid"] == task_uuid


REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_PROVIDER_LIST_READER = REPO_ROOT / "frontend" / "src" / "utils" / "providerList.js"


def listed_capabilities(api) -> dict:
    response = api.get("/api/v1/providers")
    assert response.status_code == 200
    return {(entry["provider"], item["model"]): item["capabilities"]
            for entry in response.json() for item in entry["models"]}


def listed_providers(api) -> dict:
    response = api.get("/api/v1/providers")
    assert response.status_code == 200
    return {entry["provider"]: entry for entry in response.json()}


def listed_fields(api) -> set:
    fields = set()
    for entry in api.get("/api/v1/providers").json():
        fields |= entry.keys()
        if entry["upload_notice"]:
            fields |= entry["upload_notice"].keys()
        for item in entry["models"]:
            fields |= item.keys() | item["capabilities"].keys()
    return fields


class TestModelCapabilitiesEndpoint:
    def test_lists_each_model_of_each_provider_with_its_capabilities(self, api, fake):
        fake.model_capabilities = replace(
            fake.model_capabilities, single_pass_seconds=42.0, accepts_prompt=False)

        assert listed_capabilities(api)[("fake", FAKE_MODEL)] == {
            "single_pass_seconds": 42.0,
            "queue": "local_asr",
            "can_terminate": False,
            "split_retry_on_failure": False,
            "continuation": False,
            "align_speakers_across_chunks": False,
            "converge_to_speaker_count": False,
            "accepts_prompt": False,
            "accepts_user_text": True,
            "supports_batch": False,
            "supports_flex": False,
            "pricing": "free",
            "remove_silence": True,
        }

    def test_local_models_take_no_prompt_gemini_models_do(self, api):
        listed = listed_capabilities(api)
        local = {model: c for (provider, model), c in listed.items() if provider == "local"}
        gemini = {model: c for (provider, model), c in listed.items() if provider == "google"}

        assert set(local) == {"moss-align"}
        assert gemini
        assert not any(c["accepts_prompt"] for c in local.values())
        assert all(c["accepts_prompt"] for c in gemini.values())

    def test_local_models_keep_silences_gemini_models_cut_them(self, api):
        listed = listed_capabilities(api)
        models = {(provider, model): c["remove_silence"] for (provider, model), c in listed.items()
                  if provider in ("local", "google")}

        assert models
        assert models == {(provider, model): provider == "google" for provider, model in models}

    def test_only_local_models_converge_to_the_speaker_count(self, api):
        listed = listed_capabilities(api)
        models = {(provider, model): c["converge_to_speaker_count"]
                  for (provider, model), c in listed.items() if provider in ("local", "google")}

        assert models
        assert models == {(provider, model): provider == "local" for provider, model in models}

    def test_only_gemini_models_take_user_text(self, api):
        listed = listed_capabilities(api)
        models = {(provider, model): c["accepts_user_text"] for (provider, model), c in listed.items()
                  if provider in ("local", "google")}

        assert models
        assert models == {(provider, model): provider == "google" for provider, model in models}

    def test_only_gemini_models_take_flex_and_batch(self, api):
        listed = listed_capabilities(api)

        for (provider, model), c in listed.items():
            if provider in ("local", "google"):
                expected = provider == "google"
                assert (c["supports_flex"], c["supports_batch"]) == (expected, expected), model

    def test_says_which_providers_need_the_users_api_key(self, api):
        listed = listed_providers(api)

        assert listed["google"]["requires_api_key"] is True
        assert listed["local"]["requires_api_key"] is False

    def test_local_is_the_default_even_without_a_gpu(self, api):
        response = api.get("/api/v1/providers")

        assert [entry["provider"] for entry in response.json()][:2] == ["local", "google"]

    def test_says_which_providers_transcribe_on_the_users_machine(self, api):
        listed = listed_providers(api)

        assert listed["local"]["checks_transcribing_machine"] is True
        assert listed["google"]["checks_transcribing_machine"] is False

    def test_tells_where_the_audio_goes_and_links_the_terms(self, api):
        listed = listed_providers(api)

        notice = listed["google"]["upload_notice"]
        assert notice["terms_url"] == "https://ai.google.dev/gemini-api/terms"
        assert "上傳到 Google" in notice["text"]
        assert "免費層" in notice["text"]
        assert listed["local"]["upload_notice"] is None

    def test_names_providers_and_models_for_the_screen_default_model_first(self, api):
        listed = listed_providers(api)

        assert (listed["local"]["label"], listed["google"]["label"]) == ("本機", "Gemini")
        assert [(m["model"], m["label"]) for m in listed["local"]["models"]] == [
            ("moss-align", "MOSS-Transcribe-Diarize"),
        ]
        gemini = listed["google"]["models"]
        assert [m["model"] for m in gemini] == [
            "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"]
        assert all(m["label"] == m["model"] for m in gemini)

    def test_listing_does_not_import_torch(self):
        probe = textwrap.dedent("""
            import sys

            attempts = []

            class RecordTorch:
                def find_spec(self, name, path=None, target=None):
                    if name.split(".")[0] == "torch":
                        attempts.append(name)
                        raise ImportError("probe: torch blocked")
                    return None

            sys.meta_path.insert(0, RecordTorch())
            from fastapi.testclient import TestClient
            from main import app

            attempts.clear()
            response = TestClient(app).get("/api/v1/providers")
            print("PROBE", response.status_code, sorted(set(attempts)))
        """)
        result = subprocess.run(
            [sys.executable, "-c", probe], cwd=BACKEND_DIR, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=120,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"})

        assert result.returncode == 0, result.stderr
        probe_lines = [line for line in result.stdout.splitlines() if line.startswith("PROBE ")]
        assert probe_lines == ["PROBE 200 []"], result.stdout

    def test_frontend_reads_only_fields_the_endpoint_lists(self, api):
        source = FRONTEND_PROVIDER_LIST_READER.read_text(encoding="utf-8")
        read = set(re.findall(r"\.([a-z]+(?:_[a-z]+)+)\b", source))

        assert {"accepts_prompt", "accepts_user_text", "supports_batch", "supports_flex",
                "remove_silence", "requires_api_key", "checks_transcribing_machine",
                "upload_notice", "terms_url"} <= read
        assert read <= listed_fields(api)



class TestHiddenModels:
    def test_hidden_model_is_not_listed_but_still_transcribes(self, api, fake):
        fake.info = replace(fake.info, hidden_models=frozenset({FAKE_MODEL}))
        fake.script = list(SCRIPT)

        assert listed_providers(api)["fake"]["models"] == []
        messages = transcribe(api, "uid-hidden")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.opened == 1

    def test_local_lists_only_the_default_model_and_keeps_the_others(self, api):
        listed = [m["model"] for m in listed_providers(api)["local"]["models"]]

        assert listed == ["moss-align"]
        for model in ("moss-qwen3-asr", "vibevoice-qwen3-asr"):
            assert registry.model_capabilities("local", model).pricing == "free"
            assert registry.provider_info("local").model_labels[model]

class TestInputsTheModelDoesNotTake:
    @pytest.mark.parametrize("fields, reported", [
        ({"prompt": "語助詞也要寫出來"}, "提示詞"),
        ({"user_supplied_text": "おはよう。こんにちは。"}, "使用者文稿"),
    ], ids=["prompt", "user-text"])
    def test_local_model_rejects_them_with_clear_error(self, api, fields, reported):
        reason = task_rejection(
            api, "uid-local-input", provider="local", model="moss-align", **fields)

        assert "moss-align" in reason
        assert reported in reason

    def test_model_that_takes_them_runs_as_usual(self, api, fake):
        fake.script = list(SCRIPT)

        messages = transcribe(api, "uid-with-inputs",
                              prompt="語助詞也要寫出來", user_supplied_text="おはよう。")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 1

    @pytest.mark.parametrize("fields", [
        {"prompt": None, "user_supplied_text": None},
        {"prompt": "", "user_supplied_text": ""},
        {"prompt": " \n", "user_supplied_text": "\t"},
    ], ids=["null", "empty", "blank"])
    def test_unfilled_inputs_are_submitted_as_usual(self, api, fake, fields):
        fake.model_capabilities = replace(
            fake.model_capabilities, accepts_prompt=False, accepts_user_text=False)
        fake.script = list(SCRIPT)

        messages = transcribe(api, "uid-unfilled", **fields)

        assert codes(messages)[-1] == TaskStatus.COMPLETED

    @pytest.mark.parametrize("batch_prompt, file_prompt", [
        ("語助詞也要寫出來", None),
        (None, "語助詞也要寫出來"),
    ], ids=["batch-prompt", "file-prompt"])
    def test_batch_rejects_them_with_clear_error(self, api, fake, batch_prompt, file_prompt):
        fake.model_capabilities = replace(
            fake.model_capabilities, supports_batch=True, accepts_prompt=False)

        reason = batch_rejection(api, file_fields={"prompt": file_prompt}, prompt=batch_prompt)

        assert "提示詞" in reason
        assert fake.opened == 0

    def test_batch_on_model_without_batch_reports_that_first(self, api, fake):
        fake.model_capabilities = replace(
            fake.model_capabilities, supports_batch=False, accepts_prompt=False)

        reason = batch_rejection(api, prompt="語助詞也要寫出來")

        assert "不支援批次" in reason
        assert fake.opened == 0


class TestProcessingModeTheModelDoesNotSupport:
    def test_flex_on_model_without_flex_is_rejected_with_clear_error(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, supports_flex=False)

        reason = task_rejection(api, "uid-flex-unsupported", service_tier="flex")

        assert FAKE_MODEL in reason
        assert "不支援 Flex" in reason
        assert fake.opened == 0

    def test_local_model_rejects_flex(self, api):
        reason = task_rejection(
            api, "uid-local-flex", provider="local", model="moss-align", service_tier="flex")

        assert "moss-align" in reason
        assert "不支援 Flex" in reason

    def test_flex_on_model_with_flex_runs(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, supports_flex=True)
        fake.script = list(SCRIPT)

        messages = transcribe(api, "uid-flex-supported", service_tier="flex")

        assert codes(messages)[-1] == TaskStatus.COMPLETED

    @pytest.mark.parametrize("service_tier", [None, "standard"])
    def test_standard_runs_on_model_without_flex(self, api, fake, service_tier):
        fake.model_capabilities = replace(fake.model_capabilities, supports_flex=False)
        fake.script = list(SCRIPT)

        messages = transcribe(api, "uid-standard", service_tier=service_tier)

        assert codes(messages)[-1] == TaskStatus.COMPLETED


class TestPromptIsTemplatePlusSupplement:
    @pytest.fixture(autouse=True)
    def _script(self, fake):
        fake.script = list(SCRIPT)

    def test_supplement_is_sent_after_the_built_in_template(self, api, fake):
        transcribe(api, "uid-supplement-built-in", source_lang="ja-JP", prompt="說話者是兩位主持人")

        assert fake.prompts == [build_prompt(source_lang="ja-JP") + "\n\n說話者是兩位主持人"]

    def test_supplement_is_sent_after_the_template_saved_in_settings(
            self, api, fake, saved_prompt_template):
        saved_prompt_template("fake", "請把{source_lang}音檔轉成 LRC，時間戳寫成 [mm:ss.xxx]。")

        transcribe(api, "uid-supplement-saved", source_lang="ja-JP",
                   prompt='人名照寫：佐藤，每一行寫成 {"speaker": "S0"}')

        assert fake.prompts == ["請把日文音檔轉成 LRC，時間戳寫成 [mm:ss.xxx]。\n\n"
                                '人名照寫：佐藤，每一行寫成 {"speaker": "S0"}']

    @pytest.mark.parametrize("prompt", [None, "", " \n"], ids=["null", "empty", "blank"])
    def test_without_a_supplement_the_saved_template_is_sent_alone(
            self, api, fake, saved_prompt_template, prompt):
        saved_prompt_template("fake", "請把{source_lang}音檔轉成 LRC。")

        transcribe(api, "uid-template-alone", source_lang="ja-JP", prompt=prompt)

        assert fake.prompts == ["請把日文音檔轉成 LRC。"]


class TestUserSuppliedText:
    @pytest.fixture(autouse=True)
    def _script(self, fake):
        fake.script = list(SCRIPT)

    def test_user_text_reaches_the_task_and_only_timestamps_are_asked_for(
            self, api, fake, saved_prompt_template):
        saved_prompt_template("fake", "請把{source_lang}音檔轉成 LRC。")

        messages = transcribe(api, "uid-user-text", source_lang="ja", user_supplied_text=USER_TEXT)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.prompts == [build_user_text_prompt(USER_TEXT, source_lang="ja")]
        assert USER_TEXT in fake.prompts[0]
        assert fake.durations == pytest.approx([7.2], abs=0.01)

    def test_supplement_and_speaker_count_still_apply(self, api, fake):
        transcribe(api, "uid-user-text-supplement", source_lang="ja", speaker_count=2,
                   prompt="說話者是兩位主持人", user_supplied_text=USER_TEXT)

        assert fake.prompts == [build_user_text_prompt(
            USER_TEXT, source_lang="ja", speaker_count=2, supplement="說話者是兩位主持人")]
        assert "音檔中共有 2 位說話者" in fake.prompts[0]

    @pytest.mark.parametrize("user_text", [None, "", " \n"], ids=["null", "empty", "blank"])
    def test_without_user_text_the_prompt_is_unchanged(self, api, fake, user_text):
        transcribe(api, "uid-no-user-text", source_lang="ja", user_supplied_text=user_text)

        assert fake.prompts == [build_prompt(source_lang="ja")]

    def test_audio_longer_than_a_single_pass_is_refused_before_anything_is_sent(
            self, api, fake, data_dir):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)

        end = transcribe(api, "uid-user-text-too-long", user_supplied_text=USER_TEXT)[-1]

        assert end["status_code"] == TaskStatus.FAILED
        assert end["error_code"] == ErrorCode.UNSUPPORTED_REQUEST
        assert "使用者文稿" in end["error_message"]
        assert "單次能處理" in end["error_message"]
        assert fake.calls == []
        assert leftovers(data_dir) == []

    def test_failure_is_not_split_and_retried(self, api, fake, settings, monkeypatch):
        fake.model_capabilities = replace(fake.model_capabilities, split_retry_on_failure=True)
        monkeypatch.setattr(settings, "transcription_max_duration_seconds", 2)
        fake.script = [Fail("回應被阻擋"), [(0.2, 0.8, 0, "おはよう。")], [(0.2, 0.8, 0, "またね。")]]

        end = transcribe(api, "uid-user-text-failed", user_supplied_text=USER_TEXT)[-1]

        assert end["status_code"] == TaskStatus.FAILED
        assert len(fake.calls) == 1


@pytest.fixture
def local_fake(fake):
    from app.transcription.local.provider import local_provider

    fake.model = weights.MOSS_ALIGN
    fake.model_capabilities = local_provider.capabilities()[weights.MOSS_ALIGN]
    previous = registry.register("local", fake)
    yield fake
    registry.register("local", previous)


def test_a_local_task_records_its_environment_but_no_prompt(api, local_fake, db_session, monkeypatch):
    fake_torch(monkeypatch, card=RTX_4080)
    monkeypatch.setattr(weights, "command_output", lambda *command: (
        "576.02\n" if command[0] == "nvidia-smi" else None))
    local_fake.script = list(SCRIPT)

    end = transcribe(api, "uid-local-environment", provider="local", model=weights.MOSS_ALIGN)[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    environment, prompt, user_text_attached = started_fields(db_session, end["task_uuid"])
    assert (environment["app_version"], environment["provider"], environment["model"]) == (
        APP_VERSION, "local", weights.MOSS_ALIGN)
    assert environment["model_revisions"] == {
        repo: weights.REPO_REVISIONS[repo] for repo in weights.MODEL_REPOS[weights.MOSS_ALIGN]}
    assert (environment["gpu"]["name"], environment["gpu"]["driver"]) == (RTX_4080[0], "576.02")
    assert "model_versions" not in environment
    assert prompt is None
    assert user_text_attached is False


def test_a_local_task_on_the_cpu_records_the_cpu(api, local_fake, db_session, monkeypatch):
    fake_torch(monkeypatch, card=RTX_4080)
    local_fake.script = list(SCRIPT)

    end = transcribe(api, "uid-local-cpu-environment", provider="local", model=weights.MOSS_ALIGN,
                     device="cpu")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    environment, _, _ = started_fields(db_session, end["task_uuid"])
    assert environment["gpu"] is None
    assert environment["cpu"] == {"name": "Test CPU", "threads": fake_cpu.PERFORMANCE_CORES, "dtype": "float32",
                                  "single_pass_seconds": 300.0}


def test_a_task_cancelled_in_the_queue_records_no_environment(api, fake, db_session):
    fake.hold = threading.Event()
    fake.script = list(SCRIPT)
    running_file, queued_file = upload(api, "a.wav"), upload(api, "b.wav")

    with api.websocket_connect("/api/v1/ws/uid-running-environment") as running, \
            api.websocket_connect("/api/v1/ws/uid-queued-environment") as queued:
        submit(running, running_file)
        assert fake.started.wait(TIMEOUT)
        submit(queued, queued_file)
        cancel_when_dispatched(api, "uid-queued-environment")
        queued_end = receive_until_terminal(queued)[-1]
        fake.hold.set()
        running_end = receive_until_terminal(running)[-1]

    assert queued_end["status_code"] == TaskStatus.CANCELLED
    assert started_fields(db_session, queued_end["task_uuid"]) == (None, None, None)
    environment, prompt, _ = started_fields(db_session, running_end["task_uuid"])
    assert environment["model"] == FAKE_MODEL
    assert prompt == fake.prompts[0]


class TestEngineTextIsKept:
    def test_chinese_task_is_stored_and_downloaded_as_the_engine_wrote_it(
            self, api, fake, test_engine):
        fake.script = [[(0.2, 1.5, 0, "我们在台湾开会。"), (3.0, 3.6, 1, "软件的信息。")]]
        end = transcribe(api, "uid-engine-text", source_lang="zh-TW")[-1]

        assert end["status_code"] == TaskStatus.COMPLETED
        task_uuid = end["task_uuid"]
        assert [s["text"] for s in stored_segments(api, task_uuid)] == [
            "我们在台湾开会。", "软件的信息。"]
        for fmt in ("srt", "vtt", "lrc", "txt"):
            content = download(api, task_uuid, fmt)
            assert "我们在台湾开会。" in content and "软件的信息。" in content
            assert content == end["result"]["transcripts"][fmt]
        assert frozen_original(test_engine, task_uuid) == download(api, task_uuid, "lrc")


FRONTEND_CANCEL_RESPONSE_READER = REPO_ROOT / "frontend" / "src" / "utils" / "cancelOutcome.js"


def cancel_while_finishing(api, file_uid: str) -> tuple[dict, list[dict]]:
    held = FinishingHeld(run_mode.get())
    filename = upload(api)
    with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws:
        previous = run_mode.use(held)
        try:
            submit(ws, filename)
            assert held.reached.wait(TIMEOUT)
            response = api.post(f"/api/v1/transcription/{file_uid}/cancel").json()
            held.release.set()
            return response, receive_until_terminal(ws)
        finally:
            run_mode.use(previous)


class TestCancel:
    @pytest.mark.parametrize("terminate", [False, True])
    def test_cancel_queued_and_running_without_provider(
            self, api, fake, run_mode_spy, terminate):
        running_uid, queued_uid = f"uid-running-{terminate}", f"uid-queued-{terminate}"
        fake.model_capabilities = replace(fake.model_capabilities, can_terminate=terminate)
        fake.hold = threading.Event()
        fake.script = list(SCRIPT)
        running_file, queued_file = upload(api, "a.wav"), upload(api, "b.wav")

        with api.websocket_connect(f"/api/v1/ws/{running_uid}") as running, \
                api.websocket_connect(f"/api/v1/ws/{queued_uid}") as queued:
            submit(running, running_file)
            assert fake.started.wait(TIMEOUT)
            submit(queued, queued_file)

            cancel_when_dispatched(api, queued_uid)
            queued_end = receive_until_terminal(queued)[-1]
            assert queued_end["status_code"] == TaskStatus.CANCELLED

            cancel_when_dispatched(api, running_uid)
            endpoint_end = receive_until_terminal(running)[-1]
            task_end = receive_until_terminal(running)[-1]
            assert codes([endpoint_end, task_end]) == [TaskStatus.CANCELLED] * 2
            assert {m["status_text"] for m in (queued_end, endpoint_end, task_end)} == {"已取消"}
            assert fake.cancelled == 1

        queued_revoke, running_revoke = run_mode_spy.revoked
        assert queued_revoke[1] is terminate
        assert running_revoke[1] is terminate

        assert len(fake.calls) == 1
        running_log = api.get(f"/api/v1/history/{task_end['task_uuid']}").json()
        assert running_log["status"] == TaskStatus.CANCELLED
        assert stored_segments(api, task_end["task_uuid"]) == []
        queued_log = api.get(f"/api/v1/history/{queued_end['task_uuid']}").json()
        assert queued_log["status"] == TaskStatus.CANCELLED

    @pytest.mark.parametrize("retain_audio", [True, False], ids=["retain", "no-retain"])
    def test_cancelled_in_the_queue_is_recorded_and_its_upload_handled(
            self, api, fake, settings, monkeypatch, data_dir, retain_audio):
        monkeypatch.setattr(settings, "retain_audio", retain_audio)
        fake.hold = threading.Event()
        fake.script = list(SCRIPT)
        running_file, queued_file = upload(api, "a.wav"), upload(api, "b.wav")

        with api.websocket_connect("/api/v1/ws/uid-running") as running, \
                api.websocket_connect("/api/v1/ws/uid-queued") as queued:
            submit(running, running_file)
            assert fake.started.wait(TIMEOUT)
            submit(queued, queued_file)
            cancel_when_dispatched(api, "uid-queued")
            queued_end = receive_until_terminal(queued)[-1]
            fake.hold.set()
            receive_until_terminal(running)

        assert queued_end["status_code"] == TaskStatus.CANCELLED
        assert len(fake.calls) == 1
        task_uuid = queued_end["task_uuid"]
        assert api.get(f"/api/v1/history/{task_uuid}").json()["status"] == TaskStatus.CANCELLED
        audio = api.get(f"/api/v1/transcripts/{task_uuid}/audio")
        if retain_audio:
            assert audio.content == synthetic_audio()
        else:
            assert audio.status_code == 404
        assert leftovers(data_dir) == []
        assert run_mode.get().is_cancel_requested(task_uuid) is False

    def test_task_still_queued_when_the_app_closes_is_recorded_as_failed(
            self, api, fake, data_dir, in_process_run_mode):
        fake.hold = threading.Event()
        fake.script = list(SCRIPT)
        running_file, queued_file = upload(api, "a.wav"), upload(api, "queued-at-close.wav")

        with api.websocket_connect("/api/v1/ws/uid-open") as running, \
                api.websocket_connect("/api/v1/ws/uid-waiting") as queued:
            submit(running, running_file)
            assert fake.started.wait(TIMEOUT)
            submit(queued, queued_file)
            dispatched(queued)
            in_process_run_mode.close()
            fake.hold.set()
            receive_until_terminal(running)

        [listed] = api.get("/api/v1/history", params={"keyword": queued_file}).json()["items"]
        record = api.get(f"/api/v1/history/{listed['task_uuid']}").json()
        assert record["status"] == TaskStatus.FAILED
        assert "關閉" in record["error_message"]
        audio = api.get(f"/api/v1/transcripts/{listed['task_uuid']}/audio")
        assert audio.content == synthetic_audio()
        assert leftovers(data_dir) == []
        assert len(fake.calls) == 1

    def test_provider_that_ignores_the_cancel_does_not_complete_the_task(self, api, fake):
        fake.ignores_cancel = True
        fake.hold = threading.Event()
        fake.script = list(SCRIPT)
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-ignores-cancel") as ws:
            submit(ws, filename)
            assert fake.started.wait(TIMEOUT)
            cancel_when_dispatched(api, "uid-ignores-cancel")
            endpoint_end = receive_until_terminal(ws)[-1]
            fake.hold.set()
            task_end = receive_until_terminal(ws)[-1]

        assert codes([endpoint_end, task_end]) == [TaskStatus.CANCELLED] * 2
        record = api.get(f"/api/v1/history/{task_end['task_uuid']}").json()
        assert record["status"] == TaskStatus.CANCELLED
        assert stored_segments(api, task_end["task_uuid"]) == []

    def test_a_record_deleted_right_after_the_cancel_leaves_no_audio_behind(self, api, fake, data_dir):
        fake.ignores_cancel = True
        fake.hold = threading.Event()
        fake.script = list(SCRIPT) * 2
        with api.websocket_connect("/api/v1/ws/uid-deleted-running") as ws:
            submit(ws, upload(api))
            assert fake.started.wait(TIMEOUT)
            cancel_when_dispatched(api, "uid-deleted-running")
            task_uuid = receive_until_terminal(ws)[-1]["task_uuid"]
            assert api.delete(f"/api/v1/history/{task_uuid}").status_code == 200
            fake.hold.set()
        transcribe(api, "uid-after-deleted-running")

        assert leftovers(data_dir) == []
        assert not [name for name in retained_files(data_dir) if name.startswith(task_uuid)]

    @pytest.mark.parametrize("deleted_first", [True, False], ids=["deleted-then-resent", "resent-then-deleted"])
    @pytest.mark.parametrize("old_end", [SCRIPT[0], Fail("模型壞掉了")], ids=["old-completes", "old-fails"])
    def test_a_deleted_task_leaves_nothing_behind_when_its_file_is_transcribed_again(
            self, api, fake, data_dir, old_end, deleted_first):
        fake.ignores_cancel = True
        fake.hold = threading.Event()
        fake.script = [old_end, SCRIPT[0]]
        path = "/api/v1/ws/uid-deleted-again"
        with run_mode_with(is_cancel_requested=lambda task_id: False):
            with api.websocket_connect(path) as ws:
                submit(ws, upload(api))
                assert fake.started.wait(TIMEOUT)
                cancel_when_dispatched(api, "uid-deleted-again")
                old = receive_until_terminal(ws)[-1]["task_uuid"]
            if deleted_first:
                assert api.delete(f"/api/v1/history/{old}").status_code == 200
            with api.websocket_connect(path) as ws:
                submit(ws, upload(api))
                new = receive(ws)["task_uuid"]
                if not deleted_first:
                    assert api.delete(f"/api/v1/history/{old}").status_code == 200
                fake.hold.set()
                end = receive_until_terminal(ws)[-1]

        assert (end["task_uuid"], end["status_code"]) == (new, TaskStatus.COMPLETED)
        assert retained_files(data_dir) == [f"{new}.wav"]
        assert leftovers(data_dir) == []

    def test_cancel_during_a_chunk_stops_before_the_next_chunk(self, api, fake, data_dir):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.ignores_cancel = True
        fake.hold = threading.Event()
        fake.script = [[(0.2, 1.5, 0, "一つ目。")], [(0.2, 0.9, 1, "二つ目。")]]
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-between-chunks") as ws:
            submit(ws, filename)
            assert fake.started.wait(TIMEOUT)
            cancel_when_dispatched(api, "uid-between-chunks")
            receive_until_terminal(ws)
            fake.hold.set()
            task_end = receive_until_terminal(ws)[-1]

        assert task_end["status_code"] == TaskStatus.CANCELLED
        assert len(fake.calls) == 1
        assert leftovers(data_dir) == []

    @pytest.mark.parametrize("single_pass_seconds", [600.0, 5.0],
                             ids=["whole-audio", "first-of-two-chunks"])
    def test_what_the_provider_finished_after_the_cancel_is_still_billed(
            self, api, fake, single_pass_seconds):
        fake.model_capabilities = replace(
            fake.model_capabilities, pricing="per_token", single_pass_seconds=single_pass_seconds)
        fake.usage = (200_000, 40_000)
        fake.script = [[(0.2, 1.5, 0, "一つ目。")], [(0.2, 0.9, 1, "二つ目。")]]
        task_end = cancel_after_the_provider_finished(api, fake, "uid-billed-after-cancel")

        assert task_end["status_code"] == TaskStatus.CANCELLED
        record = api.get(f"/api/v1/history/{task_end['task_uuid']}").json()
        assert record["status"] == TaskStatus.CANCELLED
        assert record["total_tokens"] == 240_000
        assert record["cost"] == pytest.approx(0.30)

    @pytest.mark.parametrize("error", [TransientError("503 服務暫時無法使用"), RuntimeError("連線中斷")],
                             ids=["transient", "failure"])
    def test_error_after_the_cancel_is_a_cancellation(self, api, fake, error):
        fake.raises_when_cancelled = error
        fake.hold = threading.Event()
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-error-after-cancel") as ws:
            submit(ws, filename)
            assert fake.started.wait(TIMEOUT)
            cancel_when_dispatched(api, "uid-error-after-cancel")
            endpoint_end = receive_until_terminal(ws)[-1]
            task_end = receive_until_terminal(ws)[-1]

        assert codes([endpoint_end, task_end]) == [TaskStatus.CANCELLED] * 2
        assert len(fake.calls) == 1
        record = api.get(f"/api/v1/history/{task_end['task_uuid']}").json()
        assert record["status"] == TaskStatus.CANCELLED

    def test_cancel_while_the_task_is_being_dispatched_does_not_lose_it(self, api, fake):
        fake.script = list(SCRIPT)
        held = DispatchHeld(run_mode.get())
        filename = upload(api)
        previous = run_mode.use(held)
        try:
            with api.websocket_connect("/api/v1/ws/uid-dispatching") as ws:
                submit(ws, filename)
                assert held.reached.wait(TIMEOUT)
                early = api.post("/api/v1/transcription/uid-dispatching/cancel").json()
                held.release.set()
                endpoint_end = receive_until_terminal(ws)[-1]
                task_end = receive_until_terminal(ws)[-1]
        finally:
            run_mode.use(previous)

        assert early == {"file_uid": "uid-dispatching", "cancelled": True}
        assert codes([endpoint_end, task_end]) == [TaskStatus.CANCELLED] * 2
        assert fake.calls == []

    def test_a_file_transcribed_again_right_after_the_cancel_hears_nothing_from_the_old_task(
            self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.ignores_cancel = True
        fake.holds = [threading.Event()]
        fake.script = [[(0.2, 1.5, 0, text)] for text in ("舊的第一段。", "第一段。", "第二段。")]
        path = "/api/v1/ws/uid-again-at-once"
        with api.websocket_connect(path) as ws:
            submit(ws, upload(api))
            assert fake.started.wait(TIMEOUT)
            cancel_when_dispatched(api, "uid-again-at-once")
            old = receive_until_terminal(ws)[-1]["task_uuid"]
        with api.websocket_connect(path) as ws:
            submit(ws, upload(api))
            queued = receive(ws)
            fake.holds[0].set()
            messages = [queued, *receive_until_terminal(ws)]

        assert {m["task_uuid"] for m in messages} == {queued["task_uuid"]}
        end = messages[-1]
        assert end["status_code"] == TaskStatus.COMPLETED
        assert [s["text"] for s in stored_segments(api, end["task_uuid"])] == ["第一段。", "第二段。"]
        assert api.get(f"/api/v1/history/{old}").json()["status"] == TaskStatus.CANCELLED
        assert len(fake.calls) == 3

    def test_cancel_while_the_task_is_finishing_reports_it_finished(self, api, fake):
        fake.script = list(SCRIPT)
        response, messages = cancel_while_finishing(api, "uid-finishing")

        assert response == {"file_uid": "uid-finishing", "cancelled": False, "reason": "finished"}
        assert TaskStatus.CANCELLED not in codes(messages)
        assert codes(messages)[-1] == TaskStatus.COMPLETED
        record = api.get(f"/api/v1/history/{messages[-1]['task_uuid']}").json()
        assert record["status"] == TaskStatus.COMPLETED

    @pytest.mark.parametrize("step", [SCRIPT[0], Fail("模型壞掉了")], ids=["completed", "failed"])
    def test_cancel_while_re_transcribing_leaves_the_earlier_task_alone(
            self, api, fake, run_mode_spy, step):
        fake.script = [step, SCRIPT[0]]
        earlier = transcribe(api, "uid-again")[-1]
        wait_until(lambda: not run_mode.get().is_alive(earlier["task_uuid"]))

        response = api.post("/api/v1/transcription/uid-again/cancel").json()

        assert response == {"file_uid": "uid-again", "cancelled": False, "reason": "not-started"}
        assert run_mode_spy.revoked == []
        assert api.get(f"/api/v1/history/{earlier['task_uuid']}").json()["status"] == earlier["status_code"]
        assert transcribe(api, "uid-again")[-1]["status_code"] == TaskStatus.COMPLETED

    def test_cancelling_a_file_whose_task_was_already_cancelled_does_nothing(
            self, api, fake, run_mode_spy):
        fake.ignores_cancel = True
        fake.hold = threading.Event()
        fake.script = list(SCRIPT)
        with api.websocket_connect("/api/v1/ws/uid-cancelled-twice") as ws:
            submit(ws, upload(api))
            assert fake.started.wait(TIMEOUT)
            cancel_when_dispatched(api, "uid-cancelled-twice")
            again = api.post("/api/v1/transcription/uid-cancelled-twice/cancel").json()
            fake.hold.set()
            messages = [*receive_until_terminal(ws), *receive_until_terminal(ws)]

        assert again == {"file_uid": "uid-cancelled-twice", "cancelled": False, "reason": "not-started"}
        assert len(run_mode_spy.revoked) == 1
        assert codes(messages).count(TaskStatus.CANCELLED) == 2

    def test_frontend_recognises_every_reason_the_endpoint_returns(self, api, fake):
        never_sent = api.post("/api/v1/transcription/uid-never-sent/cancel").json()
        fake.script = list(SCRIPT)
        ended = cancel_while_finishing(api, "uid-ended")[0]
        reasons = {never_sent["reason"], ended["reason"]}

        source = FRONTEND_CANCEL_RESPONSE_READER.read_text(encoding="utf-8")
        handled = re.findall(r"case '([\w-]+)':", source)

        assert reasons == {"not-started", "finished"}
        assert sorted(handled) == sorted(reasons)

    def test_cancelled_before_start_is_recorded_without_calling_the_provider(
            self, api, fake, data_dir):
        fake.hold = threading.Event()
        fake.script = list(SCRIPT)
        first_file, second_file = upload(api, "a.wav"), upload(api, "b.wav")

        with api.websocket_connect("/api/v1/ws/uid-first") as first, \
                api.websocket_connect("/api/v1/ws/uid-second") as second:
            submit(first, first_file)
            assert fake.started.wait(TIMEOUT)
            submit(second, second_file)
            reachable = run_mode.use(RevokesLost(run_mode.get()))
            try:
                cancel_when_dispatched(api, "uid-second")
            finally:
                run_mode.use(reachable)
            receive_until_terminal(second)
            fake.hold.set()
            assert receive_until_terminal(first)[-1]["status_code"] == TaskStatus.COMPLETED
            second_end = receive_until_terminal(second)[-1]

        assert second_end["status_code"] == TaskStatus.CANCELLED
        record = api.get(f"/api/v1/history/{second_end['task_uuid']}").json()
        assert record["status"] == TaskStatus.CANCELLED
        assert len(fake.calls) == 1
        audio = api.get(f"/api/v1/transcripts/{second_end['task_uuid']}/audio")
        assert audio.content == synthetic_audio()
        assert leftovers(data_dir) == []


def cancel_while_transcribing(api, fake, file_uid: str) -> dict:
    fake.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        cancel_when_dispatched(api, file_uid)
        receive_until_terminal(ws)
        return receive_until_terminal(ws)[-1]


def run_to_completion(api, fake) -> dict:
    fake.script = list(SCRIPT)
    return transcribe(api, "uid-finish")[-1]


def run_to_failure(api, fake) -> dict:
    fake.script = [Fail("模型壞掉了")]
    return transcribe(api, "uid-finish")[-1]


def run_to_cancellation(api, fake) -> dict:
    return cancel_while_transcribing(api, fake, "uid-finish")


def run_to_termination(api, fake) -> dict:
    """Docker 模式的 gevent worker 強制終止時在任務裡丟 GreenletExit（BaseException，不是 Exception）"""
    fake.raises_when_cancelled = GreenletExit()
    fake.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-finish") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        cancel_when_dispatched(api, "uid-finish")
        end = receive_until_terminal(ws)[-1]
    run_mode.get().close(wait=True)
    return end


FINISHED_RUNS = pytest.mark.parametrize(
    "run_task", [run_to_completion, run_to_failure, run_to_cancellation, run_to_termination],
    ids=["completed", "failed", "cancelled", "terminated"])


class TestFinishing:
    @FINISHED_RUNS
    def test_audio_is_retained_and_temp_files_cleaned_before_the_result(
            self, api, fake, data_dir, run_task):
        end = run_task(api, fake)

        audio = api.get(f"/api/v1/transcripts/{end['task_uuid']}/audio")
        assert audio.status_code == 200
        assert audio.content == synthetic_audio()
        assert leftovers(data_dir) == []

    @FINISHED_RUNS
    def test_without_retention_no_copy_of_the_audio_is_left(
            self, api, fake, settings, monkeypatch, data_dir, run_task):
        monkeypatch.setattr(settings, "retain_audio", False)
        end = run_task(api, fake)

        assert api.get(f"/api/v1/transcripts/{end['task_uuid']}/audio").status_code == 404
        assert retained_files(data_dir) == []
        assert leftovers(data_dir) == []

    @FINISHED_RUNS
    def test_upload_is_kept_when_the_audio_store_cannot_be_written(
            self, api, fake, data_dir, run_task):
        block_audio_store(data_dir)
        end = run_task(api, fake)

        assert api.get(f"/api/v1/transcripts/{end['task_uuid']}/audio").status_code == 404
        assert kept_uploads(data_dir) == [synthetic_audio()]

    @pytest.mark.parametrize("conversion", ["failed", "timed-out"])
    def test_a_half_converted_copy_does_not_outlive_the_task(self, api, fake, data_dir, monkeypatch, conversion):
        real_run = subprocess.run

        def run(command, **options):
            if not str(command[-1]).endswith("_converted.wav"):
                return real_run(command, **options)
            Path(command[-1]).write_bytes(b"half")
            if conversion == "timed-out":
                raise subprocess.TimeoutExpired(command, options["timeout"])
            return subprocess.CompletedProcess(command, 1, "", "No space left on device")

        monkeypatch.setattr(subprocess, "run", run)
        fake.examine = lambda audio: leftovers(data_dir)
        fake.script = list(SCRIPT)
        end = transcribe(api, "uid-half-converted", "voice.flac")[-1]

        assert end["status_code"] == TaskStatus.COMPLETED
        [while_transcribing] = fake.examined
        assert [name for name in while_transcribing if name.endswith("_converted.wav")]
        assert api.delete(f"/api/v1/history/{end['task_uuid']}").status_code == 200
        assert (leftovers(data_dir), retained_files(data_dir)) == ([], [])

    def test_a_failing_step_does_not_stop_the_rest_or_change_the_result(self, api, fake, data_dir):
        fake.hold = threading.Event()
        fake.script = list(SCRIPT)
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-flags-down") as ws:
            submit(ws, filename)
            assert fake.started.wait(TIMEOUT)
            healthy = run_mode.use(CancelFlagsDown(run_mode.get()))
            try:
                fake.hold.set()
                end = receive_until_terminal(ws)[-1]
            finally:
                run_mode.use(healthy)

        assert end["status_code"] == TaskStatus.COMPLETED
        assert api.get(f"/api/v1/transcripts/{end['task_uuid']}/audio").content == synthetic_audio()
        assert leftovers(data_dir) == []
        assert fake.released == 1


class TestTransientError:
    @pytest.fixture(autouse=True)
    def _two_chunks(self, fake, quick_transient_retries):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)

    def test_only_the_chunk_that_hit_it_is_retried(self, api, fake):
        fake.script = [[(0.2, 0.8, 0, "一つ目。")], TransientError("503 服務暫時無法使用"),
                       [(0.2, 0.8, 1, "二つ目。")]]
        messages = transcribe(api, "uid-transient")

        assert TaskStatus.FAILED not in codes(messages)
        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([4.9, 2.3, 2.3], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["seg_key"] for s in segments] == ["a.0000", "b.0000"]

    def test_each_wait_is_announced_before_it_starts(self, api, fake, app_log):
        whole = "503 UNAVAILABLE. {'error': {'code': 503, 'message': 'The model is overloaded.'}}"
        error = TransientError(whole, reason="503 UNAVAILABLE")
        fake.script = [[(0.2, 0.8, 0, "一つ目。")], error, error, [(0.2, 0.8, 1, "二つ目。")]]
        messages = transcribe(api, "uid-transient-notice")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        notices = [m for m in messages if "暫時錯誤" in m["status_text"]]
        assert [m["status_text"] for m in notices] == [
            "暫時錯誤，0.01 秒後重試（1/3）", "暫時錯誤，0.02 秒後重試（2/3）"]
        assert {m["status_code"] for m in notices} == {TaskStatus.PROCESSING}
        assert [line for line in app_log if "遇到暫時錯誤" in line] == [
            f"分段轉錄的第 2 段（00:09–00:12）遇到暫時錯誤（503 UNAVAILABLE），0.01 秒後第 1 次重試（最多 3 次）: {whole}",
            f"分段轉錄的第 2 段（00:09–00:12）遇到暫時錯誤（503 UNAVAILABLE），0.02 秒後第 2 次重試（最多 3 次）: {whole}",
        ]

    @pytest.mark.parametrize("suggested, cap, notice", [
        (0.03, 120.0, "暫時錯誤，0.03 秒後重試（1/3）"),
        (30.0, 0.02, "暫時錯誤，0.02 秒後重試（1/3）"),
    ], ids=["as-suggested", "capped"])
    def test_the_suggested_wait_is_followed_up_to_the_cap(
            self, api, fake, settings, monkeypatch, suggested, cap, notice):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=600.0)
        monkeypatch.setattr(settings, "transient_error_max_wait_seconds", cap)
        fake.script = [TransientError("429 配額用完", retry_after=suggested), list(SCRIPT[0])]
        messages = transcribe(api, "uid-suggested-wait")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert [m["status_text"] for m in messages if "暫時錯誤" in m["status_text"]] == [notice]

    def test_task_fails_when_the_retries_run_out(self, api, fake):
        fake.script = [[(0.2, 0.8, 0, "一つ目。")]] + [TransientError("503 服務暫時無法使用")] * 4
        messages = transcribe(api, "uid-transient-final")

        assert codes(messages)[-1] == TaskStatus.FAILED
        assert fake.durations == pytest.approx([4.9] + [2.3] * 4, abs=0.01)
        reason = "分段轉錄的第 2 段（00:09–00:12）：暫時錯誤重試 3 次仍失敗（503 服務暫時無法使用）"
        assert reason in messages[-1]["status_text"]
        record = api.get(f"/api/v1/history/{messages[-1]['task_uuid']}").json()
        assert record["status"] == TaskStatus.FAILED
        assert reason in record["error_message"]

    def test_the_short_reason_is_shown_instead_of_the_whole_error(self, api, fake):
        error = TransientError(
            "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'details': ['QuotaFailure', 'RetryInfo']}}",
            reason="429 RESOURCE_EXHAUSTED")
        fake.script = [[(0.2, 0.8, 0, "一つ目。")]] + [error] * 4
        messages = transcribe(api, "uid-transient-reason")

        assert codes(messages)[-1] == TaskStatus.FAILED
        assert messages[-1]["status_text"].endswith(
            "分段轉錄的第 2 段（00:09–00:12）：暫時錯誤重試 3 次仍失敗（429 RESOURCE_EXHAUSTED）")

    def test_cancel_while_waiting_stops_at_once(self, api, fake, settings, monkeypatch):
        monkeypatch.setattr(settings, "transient_error_initial_wait_seconds", 2 * TIMEOUT)
        fake.script = [TransientError("503 服務暫時無法使用")]
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-cancel-while-waiting") as ws:
            submit(ws, filename)
            while "秒後重試（1/3）" not in receive(ws)["status_text"]:
                pass
            cancel_when_dispatched(api, "uid-cancel-while-waiting")
            endpoint_end = receive_until_terminal(ws)[-1]
            task_end = receive_until_terminal(ws)[-1]

        assert codes([endpoint_end, task_end]) == [TaskStatus.CANCELLED] * 2
        assert len(fake.calls) == 1
        record = api.get(f"/api/v1/history/{task_end['task_uuid']}").json()
        assert record["status"] == TaskStatus.CANCELLED

    def test_one_that_reaches_the_task_is_a_failure_and_the_task_is_not_rerun(self, api, fake):
        fake.open_error = TransientError("503 服務暫時無法使用")
        messages = transcribe(api, "uid-transient-escaped")

        assert codes(messages)[-1] == TaskStatus.FAILED
        assert "503 服務暫時無法使用" in messages[-1]["status_text"]
        assert fake.opened == 1
        record = api.get(f"/api/v1/history/{messages[-1]['task_uuid']}").json()
        assert record["status"] == TaskStatus.FAILED


def download_filename(response) -> str:
    """非 ASCII 的檔名照 RFC 5987 寫成 filename*=utf-8''…"""
    header = response.headers["content-disposition"]
    match = re.search(r"filename\*=utf-8''([^;]+)", header, re.IGNORECASE)
    assert match, header
    return unquote(match.group(1))


class TestNonAsciiFilename:
    @pytest.fixture
    def data_dir(self, data_dir, monkeypatch):
        from app.api import batch, transcription, upload, vad
        from app.core.config import get_settings

        root = data_dir / "王小明的桌面"
        uploads = root / "temp_uploads"
        uploads.mkdir(parents=True)
        settings = get_settings()
        monkeypatch.setattr(settings, "temp_uploads_dir", str(uploads))
        monkeypatch.setattr(settings, "audio_store_dir", str(root / "audio_store"))
        monkeypatch.setattr(settings, "vad_artifacts_dir", str(root / "vad_artifacts"))
        for module in (transcription, upload, batch, vad):
            monkeypatch.setattr(module, "TEMP_UPLOADS_DIR", uploads)
        return root

    @pytest.mark.parametrize("name, srt_name", [
        ("おはようの録音.flac", "おはようの録音.srt"),
        ("會議錄音.flac", "會議錄音.srt"),
    ], ids=["ja", "zh"])
    def test_goes_through_ffmpeg_and_downloads(self, api, fake, data_dir, name, srt_name):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.script = [
            [(0.2, 1.5, 0, "一つ目。")],
            [(0.2, 0.9, 1, "二つ目。"), (1.2, 2.0, 0, "三つ目。")],
        ]
        done = transcribe(api, "uid-non-ascii", name)[-1]

        assert done["status_code"] == TaskStatus.COMPLETED
        assert len(fake.calls) == 2
        assert done["result"]["audio_duration_seconds"] == pytest.approx(12.0, abs=0.1)
        task_uuid = done["task_uuid"]
        assert api.get(f"/api/v1/history/{task_uuid}").json()["original_filename"] == name
        srt = api.get(f"/api/v1/history/{task_uuid}/download/srt")
        assert srt.status_code == 200
        assert all(text in srt.text for text in ["一つ目。", "二つ目。", "三つ目。"])
        assert download_filename(srt) == srt_name
        audio = api.get(f"/api/v1/transcripts/{task_uuid}/audio")
        assert audio.content == synthetic_audio("FLAC")
        assert download_filename(audio) == name
        assert leftovers(data_dir) == []


class Redelivers:
    def __init__(self, inner):
        self._inner = inner
        self._params = {}
        self.published: list[dict] = []

    def submit_transcription(self, task_id, task_params_dict, queue):
        self._inner.submit_transcription(task_id, task_params_dict, queue)
        self._params[task_id] = task_params_dict

    def publish(self, message: dict) -> None:
        self.published.append(message)
        self._inner.publish(message)

    def redeliver(self, task_id: str) -> dict:
        from app.tasks.transcribe_core import run_transcription

        run_transcription(self._params[task_id], task_id)
        return self.published[-1]

    def __getattr__(self, name):
        return getattr(self._inner, name)


@pytest.fixture
def redelivery(run_mode_spy):
    mode = Redelivers(run_mode.get())
    previous = run_mode.use(mode)
    yield mode
    run_mode.use(previous)


def mark_review_state(engine, task_uuid: str, seg_key: str, review_state: str) -> None:
    from sqlalchemy.orm import sessionmaker

    from app.database.models import TranscriptSegment
    from app.utils.identifiers import coerce_uuid

    with sessionmaker(bind=engine)() as db:
        marked = db.query(TranscriptSegment).filter(
            TranscriptSegment.task_uuid == coerce_uuid(task_uuid),
            TranscriptSegment.seg_key == seg_key,
        ).update({TranscriptSegment.review_state: review_state})
        db.commit()
    assert marked == 1


def correct_text(engine, task_uuid: str, seg_key: str, text: str) -> None:
    from sqlalchemy.orm import sessionmaker

    from app.repositories.correction_repository import (
        Correction,
        CorrectionField,
        CorrectionRepository,
    )

    with sessionmaker(bind=engine)() as db:
        recorded = CorrectionRepository.record_operation(
            db, task_uuid, [Correction(seg_key, CorrectionField.TEXT, text)])
    assert recorded is not None


def corrected_version_and_records(engine, task_uuid: str) -> tuple[list[dict], list[tuple]]:
    from sqlalchemy.orm import sessionmaker

    from app.database.models import CorrectionRecord
    from app.repositories.correction_repository import CorrectionRepository
    from app.utils.identifiers import coerce_uuid

    with sessionmaker(bind=engine)() as db:
        records = db.query(CorrectionRecord).filter(
            CorrectionRecord.task_uuid == coerce_uuid(task_uuid)).order_by(CorrectionRecord.id)
        return (CorrectionRepository.corrected_version(db, task_uuid),
                [(r.id, r.target, r.field, r.old_value, r.new_value, r.operation_id) for r in records])


@contextmanager
def segments_unwritable(engine):
    from sqlalchemy import text

    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TRIGGER segments_unwritable BEFORE INSERT ON transcript_segments "
            "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END"))
    try:
        yield
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TRIGGER segments_unwritable"))


FIRST_RUN = [
    (0.2, 0.8, 0, "おはよう。"),
    (0.9, 1.5, 1, "こんにちは。"),
    (2.3, 2.9, 0, "またね。"),
    (3.0, 3.6, 1, "じゃあね。"),
]
SECOND_RUN = [
    (0.2, 1.5, 0, "おはよ。"),
    (2.3, 3.6, 1, "こんにちわ。"),
    (4.4, 6.8, 0, "まったね。"),
]
FIRST_TEXTS = [line[3] for line in FIRST_RUN]
SECOND_TEXTS = [line[3] for line in SECOND_RUN]


class TestSegmentsAreSavedWithTheCompletion:
    def test_task_whose_segments_cannot_be_stored_fails(self, api, fake, test_engine):
        fake.script = [list(FIRST_RUN)]
        with segments_unwritable(test_engine):
            messages = transcribe(api, "uid-unwritable")

        assert codes(messages)[-1] == TaskStatus.FAILED
        task_uuid = messages[-1]["task_uuid"]
        assert api.get(f"/api/v1/history/{task_uuid}").json()["status"] == TaskStatus.FAILED
        assert stored_segments(api, task_uuid) == []


def completion_record(api, task_uuid: str) -> dict:
    record = api.get(f"/api/v1/history/{task_uuid}").json()
    return {"status": record["status"], "total_tokens": record["total_tokens"],
            "cost": record["cost"], "service_tier_used": record["service_tier_used"],
            "completed_at": datetime.fromisoformat(record["completed_at"]),
            "tail_loss_from_seconds": record["tail_loss_from_seconds"]}


def assert_broadcast_is_the_download(api, done: dict) -> None:
    for fmt in ("lrc", "srt", "vtt", "txt"):
        assert done["result"]["transcripts"][fmt] == download(api, done["task_uuid"], fmt), fmt


class TestCompletingTheSameTaskAgain:
    @pytest.fixture(autouse=True)
    def _priced_and_tail_loss(self, fake, settings, monkeypatch):
        fake.model_capabilities = replace(fake.model_capabilities, pricing="per_token")
        monkeypatch.setattr(settings, "flex_cost_discount", 0.5)
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 2.0)

    @pytest.fixture
    def task_uuid(self, api, fake, redelivery):
        fake.script = [list(FIRST_RUN), list(SECOND_RUN)]
        fake.usage = (200_000, 40_000)
        fake.service_tier = "flex"
        fake.model_version = "fake-model-001"
        done = transcribe(api, "uid-again")[-1]
        assert done["status_code"] == TaskStatus.COMPLETED
        assert [s["text"] for s in stored_segments(api, done["task_uuid"])] == FIRST_TEXTS
        assert done["result"]["tail_loss_from_seconds"] == pytest.approx(6.0)
        assert done["result"]["cost"] == pytest.approx(0.15)
        fake.usage = (400_000, 80_000)
        fake.service_tier = None
        fake.model_version = "fake-model-002"
        return done["task_uuid"]

    def test_without_corrections_the_new_result_replaces_all(
            self, api, redelivery, task_uuid, test_engine, db_session):
        first = completion_record(api, task_uuid)
        first_environment, prompt, _ = started_fields(db_session, task_uuid)
        assert first_environment["model_versions"] == ["fake-model-001"]

        done = redelivery.redeliver(task_uuid)

        assert done["status_code"] == TaskStatus.COMPLETED
        assert [s["text"] for s in stored_segments(api, task_uuid)] == SECOND_TEXTS
        frozen = frozen_original(test_engine, task_uuid)
        assert [line.split("] ")[-1] for line in frozen.splitlines()] == SECOND_TEXTS
        second = completion_record(api, task_uuid)
        assert second["tail_loss_from_seconds"] is None
        assert started_fields(db_session, task_uuid) == (
            {**first_environment, "model_versions": ["fake-model-002"]}, prompt, False)
        assert (second["total_tokens"], second["cost"]) == (480_000, pytest.approx(0.60))
        assert second["service_tier_used"] == "standard"
        assert second["completed_at"] > first["completed_at"]
        assert_broadcast_is_the_download(api, done)
        assert done["result"]["tail_loss_from_seconds"] is None

    @pytest.mark.parametrize("touch", [
        lambda engine, task_uuid, keys: correct_text(engine, task_uuid, keys[0], "おはようございます。"),
        lambda engine, task_uuid, keys: mark_review_state(engine, task_uuid, keys[2], "verified"),
    ], ids=["corrected", "review-state-only"])
    def test_once_the_user_touched_the_task_its_result_is_kept(
            self, api, redelivery, task_uuid, test_engine, db_session, touch, app_log):
        touch(test_engine, task_uuid, [s["seg_key"] for s in stored_segments(api, task_uuid)])
        segments = stored_segments(api, task_uuid)
        version_and_records = corrected_version_and_records(test_engine, task_uuid)
        frozen = frozen_original(test_engine, task_uuid)
        first = completion_record(api, task_uuid)
        sources = started_fields(db_session, task_uuid)
        assert sources[0]["model_versions"] == ["fake-model-001"]

        done = redelivery.redeliver(task_uuid)

        assert done["status_code"] == TaskStatus.COMPLETED
        assert stored_segments(api, task_uuid) == segments
        assert corrected_version_and_records(test_engine, task_uuid) == version_and_records
        assert frozen_original(test_engine, task_uuid) == frozen
        second = completion_record(api, task_uuid)
        assert second["tail_loss_from_seconds"] == first["tail_loss_from_seconds"]
        assert started_fields(db_session, task_uuid) == sources
        assert second["status"] == TaskStatus.COMPLETED
        assert (second["total_tokens"], second["cost"]) == (480_000, pytest.approx(0.60))
        assert second["service_tier_used"] == "standard"
        assert second["completed_at"] > first["completed_at"]
        assert_broadcast_is_the_download(api, done)
        lrc = done["result"]["transcripts"]["lrc"]
        assert all(segment["text"] in lrc for segment in version_and_records[0])
        assert not any(text in lrc for text in SECOND_TEXTS)
        assert done["result"]["tail_loss_from_seconds"] == pytest.approx(6.0)
        assert (done["result"]["tokens_used"], done["result"]["cost"]) == (480_000, pytest.approx(0.60))
        assert [entry for entry in app_log if "保留原本的轉錄結果" in entry] == [
            f"任務已有校正紀錄或確認狀態，保留原本的轉錄結果 (task={task_uuid})"]

    def test_its_usage_stays_on_the_day_it_first_started(self, api, fake, redelivery, monkeypatch):
        first_day = datetime.now() - timedelta(days=90)
        next_day = first_day + timedelta(days=1)
        fake.script = [list(FIRST_RUN), list(SECOND_RUN)]
        monkeypatch.setattr(lifecycle, "datetime", clock_stopped_at(first_day))
        done = transcribe(api, "uid-next-day")[-1]
        monkeypatch.setattr(lifecycle, "datetime", clock_stopped_at(next_day))
        redelivery.redeliver(done["task_uuid"])

        files = {day["date"]: day["files"] for day in api.get("/api/v1/history/usage").json()["daily"]}
        assert files.get(first_day.date().isoformat()) == 1
        assert next_day.date().isoformat() not in files

    def test_failing_to_store_the_new_segments_leaves_the_old_ones_untouched(
            self, api, redelivery, task_uuid, test_engine):
        before = stored_segments(api, task_uuid)
        frozen = frozen_original(test_engine, task_uuid)

        with segments_unwritable(test_engine), pytest.raises(Exception, match="disk is full"):
            redelivery.redeliver(task_uuid)

        assert api.get(f"/api/v1/history/{task_uuid}").json()["status"] == TaskStatus.FAILED
        assert stored_segments(api, task_uuid) == before
        assert frozen_original(test_engine, task_uuid) == frozen


def usage_totals(api) -> dict:
    usage = api.get("/api/v1/history/usage").json()
    model = next((row for row in usage["by_model"] if row["model"] == FAKE_MODEL),
                 {"tokens": 0, "cost": 0.0, "files": 0})
    fields = ("tokens", "cost", "files")
    return {"daily": {key: sum(day[key] for day in usage["daily"]) for key in fields},
            "by_model": {key: model[key] for key in fields}}


class CancelFlagUnreadable:
    def __init__(self, inner):
        self._inner = inner

    def is_cancel_requested(self, task_id):
        return False

    def __getattr__(self, name):
        return getattr(self._inner, name)


class CancelWhilePricing:
    def __init__(self, inner):
        self._inner = inner

    def publish(self, message):
        if message.get("status_text") == "計算費用中":
            self._inner.request_cancel(message["task_uuid"])
        self._inner.publish(message)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class TestUsageOfTasksThatDidNotComplete:
    @pytest.fixture(autouse=True)
    def _priced_per_token(self, fake):
        fake.model_capabilities = replace(fake.model_capabilities, pricing="per_token")
        fake.usage = (200_000, 40_000)

    def test_failed_result_is_recorded_and_priced(self, api, fake):
        fake.script = [Fail("回應被阻擋")]
        end = transcribe(api, "uid-failed-billed")[-1]

        assert end["status_code"] == TaskStatus.FAILED
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert record["status"] == TaskStatus.FAILED
        assert "回應被阻擋" in record["error_message"]
        assert record["total_tokens"] == 240_000
        assert record["cost"] == pytest.approx(0.30)
        assert record["service_tier_used"] == "standard"
        assert record["audio_duration_seconds"] == pytest.approx(12.0, abs=0.1)

    def test_failure_without_any_usage_leaves_it_empty(self, api, fake):
        fake.usage = (0, 0)
        fake.script = [Fail("模型壞掉了")]
        end = transcribe(api, "uid-failed-unbilled")[-1]

        assert end["status_code"] == TaskStatus.FAILED
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert (record["total_tokens"], record["cost"]) == (None, None)

    def test_cancel_without_any_usage_leaves_it_empty(self, api, fake):
        fake.usage = (0, 0)
        fake.script = list(SCRIPT)
        end = cancel_after_the_provider_finished(api, fake, "uid-cancelled-unbilled")

        assert end["status_code"] == TaskStatus.CANCELLED
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert (record["total_tokens"], record["cost"]) == (None, None)

    def test_failure_after_the_cancel_was_recorded_is_billed_as_a_cancel(self, api, fake):
        fake.script = [Fail("回應被阻擋")]
        readable = run_mode.use(CancelFlagUnreadable(run_mode.get()))
        try:
            end = cancel_after_the_provider_finished(api, fake, "uid-failed-after-cancel")
        finally:
            run_mode.use(readable)

        assert end["status_code"] == TaskStatus.CANCELLED
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert record["status"] == TaskStatus.CANCELLED
        assert record["total_tokens"] == 240_000
        assert record["cost"] == pytest.approx(0.30)

    def test_cancel_while_the_result_is_being_saved_is_billed(self, api, fake, test_engine):
        fake.script = list(SCRIPT)
        previous = run_mode.use(CancelWhilePricing(run_mode.get()))
        try:
            with writes_fail(test_engine, "transcript_segments", "INSERT"):
                end = transcribe(api, "uid-cancel-while-saving")[-1]
        finally:
            run_mode.use(previous)

        assert end["status_code"] == TaskStatus.CANCELLED
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert record["status"] == TaskStatus.CANCELLED
        assert record["total_tokens"] == 240_000
        assert record["cost"] == pytest.approx(0.30)

    @pytest.mark.parametrize("split_retry, script", [
        (False, [[(0.2, 0.8, 0, "一つ目。")], Fail("模型壞掉了")]),
        (True, [[(0.2, 0.8, 0, "一つ目。")], Fail("模型壞掉了"), Fail("模型壞掉了")]),
    ], ids=["without-split-retry", "after-split-retry"])
    def test_chunks_finished_before_the_failure_are_billed_too(
            self, api, fake, settings, monkeypatch, split_retry, script):
        fake.model_capabilities = replace(
            fake.model_capabilities, single_pass_seconds=5.0, split_retry_on_failure=split_retry)
        monkeypatch.setattr(settings, "transcription_max_duration_seconds", 2)
        fake.script = list(script)
        end = transcribe(api, "uid-chunk-failed-billed")[-1]

        assert end["status_code"] == TaskStatus.FAILED
        assert len(fake.calls) == len(script)
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert record["total_tokens"] == 240_000 * len(script)
        assert record["cost"] == pytest.approx(0.30 * len(script))

    def test_chunks_finished_before_an_unexpected_error_are_billed_too(self, api, fake):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.script = [[(0.2, 0.8, 0, "一つ目。")], [("0.1", 0.8, 0, "二つ目。")]]
        end = transcribe(api, "uid-unexpected-error-billed")[-1]

        assert end["status_code"] == TaskStatus.FAILED
        assert len(fake.calls) == 2
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert record["status"] == TaskStatus.FAILED
        assert record["total_tokens"] == 2 * 240_000
        assert record["cost"] == pytest.approx(2 * 0.30)

    def test_task_whose_segments_cannot_be_stored_is_billed(self, api, fake, test_engine):
        fake.script = list(SCRIPT)
        with writes_fail(test_engine, "transcript_segments", "INSERT"):
            end = transcribe(api, "uid-unwritable-billed")[-1]

        assert end["status_code"] == TaskStatus.FAILED
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert record["status"] == TaskStatus.FAILED
        assert record["total_tokens"] == 240_000
        assert record["cost"] == pytest.approx(0.30)

    def test_usage_counts_failed_and_cancelled_tasks_but_only_completed_files(self, api, fake):
        before = usage_totals(api)
        fake.script = [list(SCRIPT[0]), Fail("回應被阻擋"), list(SCRIPT[0])]
        ends = [cancel_after_the_provider_finished(api, fake, "uid-usage-cancelled"),
                transcribe(api, "uid-usage-failed")[-1],
                transcribe(api, "uid-usage-completed")[-1]]
        after = usage_totals(api)

        assert codes(ends) == [TaskStatus.CANCELLED, TaskStatus.FAILED, TaskStatus.COMPLETED]
        for view in ("daily", "by_model"):
            assert after[view]["tokens"] - before[view]["tokens"] == 3 * 240_000
            assert after[view]["cost"] - before[view]["cost"] == pytest.approx(3 * 0.30)
            assert after[view]["files"] - before[view]["files"] == 1
