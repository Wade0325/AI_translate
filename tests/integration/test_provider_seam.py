"""接縫 1：透過 API 跑完一個單檔任務，只把供應商換成假供應商（#106、#111、#113）。

其他都走真的：TestClient、sqlite、行程內執行模式、WebSocket 狀態廣播，以及
用 numpy／soundfile 產生的合成音檔經真實的 ffmpeg 轉檔、去靜音、切音檔、取得長度。
測試只從外部觀察：狀態廣播、API 回應、存下來的任務紀錄與片段、可以下載的輸出格式與
保留音檔，以及暫存資料夾裡有沒有留下檔案。唯一的例外是凍結的原始轉錄副本（ADR-0007）：
還沒有讀它的介面，只能從任務紀錄看（見 :func:`frozen_original`）。
"""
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


# ─── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def settings():
    from app.core.config import get_settings
    return get_settings()


class RecordingRunMode:
    """包住行程內轉接器，記下 revoke 的參數，其餘照轉。

    行程內執行模式不能強制終止執行緒、會忽略 terminate，「依模型能力決定要不要強制終止」
    只在執行模式的介面上看得到，所以在這個接縫上記錄。
    """

    def __init__(self, inner):
        self._inner = inner
        self.revoked = []

    def revoke(self, task_id, terminate=False):
        self.revoked.append((task_id, terminate))
        self._inner.revoke(task_id, terminate)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class RevokesLost:
    """撤銷送不到（Docker 模式的 worker 離線），其餘照轉；用 ``run_mode.use`` 換上。"""

    def __init__(self, inner):
        self._inner = inner

    def revoke(self, task_id, terminate=False):
        pass

    def __getattr__(self, name):
        return getattr(self._inner, name)


class CancelFlagsDown:
    """任務結束時清不掉取消旗標（Docker 模式的 Redis 剛好斷線），其餘照轉；用 ``run_mode.use`` 換上。"""

    def __init__(self, inner):
        self._inner = inner

    def clear_cancel(self, task_id):
        raise ConnectionError("Redis 連不上")

    def __getattr__(self, name):
        return getattr(self._inner, name)


class FinishingHeld:
    """任務收尾到最後一步（清掉取消旗標）時停住，直到測試放行；其餘照轉。用 ``run_mode.use`` 換上。"""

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
    """派送停在交給執行模式之前，直到測試放行；其餘照轉。用 ``run_mode.use`` 換上。"""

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
    """交給執行模式時出錯（例如應用程式正在關閉、Docker 模式的 Redis 斷線），其餘照轉；
    用 ``run_mode.use`` 換上。例外的文字帶著不該讓使用者看到的連線字串。"""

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
    """任務交出去、也開始了，交出去的那一步卻回報出錯（Docker 模式的 Redis 收下訊息之後才斷線），其餘照轉；
    用 ``run_mode.use`` 換上。"""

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
    # 先等任務跑完再換回：任務的取消檢查會呼叫 run_mode.get()
    in_process_run_mode.close(wait=True)
    run_mode.use(previous)


@pytest.fixture
def api(api, run_mode_spy, fake):
    """換上記錄撤銷的執行模式與假供應商。結束時假供應商先放行還停著的轉錄，再等任務跑完。"""
    return api


# ─── helpers ─────────────────────────────────────────────────────────────────

def receive_until_terminal(ws) -> list[dict]:
    messages = []
    while True:
        message = receive(ws)
        messages.append(message)
        if message["status_code"] in TERMINAL:
            return messages


def submit(ws, filename: str, provider: str = "fake", model: str = FAKE_MODEL,
           original_filename: str | None = None, **fields):
    """送出單檔任務；沒給原檔名時用上傳後的檔名。fields 是請求的其他欄位，例如提示詞與使用者文稿。"""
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
    """上傳（音檔的有聲段與長度見 synthetic_audio）、送出，收下這個任務的所有廣播直到結束。"""
    filename = upload(api, name, voiced, length)
    with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws:
        submit(ws, filename, original_filename=name, **fields)
        return receive_until_terminal(ws)


def cancel_after_the_provider_finished(api, fake, file_uid: str) -> dict:
    """上傳、送出，在供應商轉錄時取消；供應商不理會取消、照樣轉完手上這一段。回傳任務自己宣告的
    結果（取消端點的廣播之後那一則）。"""
    fake.ignores_cancel = True
    fake.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        cancel_when_dispatched(api, file_uid)
        receive_until_terminal(ws)  # 取消端點的廣播
        fake.hold.set()
        return receive_until_terminal(ws)[-1]


def task_rejection(api, file_uid: str, filename: str | None = None, **submit_args) -> str:
    """送出一個該被拒絕的單檔任務，回傳拒絕的訊息；沒給上傳檔名時先上傳一個音檔。

    被拒絕時只回一則 FAILED 就關閉連線（1008），而且沒有派送任何任務。
    """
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
    """送出只有一個檔案（f1）、該被拒絕的批次，回傳拒絕的訊息。

    fields 是批次層級的欄位（預設用假供應商），file_fields 是那個檔案的欄位。
    """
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
    """任務紀錄裡凍結的原始轉錄副本（ADR-0007）。

    下載不讀它，也還沒有讀它的介面（v0.2 的校正才會用到），只能從任務紀錄看。
    """
    from sqlalchemy.orm import sessionmaker

    from app.repositories.history_repository import HistoryRepository

    with sessionmaker(bind=engine)() as db:
        return HistoryRepository().get_log_by_uuid(db, task_uuid).lrc_content


def started_fields(db_session, task_uuid: str) -> tuple:
    """任務開始轉錄時記下的（#343）：(轉錄環境, 送出的提示詞, 有沒有附使用者文稿)。"""
    record = task_record(db_session, task_uuid)
    environment = record.transcription_environment
    return (json.loads(environment) if environment else None, record.sent_prompt,
            record.user_supplied_text_attached)


def in_voiced_region(t: float) -> bool:
    return any(lo - 0.5 <= t <= hi + 0.5 for lo, hi in VOICED)


def retained_files(data_dir) -> list[str]:
    """保留區裡的檔案。"""
    store = data_dir / "audio_store"
    return sorted(p.name for p in store.iterdir()) if store.exists() else []


def kept_uploads(data_dir) -> list[bytes]:
    """暫存上傳資料夾裡還留著的檔案內容。"""
    return [(data_dir / "temp_uploads" / name).read_bytes() for name in leftovers(data_dir)]


def block_audio_store(data_dir) -> None:
    """保留區寫不進去：它的位置被一個檔案佔住，建不了資料夾。"""
    (data_dir / "audio_store").write_bytes(b"")


def run_startup_sweep(engine) -> None:
    """app 啟動時的清掃：卡在處理中的單檔任務記成失敗。

    門檻給 0 小時，當成任務已經逾時；例如 Docker 模式重啟 API 時，還在 GPU worker 上
    跑的長任務也會被記成失敗。
    """
    from sqlalchemy.orm import sessionmaker

    from app.repositories.transcription_log_repository import TranscriptionLogRepository

    with sessionmaker(bind=engine)() as db:
        TranscriptionLogRepository().mark_stale_processing_failed(db, max_age_hours=0)


def codes(messages: list[dict]) -> list[str]:
    return [m["status_code"] for m in messages]


# ─── 單檔任務跑完 ───────────────────────────────────────────────────────────

SCRIPT = [[
    (0.2, 1.5, 0, "おはよう。"),
    (2.3, 3.6, 1, "こんにちは。"),
    (4.4, 5.6, 0, "またね。"),
]]
TEXTS = ["おはよう。", "こんにちは。", "またね。"]
USER_TEXT = "おはよう。\nこんにちは。\nまたね。"
"""使用者文稿：使用者自己提供的完整文字稿，模型只替它補上時間戳（#66）。"""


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
        # 沒超過單次能處理的長度：整個語音視圖一次送進供應商
        assert len(fake.calls) == 1

    def test_status_says_only_what_it_is_doing_from_queued_to_done(self, api, fake):
        # 檔案卡照著寫的就是這些（#420）：只寫現在在做什麼，供應商回報的進度數字接在後面。連續兩則相同的，畫面上是同一句
        fake.reports = ["轉錄中 1/2 分鐘", "轉錄中 2/2 分鐘"]
        messages = transcribe(api, "uid-statuses")

        shown = [text for text, _ in groupby(m["status_text"] for m in messages)]
        assert shown == ["排隊中", "準備中", "分析靜音中", "轉錄中 1/2 分鐘", "轉錄中 2/2 分鐘", "還原時間中",
                         "整理結果中", "計算費用中", "完成"]

    def test_the_chosen_device_reaches_the_provider(self, api, fake):
        # 轉錄頁選的裝置（#406）一路帶到建立轉接器：本機照它決定用顯卡還是 CPU
        assert codes(transcribe(api, "uid-device", device="cpu"))[-1] == TaskStatus.COMPLETED
        assert fake.devices == ["cpu"]

    def test_without_a_device_the_provider_decides(self, api, fake):
        # 沒帶裝置（Docker 模式、研究區的回歸比對、改版前的畫面）：照轉錄那台電腦偵測的結果
        transcribe(api, "uid-no-device")
        assert fake.devices == [None]

    def test_result_counts_the_speakers_in_the_segments(self, api, fake):
        # 結果頁的說話者人數是轉錄結果裡實際出現的說話者編號（S0、S1 兩位），不是使用者填的人數（#13 Q1）
        assert transcribe(api, "uid-speakers")[-1]["result"]["speaker_count"] == 2

    def test_result_counts_one_speaker_when_no_segment_has_one(self, api, fake):
        # Gemini 沒寫說話者代號的行沒有說話者編號：沒有說話者標記的行都算同一位說話者（ADR-0008），人數是 1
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
        # 宣告結果之前就已釋放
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
        assert record["completed_at"] > record["request_timestamp"]  # 失敗也記下結束的時間（#426）

    # 按 token 計價的假模型套用預設價：音訊輸入每百萬 token 1.00 美元、輸出 2.50 美元
    # → 0.20 + 0.10；模型能力寫明免費的（例如本機）不收費，用量照記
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

        # 任務其實跑完了：照實記成完成，紀錄、片段與輸出格式都和宣告的結果一致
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
        # 進度只顯示最新一則：只報一次的提示會被下一則蓋掉。轉接器設的提示（例如用 CPU、可用的記憶體不夠時，#409）
        # 跟著之後的每一則處理中的廣播，這一段結束、轉接器拿掉之後就不帶
        fake.notice = "其他程式佔用了很多記憶體"
        fake.reports = ["假供應商：上傳中", "假供應商：轉錄中"]
        messages = transcribe(api, "uid-notice")

        texts = [m["status_text"] for m in messages]
        first, last = texts.index("假供應商：上傳中"), texts.index("假供應商：轉錄中")
        assert [m.get("progress_notice") for m in messages[first:last + 1]] == ["其他程式佔用了很多記憶體"] * 2
        # 轉接器設提示之前與拿掉之後，任務的處理中廣播明確寫沒有提示（None）：畫面收到沒帶這個欄位的訊息（例如連線
        # 中斷後接回時的第一則）時提示照樣留著，要靠這個才拿得掉
        others = [m for m in (*messages[:first], *messages[last + 1:])
                  if m["status_code"] == TaskStatus.PROCESSING and m["status_text"] != QUEUED_TEXT]
        assert others and all(m["progress_notice"] is None for m in others)
        # 結束的宣告不帶：畫面在完成、失敗、取消時一律拿掉
        assert messages[-1]["status_code"] == TaskStatus.COMPLETED
        assert "progress_notice" not in messages[-1]


# ─── 去靜音：語音視圖（#111） ───────────────────────────────────────────────

MOSTLY_VOICED = [(0.0, 10.0), (11.5, 21.5)]
"""有聲 0–10、11.5–21.5 秒，中間靜音 1.5 秒：語音佔比約 96%，不低於門檻。"""

EARLY_GAP = [(0.0, 5.0), (6.5, 21.5)]
"""有聲 0–5、6.5–21.5 秒，中間靜音 1.5 秒：語音佔比約 96%，不低於門檻。靜音的正中間在 5.75 秒，
不在音檔的正中間（10.75 秒）。"""

LONG_GAP = [(0.0, 6.0), (14.0, 20.0)]
"""有聲 0–6 秒、靜音 6–14 秒、有聲 14–20 秒。去靜音剪掉 6.3–13.7 秒（有聲段前後各留 0.3 秒），
語音視圖 12.6 秒，兩個有聲段在語音視圖的 6.3 秒交界。"""

JUNCTIONS = pytest.mark.parametrize(
    "junction", [6.3 - 5e-7, 6.3 - 1e-9, 6.3, 6.3 + 1e-9, 6.3 + 5e-7],
    ids=["5e-7-before", "1e-9-before", "exactly", "1e-9-after", "5e-7-after"])
"""LONG_GAP 的交界，以及浮點誤差讓它差一點點的情況，都在容許的 1e-6 秒以內。"""


class TestSpeechView:
    """測試環境和 CI 一樣沒有 Silero（tests/conftest.py 讓它 import 直接失敗）：去靜音只看音量，
    剪靜音與找切點都用不到 Silero。"""

    def test_mostly_silent_audio_is_sent_without_its_silences(self, api, fake):
        # 語音佔比 60%（見 VOICED），低於門檻：剪掉靜音、有聲段前後各留 0.3 秒，送進供應商的是
        # 0–2.3、4.7–7.3、9.7–12 秒接成的 7.2 秒
        fake.script = [[(0.2, 1.5, 0, "おはよう。"), (3.0, 3.6, 1, "こんにちは。"),
                        (5.5, 6.2, 0, "またね。")]]
        messages = transcribe(api, "uid-speech-only")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == [pytest.approx(7.2, abs=0.01)]
        # 片段的時間還原回原音檔：第二句落在第二個有聲段，第三句落在第三個
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["text"] for s in segments] == ["おはよう。", "こんにちは。", "またね。"]
        assert flat_times(segments) == pytest.approx([0.2, 1.5, 5.4, 6.0, 10.3, 11.0])

    def test_times_past_the_end_are_clamped_to_the_last_voiced_part(self, api, fake):
        # 模型給的時間超出 7.2 秒的語音視圖（例如浮點誤差）：還原成最後一個有聲段的結尾 12 秒，
        # 這一句不會被丟掉
        fake.script = [[(6.5, 7.6, 0, "またね。")]]
        messages = transcribe(api, "uid-past-the-end")

        assert flat_times(stored_segments(api, messages[-1]["task_uuid"])) == pytest.approx(
            [11.3, 12.0])

    def test_mostly_speech_audio_is_sent_as_it_is(self, api, fake):
        # 幾乎全是語音的音檔剪不到什麼：送原音檔，時間原樣存下
        fake.script = [[(0.5, 2.0, 0, "おはよう。"), (12.0, 13.5, 1, "こんにちは。")]]
        messages = transcribe(api, "uid-mostly-speech", voiced=MOSTLY_VOICED)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == [pytest.approx(21.5, abs=0.01)]
        assert flat_times(stored_segments(api, messages[-1]["task_uuid"])) == pytest.approx(
            [0.5, 2.0, 12.0, 13.5])

    def test_model_that_keeps_silences_gets_the_original_cut_at_silences(
            self, api, fake, data_dir):
        # 模型能力是不剪靜音：送原音檔，去靜音找到的靜音（2.3–4.7、7.3–9.7 秒）照樣當切點，
        # 切在正中間。單次只能處理 5 秒：12 秒的原音檔在 3.5 秒切開，後面 8.5 秒再在 8.5 秒切開
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, single_pass_seconds=5.0)
        fake.script = [[(0.5, 1.5, 0, "一つ目。")], [(2.0, 3.0, 1, "二つ目。")],
                       [(2.0, 3.0, 0, "三つ目。")]]
        messages = transcribe(api, "uid-keeps-silences")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([3.5, 5.0, 3.5], abs=0.01)
        # 每一段平移回原音檔的時間軸就是原音檔的時間，沒有要還原的剪掉的靜音。後面 8.5 秒切了
        # 兩層，片段 key 的前綴由外往內接
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert flat_times(segments) == pytest.approx([0.5, 1.5, 5.5, 6.5, 10.5, 11.5])
        assert [s["seg_key"] for s in segments] == ["a.0000", "b.a.0000", "b.b.0000"]
        assert leftovers(data_dir) == []

    def test_model_that_keeps_silences_leaves_mostly_speech_audio_to_silero(self, api, fake):
        # 幾乎全是語音的音檔（見 EARLY_GAP）：不剪靜音的模型也不拿找到的靜音當切點，和剪靜音的模型
        # 一樣交給 Silero，這類音檔的切法不變（#95）。測試環境沒有 Silero，所以切在正中間，不在
        # 5.75 秒的靜音。單次只能處理 16 秒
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
        # 一句在有聲段的交界說完，下一句在交界開始（見 LONG_GAP）。結束在交界的算前一段，在 6.3 秒
        # 結束；開始在交界的算後一段，在 13.7 秒開始：都不含中間剪掉的靜音（#109 的審查）。
        # 零長度的詞落在交界時，也不會結束得比開始早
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
        # 離交界 1e-5 秒，超過容許的 1e-6 秒，就不算落在交界上：交界前 1e-5 秒開始的一句屬於前一段，
        # 交界後 1e-5 秒結束的一句屬於後一段
        fake.script = [[(1.0, 6.3 + 1e-5, 0, "前半。"), (6.3 - 1e-5, 8.0, 1, "後半。")]]
        task_uuid = transcribe(api, "uid-near-junction", voiced=LONG_GAP)[-1]["task_uuid"]

        assert flat_times(stored_segments(api, task_uuid)) == pytest.approx(
            [1.0, 13.7 + 1e-5, 6.3 - 1e-5, 15.4], abs=1e-9)

    @JUNCTIONS
    def test_sentence_ending_on_a_junction_is_not_split_at_its_reading_point(
            self, api, fake, junction):
        # 一句話在交界剛好說完：從 1.0 秒到 6.3 秒，不到 12 秒，不在讀點斷行。結束算到剪掉的
        # 靜音之後（13.7 秒）的話，這句會被當成超過 12 秒，在讀點多斷一行
        fake.script = [[(1.0, junction, 0, "今日は、ありがとう。",
                         [("今", 1.0, 1.2), ("日", 1.2, 1.4), ("は", 1.4, 1.8),
                          ("ありがとう", 5.3, junction)])]]
        task_uuid = transcribe(api, "uid-junction-end", voiced=LONG_GAP)[-1]["task_uuid"]

        assert download(api, task_uuid, "lrc") == "[00:01.00]今日は、ありがとう。"
        assert download(api, task_uuid, "srt") == (
            "1\n00:00:01,000 --> 00:00:06,300\n今日は、ありがとう。\n")

    def test_kept_artifacts_record_what_was_sent(self, api, fake, settings, monkeypatch, data_dir):
        # 開了 VAD_KEEP_ARTIFACTS：送進模型的語音視圖與找到的有聲段存進 vad_artifacts/，給本機檢查
        # 切得對不對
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
        # 開了 VAD_KEEP_ARTIFACTS，產物卻存不進去（資料夾的位置被一個檔案佔住）：產物只是給本機
        # 檢查的，任務照樣完成，只剩語音的音檔照樣從暫存區清掉
        monkeypatch.setattr(settings, "vad_keep_artifacts", True)
        (data_dir / "vad_artifacts").write_bytes(b"")
        fake.script = list(SCRIPT)
        messages = transcribe(api, "uid-artifacts-blocked")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert leftovers(data_dir) == []


class TestVideo:
    """影片在上傳時就在本機抽出音訊（#258）：送進供應商的、保留下來的都只有音訊。"""

    def test_video_is_transcribed_from_its_audio_only(self, api, fake, data_dir):
        # 幾乎全是語音的聲音不去靜音，送進供應商的就是上傳時存下的檔案本身：抽出的 FLAC，不是影片
        fake.examine = stream_types
        fake.script = [[(0.5, 2.0, 0, "おはよう。"), (12.0, 13.5, 1, "こんにちは。")]]
        messages = transcribe(api, "uid-video", name="meeting.mp4", voiced=MOSTLY_VOICED)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.examined == [["audio"]]
        assert [path.suffix for path in fake.calls] == [".flac"]
        assert fake.durations == [pytest.approx(21.5, abs=0.1)]
        # 時間軸和影片相同：字幕疊回影片時對得上
        task_uuid = messages[-1]["task_uuid"]
        assert flat_times(stored_segments(api, task_uuid)) == pytest.approx([0.5, 2.0, 12.0, 13.5])
        # 保留音檔也是抽出的音訊，影片沒有留在電腦上
        retained = api.get(f"/api/v1/transcripts/{task_uuid}/audio")
        assert retained.headers["content-type"] == "audio/flac"
        assert 'filename="meeting.flac"' in retained.headers["content-disposition"]
        assert retained_files(data_dir) == [f"{task_uuid}.flac"]
        assert leftovers(data_dir) == []

    def test_video_with_silences_sends_only_the_speech(self, api, fake):
        # 語音佔比低、會去靜音的影片：送進供應商的是只剩語音的音檔，一樣只有音訊
        fake.examine = stream_types
        fake.script = [[(0.2, 1.5, 0, "おはよう。")]]
        messages = transcribe(api, "uid-video-speech-only", name="meeting.mp4")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.examined == [["audio"]]
        # 12 秒的聲音剪掉約 4.8 秒靜音（見 VOICED）；AAC 的編解碼讓長度差一點點，差多少看 ffmpeg 的版本
        assert fake.durations == [pytest.approx(7.2, abs=0.3)]


class TestVadTestEndpoint:
    """轉錄頁的去靜音與切點預覽：只跑去靜音與 Silero 的切點，不轉錄。

    是開發者工具（#13 Q6）：設定 ``DEV_TOOLS`` 沒開時，轉錄頁看不到，端點也不跑。
    """

    def test_is_off_unless_dev_tools_are_on(self, api, data_dir):
        # 一般使用者看不到，也不會在資料夾留下預覽產生的音檔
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
        # 測試環境沒有 Silero：去靜音照樣回報找到的有聲段，會不會剪和轉錄時用同一個門檻；
        # 只有要 Silero 的切點那一段失敗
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


# ─── 分段轉錄改讀模型能力 ───────────────────────────────────────────────────

EDGE_GAP = [(0.0, 0.5), (5.0, 12.0)]
"""有聲 0–0.5 秒、靜音 0.5–5 秒、有聲 5–12 秒。去靜音之後的語音視圖 8.1 秒，唯一的交界在 0.8 秒，
離開頭不到 1 秒。"""


class TestChunkedTranscriptionFollowsCapabilities:
    def test_longer_than_single_pass_is_split_at_silence(self, api, fake):
        # 語音視圖約 7 秒，單次只能處理 5 秒 → 在靜音邊界切成兩段。
        # FLAC 先經 ffmpeg 轉成 wav，切段也由 ffmpeg 完成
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
        # 片段 key 和以前一樣：前段加 a、後段加 b，重新轉錄時對得上使用者的校正（ADR-0007）
        assert [s["seg_key"] for s in segments] == ["a.0000", "b.0000", "b.0001"]
        assert "分段轉錄中" in [m["status_text"] for m in messages]

    def test_without_any_silence_the_audio_is_split_in_the_middle(self, api, fake):
        # 幾乎全是語音的音檔（見 MOSTLY_VOICED）不去靜音，語音視圖沒有靜音邊界，測試環境也沒有
        # Silero。單次只能處理 15 秒：21.5 秒的原音檔切在正中間，不整段送出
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
        # 單次只能處理 5 秒，切成兩段。兩段都以 Flex 完成才算 Flex、打五折；有一段退回標準就算標準
        # （兩次各 0.30 美元，價目見 TestSingleFileTask 的計價測試）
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
        # 切出的段、為了 Silero 轉成的 wav 與語音視圖的暫存檔，任務結束後都不留在電腦上
        fake.model_capabilities = replace(
            fake.model_capabilities, single_pass_seconds=5.0, split_retry_on_failure=split_retry)
        monkeypatch.setattr(settings, "transcription_max_duration_seconds", 2)
        fake.script = script
        messages = transcribe(api, "uid-chunk-files")

        assert codes(messages)[-1] == end
        assert leftovers(data_dir) == []

    def test_a_silence_too_close_to_an_edge_is_not_a_split_point(self, api, fake):
        # 唯一的靜音交界離開頭不到 1 秒（見 EDGE_GAP）：切在那裡的話前一段幾乎是空的，不當切點。
        # 測試環境也沒有 Silero，所以切在正中間
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.script = [[(0.2, 0.4, 0, "一つ目。")], [(0.5, 1.5, 1, "二つ目。")]]
        messages = transcribe(api, "uid-edge-silence", voiced=EDGE_GAP)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([4.05, 4.05], abs=0.01)

    def test_word_timings_follow_their_chunk(self, api, fake):
        # 逐字時間和片段一起平移、還原回原音檔：第二段是語音視圖的 4.9–7.2 秒，即第三個有聲段
        # 9.7–12 秒（見 TestSplitRetryAfterFailure）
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


# ─── 掉尾（#257） ───────────────────────────────────────────────────────────

def tail_loss_from(messages: list[dict]) -> float | None:
    """完成時廣播的可能掉尾的起點（原音檔的秒數）；沒有掉尾時是 None。"""
    return messages[-1]["result"]["tail_loss_from_seconds"]


def recorded_tail_loss_from(api, messages: list[dict]) -> float | None:
    """任務紀錄（History）記下的可能掉尾的起點。"""
    return api.get(f"/api/v1/history/{messages[-1]['task_uuid']}").json()["tail_loss_from_seconds"]


class TestTailLoss:
    """供應商提早停止輸出（本機的 MOSS 約輸出 16k token 就停，#94）：沒有回報錯誤，只是少了後面。
    任務照樣完成，已經轉出的部分照樣存下；任務記下可能掉尾的起點，畫面照它寫「從 mm:ss 起可能沒有
    轉錄到」。

    門檻改成 2 秒，合成音檔才不必很長：一段送去轉錄的音檔，最後一個片段之後扣掉去靜音找到的靜音，還有
    2 秒以上的聲音，就算可能掉尾。
    """

    @pytest.fixture(autouse=True)
    def _threshold(self, settings, monkeypatch):
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 2.0)

    def test_provider_stopping_early_is_recorded_with_where_it_stopped(self, api, fake):
        # 12 秒的音檔（見 VOICED）只轉出第一句就停了：後面兩個有聲段都沒轉到
        fake.script = [[(0.2, 1.5, 0, "おはよう。")]]
        messages = transcribe(api, "uid-stopped-early")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert tail_loss_from(messages) == pytest.approx(1.5)
        assert recorded_tail_loss_from(api, messages) == pytest.approx(1.5)
        assert [s["text"] for s in stored_segments(api, messages[-1]["task_uuid"])] == ["おはよう。"]

    def test_task_that_reaches_the_end_has_no_tail_loss(self, api, fake):
        # 最後一句在原音檔的 10.4–11.0 秒（見 TestSpeechView）：之後只剩 1 秒的聲音
        fake.script = list(SCRIPT)
        messages = transcribe(api, "uid-to-the-end")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert tail_loss_from(messages) is None
        assert recorded_tail_loss_from(api, messages) is None

    @pytest.mark.parametrize("remove_silence, script", [
        # 剪靜音的模型：送進去的是只剩語音的 4.9 秒，最後一句在語音視圖的 3.0–4.6 秒
        (True, [[(0.2, 1.5, 0, "おはよう。"), (3.0, 4.6, 1, "またね。")]]),
        # 不剪靜音的模型（本機）：送原音檔，最後一句在 5.4–7.0 秒，之後的 10 秒靜音靠語音視圖記下的
        # 靜音扣掉
        (False, [[(0.2, 1.5, 0, "おはよう。"), (5.4, 7.0, 1, "またね。")]]),
    ], ids=["cuts-silences", "keeps-silences"])
    def test_silence_after_the_last_segment_is_not_tail_loss(
            self, api, fake, remove_silence, script):
        # 最後一句之後又錄了 10 秒的靜音（例如會議結束忘了關錄音）：沒有聲音，就沒有沒轉到的內容
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=remove_silence)
        fake.script = script
        messages = transcribe(api, "uid-trailing-silence", voiced=[(0.0, 2.0), (5.0, 7.0)],
                              length=17.0)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert flat_times(stored_segments(api, messages[-1]["task_uuid"]))[-1] == pytest.approx(7.0)
        assert tail_loss_from(messages) is None

    def test_chunk_that_stopped_early_counts_even_when_the_last_chunk_reaches_the_end(
            self, api, fake):
        # 分段轉錄中間那一段提早停了（MOSS 在每一段都可能停在約 16k token，#24），最後一段卻轉到了結尾：
        # 起點是中間那一段停下的地方。模型不剪靜音、單次只能處理 5 秒，12 秒的原音檔切成 0–3.5、
        # 3.5–8.5、8.5–12 秒三段（見 test_model_that_keeps_silences_gets_the_original_cut_at_silences）
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, single_pass_seconds=5.0)
        fake.script = [[(0.5, 1.5, 0, "一つ目。")], [(0.2, 0.8, 1, "二つ目。")],
                       [(2.0, 3.0, 0, "三つ目。")]]
        messages = transcribe(api, "uid-middle-chunk-stopped")

        # 中間那一段只轉出原音檔的 3.7–4.3 秒，之後 4.7–7.3 秒的有聲段沒轉到；最後一句在 10.5–11.5 秒
        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert flat_times(stored_segments(api, messages[-1]["task_uuid"]))[-1] == pytest.approx(11.5)
        assert tail_loss_from(messages) == pytest.approx(4.3)

    def test_segments_without_an_end_count_from_their_start(self, api, fake):
        # Gemini 沒寫結束的行只有開始時間：最後一句在語音視圖的 1.0 秒開始，還原回原音檔也是 1.0 秒
        fake.script = [[(0.2, None, 0, "おはよう。"), (1.0, None, 1, "こんにちは。")]]
        messages = transcribe(api, "uid-no-end-stopped")

        assert tail_loss_from(messages) == pytest.approx(1.0)


# ─── 接續（#94） ────────────────────────────────────────────────────────────

TONE_A, TONE_B = 440, 660
SPEAKING = [(3.5 * i, 3.5 * i + 1.5, tone)
            for i, tone in enumerate([TONE_A, TONE_B, TONE_B, TONE_A, TONE_A, TONE_B, TONE_A, TONE_B])]
"""26 秒、8 句的合成音檔：每 3.5 秒說 1.5 秒，第 i 句在 3.5i–3.5i+1.5 秒；兩位說話者（正弦波的頻率）
交錯。語音佔比低於門檻，不剪靜音的模型拿每段靜音的正中間當切點（6.0、9.5、13.0 秒…）。"""
SPEAKING_STARTS = [start for start, _, _ in SPEAKING]


def heard_tone(segment: dict) -> int:
    """假供應商照音檔回答時寫在文字裡的頻率（取到 100 Hz）。"""
    return int(segment["text"].removesuffix("Hz"))


class TestContinuation:
    """接續（#94）：模型提早停止輸出時，從停下的地方附近再轉錄一次並接回，以免掉尾。

    假供應商照收到的音檔回答（Listen），像本機的 MOSS：只輸出結束在這段音檔 15 秒以內的句子就停（像 MOSS
    輸出到約 16k token 就停），說話者編號照它聽到的先後。模型不剪靜音、允許接續，和本機一樣。重疊改成 4 秒、
    每次至少推進 2 秒，掉尾的門檻改成 2 秒，合成音檔才不必很長。

    第一次轉出前 4 句（到 12 秒）就停。接續從 12 秒往前 4 秒的 8 秒，對齊之前的靜音 6.0 秒，送 6–26 秒；
    假供應商又只轉出 15 秒以內的（原音檔的 7–19 秒），接在 12 秒。第二次從 19 秒往前、對齊到 13.0 秒，
    送 13–26 秒，轉到結尾。
    """

    @pytest.fixture(autouse=True)
    def _like_local(self, fake, settings, monkeypatch):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, continuation=True)
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 2.0)
        monkeypatch.setattr(settings, "continuation_overlap_seconds", 4.0)
        monkeypatch.setattr(settings, "continuation_min_progress_seconds", 2.0)

    @pytest.mark.parametrize("reports", [True, False], ids=["reported", "unaware"])
    def test_stopping_early_is_continued_to_the_end(self, api, fake, reports):
        # reported：模型知道自己停早了，回報擔保轉錄到哪一秒（像 MOSS 用完生成預算）。unaware：模型不知道
        # （像 MOSS 在約 16k token 自己停下，輸出完整），照樣看最後一句之後還有聲音
        fake.script = [Listen(stops_after=15.0, reports=reports)] * 3
        messages = transcribe(api, "uid-continued", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([26.0, 20.0, 13.0], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        # 每一句剛好一次：重疊區轉了兩次的句子只留一份
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS, abs=0.01)
        assert flat_times(segments)[-1] == pytest.approx(26.0, abs=0.01)
        assert [s["seg_key"] for s in segments] == [
            "0000", "0001", "0002", "0003", "c1.0002", "c1.0003", "c2.0002", "c2.0003"]
        assert tail_loss_from(messages) is None
        assert recorded_tail_loss_from(api, messages) is None
        # 處理中的狀態說明從哪裡接續（供應商的進度從接續段的開頭重新算起），不寫接續了幾次（#94 第 3 題）
        assert [m["status_text"] for m in messages if "接續" in m["status_text"]] == [
            "從 00:06 接續轉錄", "從 00:13 接續轉錄"]

    def test_task_with_user_text_is_not_continued(self, api, fake):
        # 附了使用者文稿時不接續（#66）：接續段拿到的仍是整份文稿，時間戳會對錯地方。停下的地方照樣寫出
        # 可能沒有轉錄到
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-user-text-not-continued", voiced=SPEAKING,
                              user_supplied_text=USER_TEXT)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 1
        assert tail_loss_from(messages) == pytest.approx(12.0, abs=0.01)

    def test_speakers_of_the_continuation_are_matched_to_the_earlier_ones(self, api, fake):
        # 接續段從第 3 句（B）聽起，B 是它的 S0、A 是 S1，和第一次相反；重疊區兩邊同時說話的配成同一位
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-continued-speakers", voiced=SPEAKING)

        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert len(segments) == len(SPEAKING)
        assert {(heard_tone(s), s["speaker"]) for s in segments} == {(400, "S0"), (700, "S1")}

    def test_gives_up_after_the_last_attempt_and_says_where_it_stopped(
            self, api, fake, settings, monkeypatch):
        # 最多接續 1 次：接續轉到 19 秒又停了，不再接續。任務照樣完成，保留已轉的部分，從 19 秒起可能
        # 沒有轉錄到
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
        # 卡住：接續只轉出重疊區裡的一句（原音檔的 7–8.5 秒），沒有轉到 12 秒之後
        Listen(stops_after=5.0),
        Fail("模型壞掉了"),
        TransientError("503 服務暫時無法使用"),
    ], ids=["stuck", "failed", "transient-errors"])
    def test_continuation_that_fails_or_gets_stuck_keeps_what_was_transcribed(
            self, api, fake, settings, monkeypatch, quick_transient_retries, again):
        # 接續失敗或卡住時不讓任務失敗（#94 第 1 題）：保留已轉的前 4 句，從 12 秒起可能沒有轉錄到。暫時
        # 錯誤照樣等一段時間重試，重試用完才放棄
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
        # #326：MOSS 用完生成預算時輸出被截斷、回報擔保點，擔保點之後的聲音不到門檻也接續，轉到結尾。
        # 門檻改成 10 秒：第一次轉到 12 秒，之後只剩 4 句共 6 秒的聲音
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 10.0)
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-short-truncated-tail", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([26.0, 20.0, 13.0], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS, abs=0.01)
        assert tail_loss_from(messages) is None

    def test_output_that_ended_by_itself_keeps_the_threshold(self, api, fake, settings, monkeypatch):
        # 同樣停在 12 秒，但模型沒有回報擔保點（像 MOSS 自己停下，輸出完整）：之後 6 秒的聲音不到
        # 10 秒的門檻，可能只是片尾音樂，不接續也不提示
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 10.0)
        fake.script = [Listen(stops_after=15.0, reports=False)] * 3
        messages = transcribe(api, "uid-short-untruncated-tail", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 1
        assert tail_loss_from(messages) is None

    @pytest.mark.parametrize("again, stopped", [
        # 次數用完：接續轉到 19 秒又被截斷，之後只剩 3 秒的聲音
        (Listen(stops_after=15.0), 19.0),
        # 卡住：接續只轉出重疊區裡的一句（原音檔的 7–8.5 秒），沒有轉到 12 秒之後
        (Listen(stops_after=5.0), 12.0),
    ], ids=["attempts-used-up", "stuck"])
    def test_truncated_output_that_is_given_up_says_where_it_stopped(
            self, api, fake, settings, monkeypatch, again, stopped):
        # #326：接續放棄時，擔保點之後的聲音不到門檻也照樣寫掉尾的起點，畫面提示可能沒有轉錄到
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 10.0)
        monkeypatch.setattr(settings, "continuation_max_attempts", 1)
        fake.script = [Listen(stops_after=15.0), again]
        messages = transcribe(api, "uid-short-truncated-tail-given-up", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 2
        assert tail_loss_from(messages) == pytest.approx(stopped, abs=0.01)
        assert recorded_tail_loss_from(api, messages) == pytest.approx(stopped, abs=0.01)

    def test_model_without_continuation_is_not_continued(self, api, fake):
        # Gemini 在 v0.1 不接續（#94 第 2 題）：停下就停下，只用掉尾的提示告訴使用者
        fake.model_capabilities = replace(fake.model_capabilities, continuation=False)
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-not-continued", voiced=SPEAKING)

        assert len(fake.calls) == 1
        assert tail_loss_from(messages) == pytest.approx(12.0, abs=0.01)

    def test_audio_that_ends_with_silence_is_not_continued(self, api, fake):
        # 最後一句之後只剩靜音：轉到結尾了，不接續
        fake.script = [Listen(stops_after=15.0)] * 3
        messages = transcribe(api, "uid-silent-end", voiced=SPEAKING[:4], length=26.0)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert len(fake.calls) == 1
        assert tail_loss_from(messages) is None

    def test_each_chunk_is_continued_on_its_own(self, api, fake, app_log):
        # 分段轉錄：單次只能處理 15 秒，26 秒切在最接近中點的靜音 13.0 秒，兩段各 13 秒。第一段只轉出
        # 10 秒以內的（前 3 句）就停在 8.5 秒。接續往前重疊 4 秒到 4.5 秒，但最多重疊到停下的地方的一半
        # （4.25 秒），這之間沒有靜音，就從 4.5 秒送這一段的結尾，切到第 2 句的最後半秒也沒關係：重疊區裡
        # 的用前段的。第二段一次轉完
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=15.0)
        fake.script = [Listen(stops_after=10.0), Listen(), Listen()]
        messages = transcribe(api, "uid-chunk-continued", voiced=SPEAKING)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([13.0, 8.5, 13.0], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["start"] for s in segments] == pytest.approx(SPEAKING_STARTS, abs=0.01)
        # 接續段聽到的是半句、第 3 句、第 4 句，只留第 4 句
        assert [s["seg_key"] for s in segments] == [
            "a.0000", "a.0001", "a.0002", "a.c1.0002", "b.0000", "b.0001", "b.0002", "b.0003"]
        assert tail_loss_from(messages) is None
        # 是哪一段停下的只寫進日誌（#420）
        assert [m["status_text"] for m in messages if "接續" in m["status_text"]] == ["從 00:04 接續轉錄"]
        assert [line for line in app_log
                if line.startswith("分段轉錄的第 1 段（00:00–00:13）在 00:08 提早停止，從 00:04 起接續")]

    def test_cancel_during_a_continuation_cancels_the_task(self, api, fake, data_dir):
        # 接續送出之後使用者取消：任務記成已取消，切出的接續音檔照樣清掉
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
    """和 SPEAKING 同樣的節奏（每 3.5 秒說 1.5 秒），說話者照 ``tones`` 的順序輪。"""
    return [(3.5 * i, 3.5 * i + 1.5, tone) for i, tone in enumerate(tones)]


TONE_C = 900


class TestSpeakersAcrossChunks:
    """跨段的說話者編號（#93）：分段轉錄的各段各自分離說話者，合併時用說話者嵌入把同一個人配成同一個編號。

    假供應商照收到的音檔回答（Listen），說話者編號照它在這段音檔裡聽到的先後，各段互相獨立，像本機的
    MOSS；假的說話者嵌入聽頻率（tests/support/fake_embedder.py），同一位說話者的相似度是 1。單次只能處理
    20 秒：26 秒的音檔切在最接近中點的靜音 13.0 秒，兩段各 13 秒，前一段是第 1–4 句、後一段是第 5–8 句。
    各段照原本的切法送出，只改說話者編號。
    """

    @pytest.fixture(autouse=True)
    def _like_local(self, fake):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, single_pass_seconds=20.0,
            align_speakers_across_chunks=True)

    def test_speakers_keep_their_numbers_in_the_next_chunk(self, api, fake, embedder, data_dir):
        # 後一段從第 5 句（B）聽起，自己把 B 編成 S0、A 編成 S1；嵌入把它們配回前一段的 S1、S0
        fake.script = [Listen(), Listen()]
        messages = transcribe(api, "uid-chunk-speakers",
                              voiced=turns(TONE_A, TONE_B, TONE_B, TONE_A, TONE_B, TONE_A, TONE_B, TONE_A))

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        # 送進模型的音檔和不對齊時相同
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
        # C 只在後一段說話：不是前一段的任何人，接在前一段用過的 S1 之後拿 S2
        fake.script = [Listen(), Listen()]
        messages = transcribe(api, "uid-chunk-speaker-new",
                              voiced=turns(TONE_A, TONE_B, TONE_A, TONE_B, TONE_C, TONE_A, TONE_C, TONE_B))

        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [(heard_tone(s), s["speaker"]) for s in segments] == [
            (400, "S0"), (700, "S1"), (400, "S0"), (700, "S1"),
            (900, "S2"), (400, "S0"), (900, "S2"), (700, "S1")]

    def test_without_the_embedder_the_next_chunk_gets_new_numbers(self, api, fake, embedder, app_log):
        # 嵌入用不了（例如權重載入失敗）：任務照樣完成，後一段的人都用新的編號，不沿用前一段的 S0、S1
        # （各段的說話者分離互相獨立，照原本的編號等於把不同段的 S0 當成同一個人），狀態說明寫明沒有對齊，
        # 原因在日誌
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
        # 一次就轉得完、也沒有接續：沒有可能是同一個人的兩個編號，不取嵌入
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=30.0)
        fake.script = [Listen()]
        messages = transcribe(api, "uid-one-pass-speakers",
                              voiced=turns(TONE_B, TONE_A, TONE_B, TONE_A))

        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [(heard_tone(s), s["speaker"]) for s in segments] == [
            (700, "S0"), (400, "S1"), (700, "S0"), (400, "S1")]
        assert embedder.opened == 0

    def test_model_without_it_keeps_each_chunks_own_numbers(self, api, fake, embedder):
        # 沒開的模型（例如本機的 VibeVoice + Qwen3-ASR）：說話者編號照各段自己的
        fake.model_capabilities = replace(
            fake.model_capabilities, align_speakers_across_chunks=False)
        fake.script = [Listen(), Listen()]
        messages = transcribe(api, "uid-chunks-own-numbers",
                              voiced=turns(TONE_A, TONE_B, TONE_B, TONE_A, TONE_B, TONE_A, TONE_B, TONE_A))

        segments = stored_segments(api, messages[-1]["task_uuid"])
        # 後一段從第 5 句（B）聽起，B 拿到 S0：和前一段的 A 同一個編號
        assert [(heard_tone(s), s["speaker"]) for s in segments][4:] == [
            (700, "S0"), (400, "S1"), (700, "S0"), (400, "S1")]
        assert embedder.opened == 0

    def test_new_number_from_a_continuation_is_matched_back(
            self, api, fake, embedder, settings, monkeypatch):
        # 接續（#94）照 TestContinuation：一次轉得完 26 秒，但第一次只轉到 12 秒，從 6.0 秒接續。重疊區
        # 6–12 秒裡只有 A（第 3、4 句），B 在接續段裡拿新的 S2（沒有重疊區的證據）；嵌入把它配回 S1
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
"""47 秒、4 句的合成音檔：每一句說 10 或 11 秒（不少於收斂時「說太少話」的 10 秒），A、B 輪流。"""
SPLIT_IN_FOUR = [(0.0, 10.0, 0, "一"), (12.0, 22.0, 1, "二"), (24.0, 34.0, 2, "三"), (36.0, 47.0, 3, "四")]
"""模型把 LONG_TURNS 分成 4 位：A、B 第二次說話時各拿到新的編號（像 MOSS 隔一段時間後換了編號）。"""


class TestSpeakerCountConvergence:
    """照所選人數收斂（#377）：本機選 2 到 8 人、分出的說話者比所選多時，用說話者嵌入收斂到所選人數；照模型判斷、
    1 人、不能指定人數以外的模型（Gemini 由提示詞寫人數）不收斂。只改說話者編號，時間、文字與片段 key 不變。

    假供應商照劇本把同一個人分成兩個編號；假的說話者嵌入聽頻率（tests/support/fake_embedder.py），同一位說話者
    的相似度是 1，不同的是 0。收斂的規則本身（說太少話的編號、同時說話、相似度的下限）見
    tests/unit/test_speaker_alignment.py 的 TestConvergingToTheSpeakerCount。
    """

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
        # 取嵌入時轉成的 wav 用完就清掉
        assert leftovers(data_dir) == []

    @pytest.mark.parametrize("speaker_count", ["auto", 1, 4, 5])
    def test_left_as_it_is_without_more_speakers_than_chosen(
            self, api, fake, embedder, speaker_count):
        # 照模型判斷、選 1 人不收斂；選的人數不比分出的少時不必收斂。都不取嵌入
        fake.script = [SPLIT_IN_FOUR]
        messages = transcribe(api, f"uid-converge-none-{speaker_count}", voiced=LONG_TURNS,
                              speaker_count=speaker_count)

        assert [s["speaker"] for s in stored_segments(api, messages[-1]["task_uuid"])] == [
            "S0", "S1", "S2", "S3"]
        assert embedder.opened == 0

    def test_model_that_is_told_the_count_is_left_as_it_is(self, api, fake, embedder):
        # Gemini 由提示詞寫人數（#352），不收斂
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
        # 單次只能處理 40 秒：53 秒的音檔切在最接近中點的靜音 23 秒。後一段把 A 分成 S0、S1（同一次分離裡
        # 的兩個編號，對齊不併，S1 拿新的 S2），B 是 S2（配回前一段的 S1）。選 2 人時再收斂，S2 併進 S0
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
        # 嵌入用不了（權重載入失敗，或取嵌入時讀不到音檔）：任務照樣完成、編號不變，狀態說明寫明沒有收斂，原因在
        # 日誌；結果比所選多，結果頁照 #351 第 4 點提醒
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
        # 分段轉錄對齊時嵌入就用不了：後面的段改用新的編號（#93），收斂不再建立一次嵌入，狀態說明兩件事都寫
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
    """說話者機率（GLOSSARY）：本機的模型給每個片段附上各說話者編號的機率，分段轉錄、接續與照所選人數收斂換說話者
    編號時，機率跟著換；存下來的片段只留它最後的說話者的機率（``speaker_confidence``），校正頁照它標出說話者
    不確定的片段。換的規則本身見 tests/unit/test_speaker_confidence.py。

    假供應商照片段的說話者編號附上機率（``fake.speaker_probs``），各段、各次接續都用同一份。說話者編號照各段、
    各次接續自己聽到的先後編，同一個人在不同段可能拿到不同的編號、附上不同的機率，看得出換編號時機率有沒有跟著換：
    沒跟著換時，換了編號的片段存下來的會是別人的機率。
    """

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
        # Gemini、VibeVoice 的片段沒有說話者機率
        fake.script = list(SCRIPT)
        messages = transcribe(api, "uid-speaker-confidence-unknown")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert [s["speaker_confidence"] for s in stored_segments(api, messages[-1]["task_uuid"])] == [
            None, None, None]

    def test_follows_the_numbers_matched_across_chunks(self, api, fake, embedder):
        # 照 TestSpeakersAcrossChunks：26 秒切成兩段。後一段從第 5 句（B）聽起，B 是它的 S0、A 是 S1，附上的
        # 機率也對調；對齊把它們配回 S1、S0，機率跟著換回去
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
        # 照 TestContinuation：第一次轉到第 4 句就停，接續兩次。第一次接續從第 3 句（B）聽起，B 是它的 S0、A 是
        # S1，和第一次相反；接回時配成同一位，第 5、6 句的機率跟著換回去。第二次接續的編號和前面相同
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
        # 照 TestSpeakerCountConvergence：選 2 人，S2 併進 S0、S3 併進 S1。S0 在 S0、S2 之間猶豫，兩個是同一位，
        # 不算不確定；S2 考慮過的 S9 沒有人用，不知道是誰，丟掉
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
    """空段（#327）：分段轉錄的一段跑完了，卻沒有轉錄出任何內容，例如會議錄影開頭的長段靜音或測試音。
    不讓任務失敗，其他段的片段照樣保留；這一段有沒有漏掉內容照掉尾的規則看。每一段都是空段時才失敗。

    模型像本機：不剪靜音、允許接續、不切段重試，單次只能處理 5 秒。12 秒的原音檔（見 VOICED）切成 0–3.5、
    3.5–8.5、8.5–12 秒三段（見 test_model_that_keeps_silences_gets_the_original_cut_at_silences）。
    """

    @pytest.fixture(autouse=True)
    def _like_local(self, fake):
        fake.model_capabilities = replace(
            fake.model_capabilities, remove_silence=False, continuation=True, single_pass_seconds=5.0)

    def test_nearly_silent_empty_chunk_keeps_the_other_chunks_without_a_notice(self, api, fake):
        # 中間那一段只有 2.6 秒的聲音（原音檔的 4.7–7.3 秒），不到掉尾的門檻（預設 60 秒）：近乎無聲，
        # 沒有內容不算漏掉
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
        # 門檻改成 2 秒：中間那一段的 2.6 秒聲音（例如測試音）算得上聲音，可能漏掉了內容，從這一段的開頭
        # （3.5 秒）起提示；從開頭接續等於重轉同一段，不接續。任務照樣完成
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
        # 每一段都是空段，或沒有分段、整個音檔都沒有內容：沒有轉錄結果，照第一個寫了原因的段回報失敗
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
        # #325：MOSS 在長段無聲處輸出一長串只有說話者標籤的段，丟掉之後沒有片段，但它回報轉到了 12 秒；
        # 之後還有人說話，從 12 秒附近接續，不是從開頭（從開頭等於重轉同一段，不會接續）。26 秒的音檔
        # 14 秒起才有人說話；單次長度照預設，不分段。接續往前重疊 4 秒到 8 秒（之前沒有靜音的切點），
        # 送 8–26 秒，轉到結尾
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
    """失敗後切段重試（#112）。去靜音之後 7.2 秒的語音視圖（見 VOICED）由三個有聲段接成，交界在 2.3 與
    4.9 秒；單次只能處理 5 秒，在 4.9 秒切成 4.9 秒與 2.3 秒兩段。失敗的段不短於 2 秒才切段重試。"""

    @pytest.fixture(autouse=True)
    def _two_chunks(self, fake, settings, monkeypatch):
        fake.model_capabilities = replace(
            fake.model_capabilities, single_pass_seconds=5.0, split_retry_on_failure=True)
        monkeypatch.setattr(settings, "transcription_max_duration_seconds", 2)

    def test_only_the_failed_chunk_is_split_and_retried(self, api, fake):
        # 第一段失敗：只把它切成兩段重試，切點照樣先找靜音，切在它之內的交界 2.3 秒；第二段沒有重送
        fake.script = [Fail("回應被阻擋"), [(0.2, 0.8, 0, "一つ目。")], [(0.2, 0.9, 1, "二つ目。")],
                       [(0.5, 1.5, 0, "三つ目。")]]
        messages = transcribe(api, "uid-split-retry")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([4.9, 2.3, 2.6, 2.3], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["seg_key"] for s in segments] == ["a.s0.0000", "a.s1.0000", "b.0000"]
        # 第二句在 a.s1 的 0.2 秒，是語音視圖的 2.5 秒，還原回原音檔是第二個有聲段的 4.9 秒；
        # 第三句在 b 的 0.5 秒，是語音視圖的 5.4 秒，是第三個有聲段的 10.2 秒
        assert flat_times(segments) == pytest.approx([0.2, 0.8, 4.9, 5.6, 10.2, 11.2])

    def test_chunk_without_any_silence_is_split_in_the_middle(self, api, fake):
        # 第二段（2.3 秒）之內沒有靜音邊界，測試環境也沒有 Silero：切段重試照樣切得開，切在正中間
        fake.script = [[(0.2, 0.8, 0, "一つ目。")], Fail("回應被阻擋"), [(0.2, 0.8, 1, "二つ目。")],
                       [(0.2, 0.8, 0, "三つ目。")]]
        messages = transcribe(api, "uid-split-retry-middle")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.durations == pytest.approx([4.9, 2.3, 1.15, 1.15], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["seg_key"] for s in segments] == ["a.0000", "b.s0.0000", "b.s1.0000"]
        assert flat_times(segments) == pytest.approx([0.2, 0.8, 9.9, 10.5, 11.05, 11.65])

    def test_the_replaced_attempt_is_billed_too(self, api, fake):
        # 失敗的那次照樣收費（例如 Gemini 的回應被阻擋）：四次呼叫的用量都記下，不只記成功的三次
        # （價目見 TestSingleFileTask 的計價測試，一次 0.30 美元）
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
        # 模型能力不允許切段重試，或第二段（2.3 秒）短於下限：直接回報失敗，寫明是第幾段、在原音檔
        # 的哪裡（語音視圖的 4.9–7.2 秒是第三個有聲段 9.7–12 秒）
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


# ─── 輸出格式從片段產生 ─────────────────────────────────────────────────────

INTERJECTION = [
    (0.5, 6.5, 1, "你拉不拉货。但是。",
     [("你", 0.5, 1.0), ("拉", 1.0, 1.5), ("不", 1.5, 2.0), ("拉", 2.0, 2.5),
      ("货", 2.5, 3.5), ("但", 4.0, 4.5), ("是", 4.5, 6.5)]),
    (3.0, 3.25, 0, "对", [("对", 3.0, 3.0)]),
]
"""像 AISHELL-4 會議錄音 4:07.6 的插話（ADR-0008）：S1 講到 3.5 秒，S0 在 3.0 秒插一句「对」；
「对」的詞是零長度。"""

class TestOutputFormatsFromSegments:
    @pytest.fixture
    def completed(self, api, fake):
        """片段帶逐字時間的任務；不去靜音，時間軸就是送進供應商的時間。只有一位說話者，照模型判斷（預設）
        的輸出不帶說話者標記。"""
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
        # 一個片段兩句，逐字時間讓下載在句尾斷行
        fake.script = [[(0.2, 2.6, 0, "おはよう。こんにちは。",
                         [("おはよう", 0.24, 0.9), ("こんにちは", 1.5, 2.56)])]]
        messages = transcribe(api, "uid-words")
        assert codes(messages)[-1] == TaskStatus.COMPLETED
        return messages[-1]

    @pytest.mark.parametrize("fmt, expected", [
        ("lrc", "[00:00.24]おはよう。\n[00:01.50]こんにちは。"),
        # SRT／VTT 的每一行在它最後一個詞的結束時結束（#96），不是下一行的開始或片段的結束；
        # 「おはよう」只講 0.66 秒，至少顯示 0.8 秒（ADR-0008）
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
        # 凍結的原始轉錄副本由輸出格式模組從轉錄結果產生，和下載的 LRC 只差在不論說話者人數都帶說話者標記：
        # 只有一位說話者、下載不帶時也帶（ADR-0007）
        task_uuid = completed["task_uuid"]
        assert download(api, task_uuid, "lrc") == "[00:00.24]おはよう。\n[00:01.50]こんにちは。"
        assert frozen_original(test_engine, task_uuid) == (
            "[00:00.24][S0] おはよう。\n[00:01.50][S0] こんにちは。")

    @pytest.fixture
    def across_cut_silence(self, api, fake):
        """一句話跨過被剪掉的靜音的任務。

        音檔見 LONG_GAP。送進供應商的「今日は、ありがとう。」從 1.0 到 8.0 秒，只有 7 秒；
        還原回原音檔是 1.0 到 15.4 秒。
        """
        fake.script = [[(0.8, 8.2, 0, "今日は、ありがとう。",
                         [("今", 1.0, 1.2), ("日", 1.2, 1.4), ("は", 1.4, 1.8),
                          ("ありがとう", 7.0, 8.0)])]]
        messages = transcribe(api, "uid-gap", voiced=LONG_GAP)
        assert codes(messages)[-1] == TaskStatus.COMPLETED
        return messages[-1]

    def test_silence_removed_inside_a_sentence_counts_toward_12_seconds(
            self, api, across_cut_silence):
        # 還原回原音檔超過 12 秒，在讀點斷開，第二行落在剪掉的靜音之後
        assert download(api, across_cut_silence["task_uuid"], "lrc") == (
            "[00:01.00]今日は、\n[00:14.40]ありがとう。")

    def test_subtitle_end_times_are_restored_to_the_original_timeline(
            self, api, across_cut_silence):
        # 「は」在 1.8 秒結束；「ありがとう」在語音視圖的 8.0 秒結束，還原回原音檔是 15.4 秒。
        # 結束時間和開始時間一樣取到 0.01 秒，不受還原時的浮點誤差影響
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
        # 像 AISHELL-4 會議錄音 4:07.6 的插話（ADR-0008）：S1 講到 3.5 秒，S0 在 3.0 秒插一句
        # 「对」，兩行同時顯示；「对」的詞是零長度，顯示最短的 0.8 秒。字幕依開始時間排序，
        # S1 的片段斷成的第二行排在「对」後面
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
        # 供應商只給開始時間：照以前，下一行的開始，最後一行加 5 秒
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
        fake.script = [[(0.25, None, 0, "おはよう。"), (2.5, None, 1, "こんにちは。")]]
        messages = transcribe(api, "uid-no-end")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert download(api, messages[-1]["task_uuid"], fmt) == expected

    def test_segment_without_text_and_word_without_a_time(self, api, fake):
        # 沒有文字的片段不產生行；有詞缺時間的片段不知道怎麼對到句子，整段一行
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
        fake.script = [[(0.2, 0.9, 0, None),
                        (1.0, 2.6, 1, "おはよう。こんにちは。",
                         [("おはよう", 1.04, 1.6), ("こんにちは", None, 2.56)])]]
        messages = transcribe(api, "uid-untimed", speaker_count=2)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        # 沒有文字的 S0 不在輸出裡，只剩一位說話者，不帶說話者標記
        assert download(api, messages[-1]["task_uuid"], "lrc") == (
            "[00:01.00]おはよう。こんにちは。")


# ─── 說話者人數（#351、#352） ────────────────────────────────────────────────

ONE_SPEAKER = [(0.2, 2.6, 0, "おはよう。こんにちは。", [("おはよう", 0.24, 0.9), ("こんにちは", 1.5, 2.56)])]
"""只有 S0 一位說話者。"""

# 人數做出來之前的任務下載的內容，和以前逐位元組相同。帶標記的 SRT／VTT 和
# TestOutputFormatsFromSegments 的插話相同；不帶標記的是以前 Multi-Speaker 關著時的結果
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
    # LRC、TXT 照片段的順序；行首沒有說話者標記，時間戳後面直接接文字
    "lrc": "[00:00.50]你拉不拉货。\n[00:04.00]但是。\n[00:03.00]对",
    "txt": "你拉不拉货。\n但是。\n对",
    # 沒有標記的行都算同一位說話者（ADR-0008）：不重疊，S1 的字幕在「对」開始時結束；也不上色
    "srt": "1\n00:00:00,500 --> 00:00:03,000\n你拉不拉货。\n\n"
           "2\n00:00:03,000 --> 00:00:03,800\n对\n\n"
           "3\n00:00:04,000 --> 00:00:06,500\n但是。\n",
    "vtt": "WEBVTT\n\n00:00:00.500 --> 00:00:03.000\n你拉不拉货。\n\n"
           "00:00:03.000 --> 00:00:03.800\n对\n\n"
           "00:00:04.000 --> 00:00:06.500\n但是。\n",
}
ONE_SPEAKER_LABELLED_LRC = "[00:00.24][S0] おはよう。\n[00:01.50][S0] こんにちは。"


def make_old_task(engine, task_uuid: str, multi_speaker: bool | None) -> None:
    """把任務紀錄改成人數做出來之前的樣子：沒有說話者人數，只有當時的 Multi-Speaker 開關（None 是開關
    做出來之前，#259）。片段與凍結的原始轉錄副本照舊。"""
    from sqlalchemy.orm import sessionmaker

    from app.repositories.history_repository import HistoryRepository

    with sessionmaker(bind=engine)() as db:
        record = HistoryRepository().get_log_by_uuid(db, task_uuid)
        record.speaker_count = None
        record.multi_speaker = multi_speaker
        db.commit()


def completed_again(engine, task_uuid: str) -> dict:
    """從任務紀錄重新產生完成時送給畫面的結果（批次取回、接回連線時用的那一份）。"""
    from sqlalchemy.orm import sessionmaker

    from app.tasks.lifecycle import completed_result

    with sessionmaker(bind=engine)() as db:
        return completed_result(db, task_uuid)


class TestSpeakerCount:
    """說話者人數決定輸出帶不帶說話者標記（#351 第 3 點）：整份當成同一位說話者（選 1 人）時不帶；照模型
    判斷與 2 到 8 人時，輸出裡有兩位以上的說話者才帶。片段與凍結的原始轉錄副本照樣有說話者編號。
    人數做出來之前的任務照當時 Multi-Speaker 開關的規則，下載結果不變。"""

    def finish(self, api, fake, file_uid: str, script, **fields) -> dict:
        fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
        fake.script = [list(script)]
        messages = transcribe(api, file_uid, **fields)
        assert codes(messages)[-1] == TaskStatus.COMPLETED
        return messages[-1]

    def downloads(self, api, task_uuid: str) -> dict:
        return {fmt: download(api, task_uuid, fmt) for fmt in ("lrc", "txt", "srt", "vtt")}

    def test_task_record_keeps_the_count_and_not_the_old_switch(self, api, fake, db_session):
        # 沒帶人數是照模型判斷；新任務不再寫 multi_speaker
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
        # 結果只有一位說話者：不帶。凍結的原始轉錄副本照樣帶
        end = self.finish(api, fake, "uid-count-auto-one", ONE_SPEAKER)

        assert download(api, end["task_uuid"], "lrc") == "[00:00.24]おはよう。\n[00:01.50]こんにちは。"
        assert end["result"]["speaker_count"] == 1
        assert frozen_original(test_engine, end["task_uuid"]) == ONE_SPEAKER_LABELLED_LRC

    def test_one_speaker_treats_the_whole_audio_as_one_speaker(self, api, fake, test_engine):
        # 選 1 人：模型分出兩位也不帶，所有行算同一位說話者、不重疊；結果頁的人數是 1。本機照舊分說話者、
        # 照舊存說話者編號（ADR-0007）
        end = self.finish(api, fake, "uid-count-one", INTERJECTION, speaker_count=1)
        task_uuid = end["task_uuid"]

        assert self.downloads(api, task_uuid) == INTERJECTION_UNLABELLED
        assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (1, 1)
        assert [s["speaker"] for s in stored_segments(api, task_uuid)] == ["S1", "S0"]
        assert frozen_original(test_engine, task_uuid) == INTERJECTION_LABELLED["lrc"]

    def test_count_different_from_the_result(self, api, fake):
        # 選了 3 人，結果有 2 位：照樣帶標記、照樣完成；完成時的結果帶著兩個數字，結果頁照它們提醒
        end = self.finish(api, fake, "uid-count-mismatch", INTERJECTION, speaker_count=3)

        assert self.downloads(api, end["task_uuid"]) == INTERJECTION_LABELLED
        assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (2, 3)

    def test_count_with_only_one_speaker_in_the_result_is_not_labelled(self, api, fake):
        # 選了 2 人、結果卻只有一位：不帶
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
        # 開關開著的舊任務只有一位說話者也帶，和以前相同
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


# ─── 模型不屬於供應商 ───────────────────────────────────────────────────────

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
        # 沒有跑到任何供應商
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
        # 被拒絕的任務不會執行，也沒有任務紀錄可以掛保留音檔：上傳檔不留在電腦上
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


# ─── 送出時上傳檔已經不在（#153） ────────────────────────────────────────────

class TestUploadGoneBeforeSubmit:
    def test_single_file_fails_instead_of_staying_in_progress(self, api, fake):
        # 同一個上傳檔已經送出過（例如在另一個分頁）：那個任務收尾時，上傳檔已經搬進保留區或刪掉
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
        # 任務紀錄存的是供應商清單上的名稱，不是請求的原樣：舊前端送 Google、直接呼叫 API
        # 的人可能送 GOOGLE，存下來都要是同一個值（#97）
        from app.repositories.transcription_log_repository import TranscriptionLogRepository

        fake.script = list(SCRIPT)
        task_uuid = transcribe(api, "uid-spelling", provider="FAKE")[-1]["task_uuid"]

        db_session.expire_all()
        assert TranscriptionLogRepository().get(db_session, task_uuid).provider == "fake"


# ─── 重新轉錄時舊連線還沒收尾（#203） ───────────────────────────────────────

class TestReTranscriptionBeforeTheOldConnectionEnds:
    """第一次轉錄的連線，伺服器還沒發現它已經斷了（例如電腦休眠、換網路），重新轉錄的新連線就連上來：
    伺服器先關掉舊連線、登記新連線，舊連線的處理流程之後才收尾。收尾只能動舊連線自己，新任務的
    狀態訊息才送得到畫面，檔案卡才不會停在處理中。"""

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
                old_connection.close()  # 舊連線的處理流程這時才收到斷線
                submit(ws, upload(api))
                assert receive_until_terminal(ws)[-1]["status_code"] == TaskStatus.COMPLETED

    def test_old_connection_failing_afterwards_keeps_the_new_one(self, api):
        with api.websocket_connect(self.PATH) as old:
            submit(old, upload(api))
            assert receive_until_terminal(old)[-1]["status_code"] == TaskStatus.COMPLETED

            with api.websocket_connect(self.PATH) as ws:
                # 舊連線已經被伺服器關掉，它的處理流程接著又收到訊息：在關掉的連線上收訊息會丟例外，
                # 走端點發生例外時的收尾
                ping(old)
                submit(ws, upload(api))
                assert receive_until_terminal(ws)[-1]["status_code"] == TaskStatus.COMPLETED


# ─── 排隊中與提交失敗（#24 門檻 4） ─────────────────────────────────────────

class TestQueuedAndNotSubmitted:
    """收到請求之後，畫面一定先收到排隊中（任務派送了）或失敗（沒有派送），不會停在「提交中」。"""

    def test_task_waiting_for_its_turn_reports_queued_until_it_starts(self, api, fake):
        fake.hold = threading.Event()
        fake.script = list(SCRIPT) * 2
        ahead_file, waiting_file = upload(api, "a.wav"), upload(api, "b.wav")

        with api.websocket_connect("/api/v1/ws/uid-ahead") as ahead, \
                api.websocket_connect("/api/v1/ws/uid-waiting-turn") as waiting:
            submit(ahead, ahead_file)
            assert fake.started.wait(TIMEOUT)
            # GPU 佇列只有一個 worker：第二個任務排在佇列裡，要等第一個轉完
            submit(waiting, waiting_file)
            queued = receive(waiting)
            fake.hold.set()
            assert codes(receive_until_terminal(ahead))[-1] == TaskStatus.COMPLETED
            turn = receive_until_terminal(waiting)

        assert (queued["status_code"], queued["status_text"]) == (TaskStatus.PROCESSING, QUEUED_TEXT)
        # 輪到它時，任務自己的進度接在排隊中後面；全都是同一個任務
        assert turn[0]["status_text"] == "準備中"
        assert codes(turn)[-1] == TaskStatus.COMPLETED
        assert {m["task_uuid"] for m in [queued, *turn]} == {queued["task_uuid"]}

    def test_queued_reaches_the_page_before_the_task_is_handed_over(self, api, fake):
        # 任務一開始就廣播進度：排隊中要在派送之前送到，才不會晚到、蓋掉進度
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
        # 沒有任務：紀錄與上傳檔都不留在電腦上，也沒有任務可以取消
        assert in_history(api, filename) == []
        assert leftovers(data_dir) == []
        cancel = api.post("/api/v1/transcription/uid-not-handed-over/cancel").json()
        assert cancel["reason"] == "not-started"
        # 原因只在 log
        assert "ConnectionError" in "\n".join(app_log)

    def test_task_whose_record_cannot_be_written_is_not_handed_over(
            self, api, fake, data_dir, test_engine, app_log):
        # 先寫紀錄才交出去：寫不進去（例如磁碟滿了）時任務不會開始，畫面照樣收到固定的失敗訊息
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
        # Docker 模式的 Redis 收下了、回應卻沒送到：worker 已經開始轉錄，不能把它的紀錄與音檔收掉
        fake.hold = threading.Event()
        fake.script = list(SCRIPT)
        filename = upload(api)
        previous = run_mode.use(HandedOverWithAnError(run_mode.get(), fake.started))
        try:
            with api.websocket_connect("/api/v1/ws/uid-delivered") as ws:
                submit(ws, filename)
                receive(ws)  # 排隊中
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
            ws.send_json({"filename": "a.wav"})  # 少了供應商、模型與原檔名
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

        # 沒有 file_uid：畫面把這批還在處理中的檔案都標成失敗
        assert message == {"client_id": "batch-not-handed-over", "status_code": TaskStatus.FAILED,
                           "status_text": SUBMISSION_FAILED_TEXT,
                           "error_code": ErrorCode.SUBMIT_FAILED, "error_message": None}
        assert closed.value.code == 1011
        assert leftovers(data_dir) == []


# ─── 排隊中的任務紀錄（#426） ────────────────────────────────────────────────

def in_history(api, keyword: str) -> list[dict]:
    """歷史紀錄裡檔名含 keyword 的任務，照送出的先後（端點給的清單是新的在前）。"""
    return api.get("/api/v1/history", params={"keyword": keyword}).json()["items"][::-1]


def clock_stopped_at(moment: datetime) -> type[datetime]:
    """一直停在 moment 的時鐘，換掉模組裡的 ``datetime``。"""

    class StoppedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    return StoppedClock


class TestQueuedTasksAreRecorded:
    """送出的當下就寫下任務紀錄：還沒輪到的是排隊中，開始轉錄時才變成處理中。"""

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

            # GPU 佇列只有一個 worker：第一個在轉，後面兩個在排隊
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
        # Windows 的時鐘一格約 15.6 毫秒：連續送出的幾個檔案會讀到同一個時間，照送出的時間排就分不出先後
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
        assert sent_at == sorted(set(sent_at))  # 一個比一個晚，沒有相同的

    def test_a_page_that_is_slow_to_receive_does_not_hold_up_other_submissions(self, api, fake):
        # 告訴畫面排隊中時要等瀏覽器收下：一個慢的連線不能擋住別的檔案送出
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
            assert in_history(api, "slow-page.wav") == []  # 還沒輪到它寫紀錄
        finally:
            received.set()
            slow.join(TIMEOUT)
        wait_until(lambda: [task["status"] for task in in_history(api, "slow-page.wav")] == [TaskStatus.COMPLETED])

    @pytest.fixture
    def behind_a_running_task(self, api, fake):
        """GPU 佇列只有一個 worker：先送出一個轉錄中的任務，之後送出的都排在它後面，直到呼叫 ``finish()``
        讓它轉完。"""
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

        record = task_record(db_session, end["task_uuid"])  # 清單不回處理時間，只能從任務紀錄看
        since_sent = (record.completed_at - record.request_timestamp).total_seconds()
        assert 0 < record.processing_time_seconds < since_sent - 0.4

    def test_cancelling_in_the_queue_is_recorded_at_once(self, api, fake, behind_a_running_task):
        # worker 離線、收不到撤銷：不必等它回來，按下取消紀錄就是已取消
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
        # 撤銷沒送到、任務也查不到取消旗標（例如旗標剛好在它查過之後才設）：紀錄已經是已取消，輪到時不開始
        with api.websocket_connect("/api/v1/ws/uid-cancel-unseen") as ws:
            submit(ws, upload(api, "cancel-unseen.wav"), original_filename="cancel-unseen.wav")
            seen = run_mode.use(CancelFlagUnreadable(RevokesLost(run_mode.get())))
            try:
                cancel_when_dispatched(api, "uid-cancel-unseen")
                receive_until_terminal(ws)  # 取消端點的廣播
                behind_a_running_task()
                own = receive_until_terminal(ws)
            finally:
                run_mode.use(seen)

        # 沒有處理中的進度，也沒有呼叫供應商；收尾照做，音檔照樣保留
        assert codes(own) == [TaskStatus.CANCELLED]
        assert len(fake.calls) == 1
        [task] = in_history(api, "cancel-unseen.wav")
        assert task["status"] == TaskStatus.CANCELLED
        assert api.get(f"/api/v1/transcripts/{task['task_uuid']}/audio").content == synthetic_audio()
        assert leftovers(data_dir) == []

    def test_a_withdrawn_task_does_not_come_back_when_its_turn_comes(
            self, api, fake, data_dir, behind_a_running_task):
        # 交出去的那一步回報出錯，任務其實已經在佇列裡：畫面說提交失敗、紀錄收掉了。使用者重新轉錄同一個檔案，
        # 收回的那個輪到時不轉錄、不寫紀錄，也不把新的那個說成已取消（畫面照檔案代號收訊息）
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
        # 取消之後刪掉了紀錄，離線的 worker 才輪到它：不再寫一筆，也不留著刪掉的任務的音檔
        name = f"deleted-{flag_seen}.wav"
        with api.websocket_connect("/api/v1/ws/uid-deleted") as ws:
            submit(ws, upload(api, name), original_filename=name)
            unreachable = RevokesLost(run_mode.get())
            previous = run_mode.use(unreachable if flag_seen else CancelFlagUnreadable(unreachable))
            try:
                cancel_when_dispatched(api, "uid-deleted")
                receive_until_terminal(ws)  # 取消端點的廣播
                [task] = in_history(api, name)
                assert api.delete(f"/api/v1/history/{task['task_uuid']}").status_code == 200
                behind_a_running_task()
                transcribe(api, "uid-after-deleted")  # 一次只轉一個：後面的轉完了，它就輪過了
            finally:
                run_mode.use(previous)

        assert len(fake.calls) == 2
        assert in_history(api, name) == []
        assert leftovers(data_dir) == []
        assert not [name for name in retained_files(data_dir) if name.startswith(task["task_uuid"])]


# ─── 連線中斷之後接回任務（#280） ───────────────────────────────────────────

def reattach(api, file_uid: str, task_uuid: str):
    """畫面在連線中斷之後重新連上，接回這個檔案送出的任務。"""
    return api.websocket_connect(f"/api/v1/ws/{file_uid}/tasks/{task_uuid}")


class TestReattachAfterTheConnectionDrops:
    """送出任務之後連線斷了：任務照樣在伺服器上跑。畫面重新連上時，先收到任務現在的狀態，
    之後照樣收到任務的進度與結果，檔案卡不會停在斷線前的那一則。"""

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
            # 完成時連同結果（四種輸出格式、計價、說話者人數），失敗時連同錯誤碼與細節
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
            # GPU 佇列只有一個 worker：第二個任務排在佇列裡，排隊中的時候連線就斷了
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
        # 例如紀錄已經刪掉了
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
        # 應用程式重新啟動了：執行模式裡一個任務都沒有；免安裝模式啟動時把還在處理中的紀錄記成失敗
        with run_mode_with(is_alive=lambda task_id: False):
            if swept:
                run_startup_sweep(test_engine)
            with reattach(api, "uid-restarted", task_uuid) as ws:
                state = receive(ws)
        fake.hold.set()

        assert (state["status_code"], state["error_code"]) == (TaskStatus.FAILED, ErrorCode.INTERRUPTED)
        assert state["task_uuid"] == task_uuid


# ─── 模型能力端點（#108） ───────────────────────────────────────────────────

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
# 前端只在這裡讀端點的欄位（供應商、模型與模型能力）
FRONTEND_PROVIDER_LIST_READER = REPO_ROOT / "frontend" / "src" / "utils" / "providerList.js"


def listed_capabilities(api) -> dict:
    """GET /providers 攤平成 {(供應商, 模型): 模型能力}。"""
    response = api.get("/api/v1/providers")
    assert response.status_code == 200
    return {(entry["provider"], item["model"]): item["capabilities"]
            for entry in response.json() for item in entry["models"]}


def listed_providers(api) -> dict:
    """GET /providers 依供應商名稱排成 {供應商: 清單上的那一項}。"""
    response = api.get("/api/v1/providers")
    assert response.status_code == 200
    return {entry["provider"]: entry for entry in response.json()}


def listed_fields(api) -> set:
    """GET /providers 回的所有欄位名稱：供應商（含上傳告知）、模型與模型能力。"""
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
        # 回的是供應商當下回報的模型能力，不是寫死的副本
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
        # 剪掉靜音之後 MOSS 的說話者分離變差（#95）：本機的模型送原音檔，只拿靜音的位置當切點
        listed = listed_capabilities(api)
        models = {(provider, model): c["remove_silence"] for (provider, model), c in listed.items()
                  if provider in ("local", "google")}

        assert models
        assert models == {(provider, model): provider == "google" for provider, model in models}

    def test_only_local_models_converge_to_the_speaker_count(self, api):
        # 本機的 MOSS 不能指定人數，選了 2 到 8 人時轉錄完照聲音收斂（#377）；Gemini 由提示詞寫人數（#352）
        listed = listed_capabilities(api)
        models = {(provider, model): c["converge_to_speaker_count"]
                  for (provider, model), c in listed.items() if provider in ("local", "google")}

        assert models
        assert models == {(provider, model): provider == "local" for provider, model in models}

    def test_only_gemini_models_take_user_text(self, api):
        # 轉錄頁只在所選的模型吃使用者文稿時提供附加的按鈕（#13 Q4）：Gemini 只替文稿補上時間戳（#66），
        # 本機的模型不支援
        listed = listed_capabilities(api)
        models = {(provider, model): c["accepts_user_text"] for (provider, model), c in listed.items()
                  if provider in ("local", "google")}

        assert models
        assert models == {(provider, model): provider == "google" for provider, model in models}

    def test_only_gemini_models_take_flex_and_batch(self, api):
        # 轉錄頁依這兩項停用本機選不了的處理模式（#162）
        listed = listed_capabilities(api)

        for (provider, model), c in listed.items():
            if provider in ("local", "google"):
                expected = provider == "google"
                assert (c["supports_flex"], c["supports_batch"]) == (expected, expected), model

    def test_says_which_providers_need_the_users_api_key(self, api):
        # 轉錄頁送出前依這一項確認設定了金鑰，不再寫死哪個供應商不用（#97）
        listed = listed_providers(api)

        assert listed["google"]["requires_api_key"] is True
        assert listed["local"]["requires_api_key"] is False

    def test_local_is_the_default_even_without_a_gpu(self, api):
        # 預設本機（ADR-0003）；沒有 GPU 的電腦也一樣，由轉錄頁說明原因、讓使用者自己改用
        # 會上傳音檔的 Gemini（#11 Q1）。清單不碰顯卡，所以和這台電腦有沒有顯卡無關
        response = api.get("/api/v1/providers")

        assert [entry["provider"] for entry in response.json()][:2] == ["local", "google"]

    def test_says_which_providers_transcribe_on_the_users_machine(self, api):
        # 轉錄頁選了這種供應商，先問那台機器能不能轉錄，不能就說明原因並停用 Start（#11）
        listed = listed_providers(api)

        assert listed["local"]["checks_transcribing_machine"] is True
        assert listed["google"]["checks_transcribing_machine"] is False

    def test_tells_where_the_audio_goes_and_links_the_terms(self, api):
        # 選 Gemini 時，設定頁與轉錄頁照這一項告訴使用者音檔會上傳、Google 怎麼使用，
        # 並連到條款原文（#231 Q6）；本機不送出音檔，沒有告知
        listed = listed_providers(api)

        notice = listed["google"]["upload_notice"]
        assert notice["terms_url"] == "https://ai.google.dev/gemini-api/terms"
        assert "上傳到 Google" in notice["text"]
        assert "免費層" in notice["text"]
        assert listed["local"]["upload_notice"] is None

    def test_names_providers_and_models_for_the_screen_default_model_first(self, api):
        # 轉錄頁先選供應商、再選它的模型，名稱與預設（清單上的第一個）都從這裡來（#97）
        listed = listed_providers(api)

        assert (listed["local"]["label"], listed["google"]["label"]) == ("本機", "Gemini")
        # 本機只列預設的 moss-align（#20），另外兩個模型見 TestHiddenModels
        assert [(m["model"], m["label"]) for m in listed["local"]["models"]] == [
            ("moss-align", "MOSS-Transcribe-Diarize"),
        ]
        # Gemini 照 Google 官方文件只列有免費層的正式版，預設是 Google 建議的一般用途模型（#393）
        gemini = listed["google"]["models"]
        assert [m["model"] for m in gemini] == [
            "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"]
        assert all(m["label"] == m["model"] for m in gemini)

    def test_listing_does_not_import_torch(self):
        # 列模型能力的是 API 行程（Docker 模式的 API 容器沒有顯卡，也不裝 torch）：
        # 依顯卡容量收斂的單次長度只在真的要轉錄的轉接器裡算。另開一個行程，記下任何
        # import torch 的嘗試（沒裝 torch 的 CI 上也抓得到），只看呼叫端點的那一段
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
        # 前端讀不到的欄位一律當成支援、不用金鑰（還沒載入時不限制）：欄位一改名，畫面就
        # 默默全部開放。端點的欄位是 snake_case，前端自己的名稱是 camelCase
        source = FRONTEND_PROVIDER_LIST_READER.read_text(encoding="utf-8")
        read = set(re.findall(r"\.([a-z]+(?:_[a-z]+)+)\b", source))

        assert {"accepts_prompt", "accepts_user_text", "supports_batch", "supports_flex",
                "remove_silence", "requires_api_key", "checks_transcribing_machine",
                "upload_notice", "terms_url"} <= read
        assert read <= listed_fields(api)



class TestHiddenModels:
    """畫面上不列出的模型（#20）：不在供應商清單上，送出任務照樣接受，留給評測與之後的版本。"""

    def test_hidden_model_is_not_listed_but_still_transcribes(self, api, fake):
        fake.info = replace(fake.info, hidden_models=frozenset({FAKE_MODEL}))
        fake.script = list(SCRIPT)

        assert listed_providers(api)["fake"]["models"] == []
        messages = transcribe(api, "uid-hidden")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.opened == 1

    def test_local_lists_only_the_default_model_and_keeps_the_others(self, api):
        # 選單只留 moss-align；moss-qwen3-asr 與舊版 VibeVoice 收起來，後端照樣認得（模型能力
        # 與名稱都在），評測的第二假設與之後的分歧標示還要用它們
        listed = [m["model"] for m in listed_providers(api)["local"]["models"]]

        assert listed == ["moss-align"]
        for model in ("moss-qwen3-asr", "vibevoice-qwen3-asr"):
            assert registry.model_capabilities("local", model).pricing == "free"
            assert registry.provider_info("local").model_labels[model]

# ─── 模型不吃的輸入（#108） ─────────────────────────────────────────────────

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
        # 整批都跑不了時先說批次：先說提示詞的話，使用者清掉之後還會再被拒一次
        fake.model_capabilities = replace(
            fake.model_capabilities, supports_batch=False, accepts_prompt=False)

        reason = batch_rejection(api, prompt="語助詞也要寫出來")

        assert "不支援批次" in reason
        assert fake.opened == 0


# ─── 模型不支援的處理模式（#162） ─────────────────────────────────────────────

class TestProcessingModeTheModelDoesNotSupport:
    def test_flex_on_model_without_flex_is_rejected_with_clear_error(self, api, fake):
        # 送給本機的 service_tier 以前會被默默忽略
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


# ─── 提示詞：補充說明接在提示詞範本後面（#144） ──────────────────────────────

class TestPromptIsTemplatePlusSupplement:
    """請求帶的提示詞是補充說明，空一行接在提示詞範本後面送出；範本是設定頁為這個供應商存的，
    沒存過就是系統內建的。批次照同一個規則，見 test_batch.py。"""

    @pytest.fixture(autouse=True)
    def _script(self, fake):
        fake.script = list(SCRIPT)

    def test_supplement_is_sent_after_the_built_in_template(self, api, fake):
        transcribe(api, "uid-supplement-built-in", source_lang="ja-JP", prompt="說話者是兩位主持人")

        # 系統內建範本裡要求 LRC 與時間戳的指示照樣送出，補充說明接在最後
        assert fake.prompts == [build_prompt(source_lang="ja-JP") + "\n\n說話者是兩位主持人"]

    def test_supplement_is_sent_after_the_template_saved_in_settings(
            self, api, fake, saved_prompt_template):
        saved_prompt_template("fake", "請把{source_lang}音檔轉成 LRC，時間戳寫成 [mm:ss.xxx]。")

        transcribe(api, "uid-supplement-saved", source_lang="ja-JP",
                   prompt='人名照寫：佐藤，每一行寫成 {"speaker": "S0"}')

        # 範本代入變數；補充說明照寫的送出，大括號不動
        assert fake.prompts == ["請把日文音檔轉成 LRC，時間戳寫成 [mm:ss.xxx]。\n\n"
                                '人名照寫：佐藤，每一行寫成 {"speaker": "S0"}']

    @pytest.mark.parametrize("prompt", [None, "", " \n"], ids=["null", "empty", "blank"])
    def test_without_a_supplement_the_saved_template_is_sent_alone(
            self, api, fake, saved_prompt_template, prompt):
        saved_prompt_template("fake", "請把{source_lang}音檔轉成 LRC。")

        transcribe(api, "uid-template-alone", source_lang="ja-JP", prompt=prompt)

        assert fake.prompts == ["請把日文音檔轉成 LRC。"]


# ─── 使用者文稿：只補時間戳（#66） ───────────────────────────────────────────

class TestUserSuppliedText:
    """附了使用者文稿時，模型只替它補上時間戳，不重新轉錄（#66）。

    提示詞帶著整份文稿，切開的段拿到的也是整份，時間戳會對錯地方；所以第一版整段一次送出：不分段轉錄、
    失敗後不切段重試，也不接續（接續的測試在 TestContinuation）。送進模型的音檔超過單次能處理的長度時，
    什麼都不送出，以失敗結束。"""

    @pytest.fixture(autouse=True)
    def _script(self, fake):
        fake.script = list(SCRIPT)

    def test_user_text_reaches_the_task_and_only_timestamps_are_asked_for(
            self, api, fake, saved_prompt_template):
        # 從 WebSocket 請求一路帶到任務：送進模型的是只補時間戳的提示詞，帶著整份文稿。設定頁存的提示詞範本
        # 要求的是重新轉錄，不用
        saved_prompt_template("fake", "請把{source_lang}音檔轉成 LRC。")

        messages = transcribe(api, "uid-user-text", source_lang="ja", user_supplied_text=USER_TEXT)

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert fake.prompts == [build_user_text_prompt(USER_TEXT, source_lang="ja")]
        assert USER_TEXT in fake.prompts[0]
        # 整段一次送出：去靜音之後的 7.2 秒（見 VOICED）
        assert fake.durations == pytest.approx([7.2], abs=0.01)

    def test_supplement_and_speaker_count_still_apply(self, api, fake):
        # 補充說明照樣接在後面；選了 2 人時寫明有幾位說話者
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
        # 去靜音之後 7.2 秒，單次只能處理 5 秒：分段的話每一段都拿到整份文稿，所以什麼都不送出，以失敗結束，
        # 寫明原因與下一步。暫存檔照樣清掉
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)

        end = transcribe(api, "uid-user-text-too-long", user_supplied_text=USER_TEXT)[-1]

        assert end["status_code"] == TaskStatus.FAILED
        assert end["error_code"] == ErrorCode.UNSUPPORTED_REQUEST
        assert "使用者文稿" in end["error_message"]
        assert "單次能處理" in end["error_message"]
        assert fake.calls == []
        assert leftovers(data_dir) == []

    def test_failure_is_not_split_and_retried(self, api, fake, settings, monkeypatch):
        # 切段重試的兩段也各自拿到整份文稿：失敗就以失敗結束，不切段重試
        fake.model_capabilities = replace(fake.model_capabilities, split_retry_on_failure=True)
        monkeypatch.setattr(settings, "transcription_max_duration_seconds", 2)
        fake.script = [Fail("回應被阻擋"), [(0.2, 0.8, 0, "おはよう。")], [(0.2, 0.8, 0, "またね。")]]

        end = transcribe(api, "uid-user-text-failed", user_supplied_text=USER_TEXT)[-1]

        assert end["status_code"] == TaskStatus.FAILED
        assert len(fake.calls) == 1


# ─── 轉錄環境與送出的提示詞（#343） ──────────────────────────────────────────

@pytest.fixture
def local_fake(fake):
    """註冊成「local」的假供應商：模型與模型能力照本機的 moss-align（不吃提示詞、在 GPU 佇列上轉錄），
    轉錄照劇本；測試結束後換回真的本機。"""
    from app.transcription.local.provider import local_provider

    fake.model = weights.MOSS_ALIGN
    fake.model_capabilities = local_provider.capabilities()[weights.MOSS_ALIGN]
    previous = registry.register("local", fake)
    yield fake
    registry.register("local", previous)


def test_a_local_task_records_its_environment_but_no_prompt(api, local_fake, db_session, monkeypatch):
    # 本機的轉錄環境有顯卡與驅動、模型權重釘住的 revision；本機的模型不吃提示詞，不記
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
    # 有顯卡的電腦選 CPU（#406）：轉錄環境記用的 CPU，不記沒用到的顯卡
    fake_torch(monkeypatch, card=RTX_4080)
    local_fake.script = list(SCRIPT)

    end = transcribe(api, "uid-local-cpu-environment", provider="local", model=weights.MOSS_ALIGN,
                     device="cpu")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    environment, _, _ = started_fields(db_session, end["task_uuid"])
    assert environment["gpu"] is None
    # 執行緒數是跑模型的行程會用的（#408：效能核心數，tests/conftest.py 的 Test CPU 是 6）
    assert environment["cpu"] == {"name": "Test CPU", "threads": fake_cpu.PERFORMANCE_CORES, "dtype": "float32",
                                  "single_pass_seconds": 300.0}


def test_a_task_cancelled_in_the_queue_records_no_environment(api, fake, db_session):
    # 轉錄環境與提示詞是開始轉錄時記的：在佇列裡就被取消、沒有開始的任務沒有
    fake.hold = threading.Event()
    fake.script = list(SCRIPT)
    running_file, queued_file = upload(api, "a.wav"), upload(api, "b.wav")

    with api.websocket_connect("/api/v1/ws/uid-running-environment") as running, \
            api.websocket_connect("/api/v1/ws/uid-queued-environment") as queued:
        submit(running, running_file)
        assert fake.started.wait(TIMEOUT)
        submit(queued, queued_file)  # GPU 佇列只有一個 worker：排在佇列裡
        cancel_when_dispatched(api, "uid-queued-environment")
        queued_end = receive_until_terminal(queued)[-1]
        fake.hold.set()
        running_end = receive_until_terminal(running)[-1]

    assert queued_end["status_code"] == TaskStatus.CANCELLED
    assert started_fields(db_session, queued_end["task_uuid"]) == (None, None, None)
    environment, prompt, _ = started_fields(db_session, running_end["task_uuid"])
    assert environment["model"] == FAKE_MODEL
    assert prompt == fake.prompts[0]


# ─── 中文照引擎寫的存（#395） ────────────────────────────────────────────────

class TestEngineTextIsKept:
    def test_chinese_task_is_stored_and_downloaded_as_the_engine_wrote_it(
            self, api, fake, test_engine):
        # #395 拿掉了 OpenCC 的簡轉繁：本機的模型寫簡體就存簡體，存下的片段、四種下載、完成時的廣播
        # 與凍結的原始轉錄副本都是引擎寫的文字（繁體輸出之後改由 LLM 後處理負責）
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


# ─── 取消 ────────────────────────────────────────────────────────────────────

# 前端只在這裡讀取消端點的回應，並依沒有取消的原因顯示不同的提示（#161）
FRONTEND_CANCEL_RESPONSE_READER = REPO_ROOT / "frontend" / "src" / "utils" / "cancelOutcome.js"


def cancel_while_finishing(api, file_uid: str) -> tuple[dict, list[dict]]:
    """任務已經記下完成、還在收尾時按下取消；回傳取消端點的回應，與畫面收到的訊息。"""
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
            # GPU 佇列只有一個 worker：第二個任務排在佇列裡
            submit(queued, queued_file)

            cancel_when_dispatched(api, queued_uid)
            queued_end = receive_until_terminal(queued)[-1]
            assert queued_end["status_code"] == TaskStatus.CANCELLED

            cancel_when_dispatched(api, running_uid)
            # 不放行：假供應商只能從進度與取消物件得知取消，停下之後任務自己回報已取消
            endpoint_end = receive_until_terminal(running)[-1]
            task_end = receive_until_terminal(running)[-1]
            assert codes([endpoint_end, task_end]) == [TaskStatus.CANCELLED] * 2
            assert {m["status_text"] for m in (queued_end, endpoint_end, task_end)} == {"已取消"}
            assert fake.cancelled == 1

        # 能不能強制終止照模型能力：排隊中的任務也照它送，剛好輪到、開始執行的才停得下來
        queued_revoke, running_revoke = run_mode_spy.revoked
        assert queued_revoke[1] is terminate
        assert running_revoke[1] is terminate

        assert len(fake.calls) == 1  # 排隊中的那個從沒開始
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
            # GPU 佇列只有一個 worker：第二個任務排在佇列裡，撤銷之後就不會開始
            submit(queued, queued_file)
            cancel_when_dispatched(api, "uid-queued")
            queued_end = receive_until_terminal(queued)[-1]
            fake.hold.set()
            receive_until_terminal(running)

        # 沒開始的任務照樣收尾，和開始前才發現被取消的任務一樣：記成已取消，
        # 上傳檔照保留設定搬進保留區或刪掉，不留在暫存區；取消旗標也清掉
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
        # 檔名在整個測試資料庫裡唯一：之後從歷史紀錄用檔名找到它
        running_file, queued_file = upload(api, "a.wav"), upload(api, "queued-at-close.wav")

        with api.websocket_connect("/api/v1/ws/uid-open") as running, \
                api.websocket_connect("/api/v1/ws/uid-waiting") as queued:
            submit(running, running_file)
            assert fake.started.wait(TIMEOUT)
            submit(queued, queued_file)
            dispatched(queued)  # 派送好了才關：還在排隊
            # 應用程式關閉（lifespan 關掉執行模式）：還在排隊的任務不會再執行
            in_process_run_mode.close()
            fake.hold.set()
            receive_until_terminal(running)

        # 和開始前就被取消的任務一樣有紀錄、上傳檔照保留設定處理，只是記成失敗並寫明原因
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
            fake.hold.set()  # 供應商不理會取消，照樣轉完
            task_end = receive_until_terminal(ws)[-1]

        # 使用者已經取消：任務維持已取消，畫面不會從已取消跳回完成，也不存片段
        assert codes([endpoint_end, task_end]) == [TaskStatus.CANCELLED] * 2
        record = api.get(f"/api/v1/history/{task_end['task_uuid']}").json()
        assert record["status"] == TaskStatus.CANCELLED
        assert stored_segments(api, task_end["task_uuid"]) == []

    def test_a_record_deleted_right_after_the_cancel_leaves_no_audio_behind(self, api, fake, data_dir):
        # 取消之後馬上在歷史紀錄刪掉它，供應商手上的這一段還沒轉完：任務停下時，不留著刪掉的任務的音檔
        fake.ignores_cancel = True
        fake.hold = threading.Event()
        fake.script = list(SCRIPT) * 2
        with api.websocket_connect("/api/v1/ws/uid-deleted-running") as ws:
            submit(ws, upload(api))
            assert fake.started.wait(TIMEOUT)
            cancel_when_dispatched(api, "uid-deleted-running")
            task_uuid = receive_until_terminal(ws)[-1]["task_uuid"]  # 取消端點的廣播
            assert api.delete(f"/api/v1/history/{task_uuid}").status_code == 200
            fake.hold.set()
        transcribe(api, "uid-after-deleted-running")  # 一次只轉一個：後面的轉完了，它就停下了

        assert leftovers(data_dir) == []
        assert not [name for name in retained_files(data_dir) if name.startswith(task_uuid)]

    @pytest.mark.parametrize("deleted_first", [True, False], ids=["deleted-then-resent", "resent-then-deleted"])
    @pytest.mark.parametrize("old_end", [SCRIPT[0], Fail("模型壞掉了")], ids=["old-completes", "old-fails"])
    def test_a_deleted_task_leaves_nothing_behind_when_its_file_is_transcribed_again(
            self, api, fake, data_dir, old_end, deleted_first):
        # 舊任務查不到取消旗標（Docker 模式的 Redis 斷線）：供應商手上的那一段轉完（或失敗）時，它不知道自己被取消過。它的
        # 紀錄已經刪掉了，所以不留它的音檔，它的結果也不能送到新的檔案卡上
        fake.ignores_cancel = True
        fake.hold = threading.Event()
        fake.script = [old_end, SCRIPT[0]]
        path = "/api/v1/ws/uid-deleted-again"
        with run_mode_with(is_cancel_requested=lambda task_id: False):
            with api.websocket_connect(path) as ws:
                submit(ws, upload(api))
                assert fake.started.wait(TIMEOUT)
                cancel_when_dispatched(api, "uid-deleted-again")
                old = receive_until_terminal(ws)[-1]["task_uuid"]  # 取消端點的廣播
            if deleted_first:
                assert api.delete(f"/api/v1/history/{old}").status_code == 200
            with api.websocket_connect(path) as ws:
                submit(ws, upload(api))
                new = receive(ws)["task_uuid"]  # 排隊中
                if not deleted_first:
                    assert api.delete(f"/api/v1/history/{old}").status_code == 200
                fake.hold.set()
                end = receive_until_terminal(ws)[-1]

        assert (end["task_uuid"], end["status_code"]) == (new, TaskStatus.COMPLETED)
        assert retained_files(data_dir) == [f"{new}.wav"]
        assert leftovers(data_dir) == []

    def test_cancel_during_a_chunk_stops_before_the_next_chunk(self, api, fake, data_dir):
        # 語音視圖約 7 秒、單次只能處理 5 秒：切成兩段。供應商不理會取消，照樣轉完手上這一段
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.ignores_cancel = True
        fake.hold = threading.Event()
        fake.script = [[(0.2, 1.5, 0, "一つ目。")], [(0.2, 0.9, 1, "二つ目。")]]
        filename = upload(api)
        with api.websocket_connect("/api/v1/ws/uid-between-chunks") as ws:
            submit(ws, filename)
            assert fake.started.wait(TIMEOUT)
            cancel_when_dispatched(api, "uid-between-chunks")
            receive_until_terminal(ws)  # 取消端點的廣播
            fake.hold.set()
            task_end = receive_until_terminal(ws)[-1]

        # 下一段不再送進供應商；切出的段照樣清掉
        assert task_end["status_code"] == TaskStatus.CANCELLED
        assert len(fake.calls) == 1
        assert leftovers(data_dir) == []

    @pytest.mark.parametrize("single_pass_seconds", [600.0, 5.0],
                             ids=["whole-audio", "first-of-two-chunks"])
    def test_what_the_provider_finished_after_the_cancel_is_still_billed(
            self, api, fake, single_pass_seconds):
        # 供應商不理會取消、照樣轉完手上這一段，也就照樣收費（例如 Gemini 已經送出的生成）；
        # 分段轉錄時，下一段不再送出
        fake.model_capabilities = replace(
            fake.model_capabilities, pricing="per_token", single_pass_seconds=single_pass_seconds)
        fake.usage = (200_000, 40_000)
        fake.script = [[(0.2, 1.5, 0, "一つ目。")], [(0.2, 0.9, 1, "二つ目。")]]
        task_end = cancel_after_the_provider_finished(api, fake, "uid-billed-after-cancel")

        # 任務維持已取消，轉完的那一段的用量與費用照樣記在紀錄上，計費頁才不會少算
        # （價目見上面的計價測試）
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

        # 使用者取消之後才冒出的錯誤（例如 503 剛好回來）：不重試，也不算失敗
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
                # 任務正在交給執行模式時按下取消：紀錄已經寫下，取消得了，交出去之後也不開始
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
        # 語音視圖切成兩段。供應商手上的第一段還沒轉完，使用者就取消，馬上重新轉錄同一個檔案：舊任務照樣停下，第二段
        # 不再送出；它遲到的進度與已取消也不會送到新的檔案卡
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.ignores_cancel = True
        fake.holds = [threading.Event()]
        fake.script = [[(0.2, 1.5, 0, text)] for text in ("舊的第一段。", "第一段。", "第二段。")]
        path = "/api/v1/ws/uid-again-at-once"
        with api.websocket_connect(path) as ws:
            submit(ws, upload(api))
            assert fake.started.wait(TIMEOUT)
            cancel_when_dispatched(api, "uid-again-at-once")
            old = receive_until_terminal(ws)[-1]["task_uuid"]  # 取消端點的廣播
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

        # 回報任務已經結束、不廣播已取消：畫面不會先跳已取消再翻成完成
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

        # 重新轉錄：新的音檔還在上傳、還沒送出任務時，使用者就按下取消
        response = api.post("/api/v1/transcription/uid-again/cancel").json()

        # 沒有任務可以取消，請前端稍後再試；早就結束的上一個任務不撤銷，紀錄照舊
        assert response == {"file_uid": "uid-again", "cancelled": False, "reason": "not-started"}
        assert run_mode_spy.revoked == []
        assert api.get(f"/api/v1/history/{earlier['task_uuid']}").json()["status"] == earlier["status_code"]
        # 新任務照常跑完
        assert transcribe(api, "uid-again")[-1]["status_code"] == TaskStatus.COMPLETED

    def test_cancelling_a_file_whose_task_was_already_cancelled_does_nothing(
            self, api, fake, run_mode_spy):
        # 取消鍵按了兩下，或取消之後重新轉錄、新的音檔還在上傳：最近的任務已經取消了，還在停下的途中也一樣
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
        assert codes(messages).count(TaskStatus.CANCELLED) == 2  # 取消端點的，與任務停下之後自己的

    def test_frontend_recognises_every_reason_the_endpoint_returns(self, api, fake):
        # 沒有取消時，前端照原因說明（#161）：端點回的每一種原因前端都要認得。認不得的只會
        # 說「任務沒有取消」，使用者分不出要不要再按一次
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
            # worker 離線、收不到撤銷：佇列中的任務照樣會開始，開始時才從取消旗標得知已取消
            reachable = run_mode.use(RevokesLost(run_mode.get()))
            try:
                cancel_when_dispatched(api, "uid-second")
            finally:
                run_mode.use(reachable)
            receive_until_terminal(second)  # 取消端點的廣播
            fake.hold.set()
            assert receive_until_terminal(first)[-1]["status_code"] == TaskStatus.COMPLETED
            second_end = receive_until_terminal(second)[-1]

        # 任務紀錄是已取消、不是失敗；供應商只轉錄了第一個任務；上傳的音檔照樣保留
        assert second_end["status_code"] == TaskStatus.CANCELLED
        record = api.get(f"/api/v1/history/{second_end['task_uuid']}").json()
        assert record["status"] == TaskStatus.CANCELLED
        assert len(fake.calls) == 1
        audio = api.get(f"/api/v1/transcripts/{second_end['task_uuid']}/audio")
        assert audio.content == synthetic_audio()
        assert leftovers(data_dir) == []


# ─── 收尾 ────────────────────────────────────────────────────────────────────

def cancel_while_transcribing(api, fake, file_uid: str) -> dict:
    """上傳、送出，在供應商轉錄途中取消；回傳任務自己宣告的結果。"""
    fake.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        cancel_when_dispatched(api, file_uid)
        receive_until_terminal(ws)  # 取消端點的廣播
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
    """在轉錄途中取消，執行模式強制終止任務；等任務整個結束，回傳取消端點的廣播。

    Docker 模式的 gevent worker 強制終止時在任務裡丟 GreenletExit（BaseException，不是
    Exception），被終止的任務自己不會再宣告結果。行程內執行模式不能強制終止，由假供應商
    在看到取消時代為丟出。
    """
    fake.raises_when_cancelled = GreenletExit()
    fake.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-finish") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        cancel_when_dispatched(api, "uid-finish")
        end = receive_until_terminal(ws)[-1]
    # 沒有結果可等：關閉執行模式，等裡面的任務整個跑完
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

        # 宣告結果時收尾已經做完：上傳的音檔原封不動搬進保留區、可以重播，暫存檔都清掉了
        audio = api.get(f"/api/v1/transcripts/{end['task_uuid']}/audio")
        assert audio.status_code == 200
        assert audio.content == synthetic_audio()
        assert leftovers(data_dir) == []

    @FINISHED_RUNS
    def test_without_retention_no_copy_of_the_audio_is_left(
            self, api, fake, settings, monkeypatch, data_dir, run_task):
        monkeypatch.setattr(settings, "retain_audio", False)
        end = run_task(api, fake)

        # 使用者關掉保留音檔時，任務一結束，上傳的音檔與暫存檔都不留在電腦上
        assert api.get(f"/api/v1/transcripts/{end['task_uuid']}/audio").status_code == 404
        assert retained_files(data_dir) == []
        assert leftovers(data_dir) == []

    @FINISHED_RUNS
    def test_upload_is_kept_when_the_audio_store_cannot_be_written(
            self, api, fake, data_dir, run_task):
        block_audio_store(data_dir)
        end = run_task(api, fake)

        # 保留音檔開著卻保留不成：上傳檔是唯一的一份，不刪，留在暫存區；暫存檔照樣清掉
        assert api.get(f"/api/v1/transcripts/{end['task_uuid']}/audio").status_code == 404
        assert kept_uploads(data_dir) == [synthetic_audio()]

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

        # 清不掉取消旗標，任務照樣完成；音檔照樣保留，暫存檔與供應商資源照樣清掉
        assert end["status_code"] == TaskStatus.COMPLETED
        assert api.get(f"/api/v1/transcripts/{end['task_uuid']}/audio").content == synthetic_audio()
        assert leftovers(data_dir) == []
        assert fake.released == 1


# ─── 暫時錯誤 ────────────────────────────────────────────────────────────────

class TestTransientError:
    """暫時錯誤（429、503 之類）只重試那一段（#112）：等一段時間再轉那一段，已完成的段不重送。

    單次只能處理 5 秒：7.2 秒的語音視圖在 4.9 秒切成兩段（見 TestSplitRetryAfterFailure）。第一次
    等待調成 0.01 秒，測試不必真的等。
    """

    @pytest.fixture(autouse=True)
    def _two_chunks(self, fake, quick_transient_retries):
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)

    def test_only_the_chunk_that_hit_it_is_retried(self, api, fake):
        fake.script = [[(0.2, 0.8, 0, "一つ目。")], TransientError("503 服務暫時無法使用"),
                       [(0.2, 0.8, 1, "二つ目。")]]
        messages = transcribe(api, "uid-transient")

        assert TaskStatus.FAILED not in codes(messages)
        assert codes(messages)[-1] == TaskStatus.COMPLETED
        # 第一段沒有重送
        assert fake.durations == pytest.approx([4.9, 2.3, 2.3], abs=0.01)
        segments = stored_segments(api, messages[-1]["task_uuid"])
        assert [s["seg_key"] for s in segments] == ["a.0000", "b.0000"]

    def test_each_wait_is_announced_before_it_starts(self, api, fake, app_log):
        # 畫面看得出任務沒有卡住：等幾秒、第幾次重試；第幾段、為什麼只寫進日誌（#420）。回應沒有建議等待秒數，
        # 從 0.01 秒開始每次加倍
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
        # 回應建議了等待秒數（例如 429 的 RetryInfo）時照它，但不超過上限
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=600.0)
        monkeypatch.setattr(settings, "transient_error_max_wait_seconds", cap)
        fake.script = [TransientError("429 配額用完", retry_after=suggested), list(SCRIPT[0])]
        messages = transcribe(api, "uid-suggested-wait")

        assert codes(messages)[-1] == TaskStatus.COMPLETED
        assert [m["status_text"] for m in messages if "暫時錯誤" in m["status_text"]] == [notice]

    def test_task_fails_when_the_retries_run_out(self, api, fake):
        # 第二段每次都遇到暫時錯誤：重試 3 次之後任務失敗，寫明哪一段、重試了幾次與最後的錯誤。
        # 執行模式不再重試整個任務：第一段只送一次，任務不會停在處理中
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
        # 轉接器給了簡短的原因（Gemini 給狀態碼與狀態）：失敗原因寫它，不寫附著整份錯誤內容的例外訊息，
        # 畫面放得下
        error = TransientError(
            "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'details': ['QuotaFailure', 'RetryInfo']}}",
            reason="429 RESOURCE_EXHAUSTED")
        fake.script = [[(0.2, 0.8, 0, "一つ目。")]] + [error] * 4
        messages = transcribe(api, "uid-transient-reason")

        assert codes(messages)[-1] == TaskStatus.FAILED
        assert messages[-1]["status_text"].endswith(
            "分段轉錄的第 2 段（00:09–00:12）：暫時錯誤重試 3 次仍失敗（429 RESOURCE_EXHAUSTED）")

    def test_cancel_while_waiting_stops_at_once(self, api, fake, settings, monkeypatch):
        # 等待重試的期間按下取消：不必等退避結束就停下，任務記成已取消，不再送出。等待調得比
        # 測試的逾時還長，不停下的話這裡會逾時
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
        # 萬一有暫時錯誤沒經過分段轉錄就漏到任務（這裡是建立轉接器時）：照失敗處理，執行模式不再
        # 重試整個任務，任務也不會停在處理中
        fake.open_error = TransientError("503 服務暫時無法使用")
        messages = transcribe(api, "uid-transient-escaped")

        assert codes(messages)[-1] == TaskStatus.FAILED
        assert "503 服務暫時無法使用" in messages[-1]["status_text"]
        assert fake.opened == 1
        record = api.get(f"/api/v1/history/{messages[-1]['task_uuid']}").json()
        assert record["status"] == TaskStatus.FAILED


# ─── 非 ASCII 檔名 ───────────────────────────────────────────────────────────

def download_filename(response) -> str:
    """Content-Disposition 標頭給的檔名；非 ASCII 的檔名照 RFC 5987 寫成 filename*=utf-8''…。"""
    header = response.headers["content-disposition"]
    match = re.search(r"filename\*=utf-8''([^;]+)", header, re.IGNORECASE)
    assert match, header
    return unquote(match.group(1))


class TestNonAsciiFilename:
    """日文、中文檔名的音檔，放在中文的資料夾裡，走完上傳 → ffmpeg → 下載。

    磁碟上的暫存檔是隨機名稱（#231 Q5），原檔名經過請求、任務紀錄與下載；資料夾的路徑本身也可能有
    中文（例如 Windows 帳號是中文名，解壓在桌面），暫存路徑、ffmpeg 的參數與輸出都帶著它。
    CI 的 Windows job 刻意不開 UTF-8 模式（PYTHONUTF8），和使用者的電腦一樣用系統碼頁：
    哪一處用了系統碼頁就會在那裡出錯。
    """

    @pytest.fixture
    def data_dir(self, data_dir, monkeypatch):
        """上傳檔、保留音檔與去靜音產物改放在中文名稱的資料夾裡；回傳那個資料夾。"""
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
        # FLAC 先經 ffmpeg 轉成 wav 再去靜音；單次只能處理 5 秒，再由 ffmpeg 在靜音處切成兩段
        fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
        fake.script = [
            [(0.2, 1.5, 0, "一つ目。")],
            [(0.2, 0.9, 1, "二つ目。"), (1.2, 2.0, 0, "三つ目。")],
        ]
        done = transcribe(api, "uid-non-ascii", name)[-1]

        assert done["status_code"] == TaskStatus.COMPLETED
        assert len(fake.calls) == 2
        assert done["result"]["audio_duration_seconds"] == pytest.approx(12.0, abs=0.1)
        # 歷史紀錄列出原本的檔名，輸出格式照它命名下載
        task_uuid = done["task_uuid"]
        assert api.get(f"/api/v1/history/{task_uuid}").json()["original_filename"] == name
        srt = api.get(f"/api/v1/history/{task_uuid}/download/srt")
        assert srt.status_code == 200
        assert all(text in srt.text for text in ["一つ目。", "二つ目。", "三つ目。"])
        assert download_filename(srt) == srt_name
        # 上傳的音檔原封不動保留下來、可以重播，轉檔與切段的暫存檔都清掉了
        audio = api.get(f"/api/v1/transcripts/{task_uuid}/audio")
        assert audio.content == synthetic_audio("FLAC")
        assert download_filename(audio) == name
        assert leftovers(data_dir) == []


# ─── 存片段：和完成一起寫；同一個任務再完成一次時，使用者動過就保留原本的結果（#114、#342） ───

class Redelivers:
    """Docker 模式的 Celery 重派：同一個任務（同一個 task id、同一份參數）再執行一次，
    其餘照轉；用 ``run_mode.use`` 換上。行程內執行模式不會重派任務。

    另外記下每一則狀態廣播（``published``）：重派時沒有畫面在聽，要從這裡看任務宣告了什麼。
    """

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
        """同一個任務再執行一次，跑完才回來；回傳它結束時宣告的內容（最後一則狀態廣播）。"""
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
    """使用者在一個片段上標確認狀態：還沒有端點（#341），直接寫進片段。"""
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
    """使用者校正一個片段的文字：還沒有端點（#341），直接記一筆校正紀錄。"""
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
    """一個任務的校正後版本（每個片段帶著原始轉錄），以及每一筆校正紀錄（編號、對象、改了什麼、改前、
    改後、操作編號）。"""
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
    """這段期間資料庫寫不進片段（例如磁碟剛好滿了），任務紀錄照樣寫得進去。"""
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


# 第一次完成時切成四段，只轉到原音檔的 6 秒就停了（可能掉尾）；再完成一次時轉到了結尾，模型聽成不一樣
# 的文字，切法也不同，只有三段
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

        # 片段和「完成」一起寫進去：片段寫不進去，任務就沒有完成，不會只記警告就宣告完成
        assert codes(messages)[-1] == TaskStatus.FAILED
        task_uuid = messages[-1]["task_uuid"]
        assert api.get(f"/api/v1/history/{task_uuid}").json()["status"] == TaskStatus.FAILED
        assert stored_segments(api, task_uuid) == []


def completion_record(api, task_uuid: str) -> dict:
    """任務紀錄（History）裡這一次執行的欄位，以及描述轉錄結果的掉尾起點。"""
    record = api.get(f"/api/v1/history/{task_uuid}").json()
    return {"status": record["status"], "total_tokens": record["total_tokens"],
            "cost": record["cost"], "service_tier_used": record["service_tier_used"],
            "completed_at": datetime.fromisoformat(record["completed_at"]),
            "tail_loss_from_seconds": record["tail_loss_from_seconds"]}


def assert_broadcast_is_the_download(api, done: dict) -> None:
    """完成時送給畫面的四種輸出格式，和之後下載的逐字相同。"""
    for fmt in ("lrc", "srt", "vtt", "txt"):
        assert done["result"]["transcripts"][fmt] == download(api, done["task_uuid"], fmt), fmt


class TestCompletingTheSameTaskAgain:
    """同一個任務再完成一次（Docker 模式的重派；批次從復原入口再結束一次也走同一個完成）。

    任務已經有校正紀錄或確認狀態時，這次的結果不寫進片段，原本的轉錄結果都留著：校正紀錄對照的
    原始轉錄不能在使用者背後換掉（ADR 0011）。這一次執行的紀錄照常更新。

    第一次以 Flex 完成，用 240,000 個 token（打五折，0.15 美元）；第二次以標準完成，用 480,000 個
    （0.60 美元）。價目見 TestSingleFileTask 的計價測試。掉尾的門檻改成 2 秒，見 TestTailLoss。
    """

    @pytest.fixture(autouse=True)
    def _priced_and_tail_loss(self, fake, settings, monkeypatch):
        fake.model_capabilities = replace(fake.model_capabilities, pricing="per_token")
        monkeypatch.setattr(settings, "flex_cost_discount", 0.5)
        monkeypatch.setattr(settings, "tail_loss_min_seconds", 2.0)

    @pytest.fixture
    def task_uuid(self, api, fake, redelivery):
        """完成過一次（FIRST_RUN）的任務；再完成一次時，假供應商回 SECOND_RUN，處理模式與用量都不同。"""
        fake.script = [list(FIRST_RUN), list(SECOND_RUN)]
        fake.usage = (200_000, 40_000)
        fake.service_tier = "flex"
        fake.model_version = "fake-model-001"  # 轉錄環境補記的模型版本：兩次不同，分得出記的是哪一次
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

        # 整批換成這次的結果：片段（這次沒有的第四段也拿掉）、凍結的原始轉錄副本、掉尾的起點
        assert done["status_code"] == TaskStatus.COMPLETED
        assert [s["text"] for s in stored_segments(api, task_uuid)] == SECOND_TEXTS
        frozen = frozen_original(test_engine, task_uuid)
        assert [line.split("] ")[-1] for line in frozen.splitlines()] == SECOND_TEXTS
        second = completion_record(api, task_uuid)
        assert second["tail_loss_from_seconds"] is None
        # 說明原始轉錄的轉錄環境與提示詞也換成這一次的（#343）
        assert started_fields(db_session, task_uuid) == (
            {**first_environment, "model_versions": ["fake-model-002"]}, prompt, False)
        assert (second["total_tokens"], second["cost"]) == (480_000, pytest.approx(0.60))
        assert second["service_tier_used"] == "standard"
        assert second["completed_at"] > first["completed_at"]
        assert_broadcast_is_the_download(api, done)
        assert done["result"]["tail_loss_from_seconds"] is None

    @pytest.mark.parametrize("touch", [
        # 使用者校正了第一段的文字
        lambda engine, task_uuid, keys: correct_text(engine, task_uuid, keys[0], "おはようございます。"),
        # 只把第三段標成已確認，沒有校正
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

        # 轉錄結果一個都不換：片段、校正紀錄與校正後版本、凍結的原始轉錄副本、掉尾的起點
        assert done["status_code"] == TaskStatus.COMPLETED
        assert stored_segments(api, task_uuid) == segments
        assert corrected_version_and_records(test_engine, task_uuid) == version_and_records
        assert frozen_original(test_engine, task_uuid) == frozen
        second = completion_record(api, task_uuid)
        assert second["tail_loss_from_seconds"] == first["tail_loss_from_seconds"]
        # 轉錄環境與提示詞說明的是留下來的那份原始轉錄：開始時與完成時都不換成這一次的（#343）
        assert started_fields(db_session, task_uuid) == sources
        # 這一次執行的紀錄照常更新：狀態、完成時間、用量與費用、處理模式
        assert second["status"] == TaskStatus.COMPLETED
        assert (second["total_tokens"], second["cost"]) == (480_000, pytest.approx(0.60))
        assert second["service_tier_used"] == "standard"
        assert second["completed_at"] > first["completed_at"]
        # 送給畫面的是留下來的結果，不是這次沒有存下來的；和下載一樣是校正後版本（#346）
        assert_broadcast_is_the_download(api, done)
        lrc = done["result"]["transcripts"]["lrc"]
        assert all(segment["text"] in lrc for segment in version_and_records[0])
        assert not any(text in lrc for text in SECOND_TEXTS)
        assert done["result"]["tail_loss_from_seconds"] == pytest.approx(6.0)
        assert (done["result"]["tokens_used"], done["result"]["cost"]) == (480_000, pytest.approx(0.60))
        # 日誌只寫任務 id，不寫內容
        assert [entry for entry in app_log if "保留原本的轉錄結果" in entry] == [
            f"任務已有校正紀錄或確認狀態，保留原本的轉錄結果 (task={task_uuid})"]

    def test_its_usage_stays_on_the_day_it_first_started(self, api, fake, redelivery, monkeypatch):
        # 隔天才重派：用量照舊算在第一次開始轉錄的那一天。那兩天沒有別的測試的任務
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

        # 這次的片段寫不進去：任務記成失敗，上一次的結果原封不動
        assert api.get(f"/api/v1/history/{task_uuid}").json()["status"] == TaskStatus.FAILED
        assert stored_segments(api, task_uuid) == before
        assert frozen_original(test_engine, task_uuid) == frozen


# ─── 失敗的任務照樣記用量 ───────────────────────────────────────────────────

def usage_totals(api) -> dict:
    """儀表板與計費頁的用量（GET /history/usage）：每日用量加起來的總數，以及假模型那一列。

    測試資料庫裡還有其他測試的任務，要比較的是前後的差。
    """
    usage = api.get("/api/v1/history/usage").json()
    model = next((row for row in usage["by_model"] if row["model"] == FAKE_MODEL),
                 {"tokens": 0, "cost": 0.0, "files": 0})
    fields = ("tokens", "cost", "files")
    return {"daily": {key: sum(day[key] for day in usage["daily"]) for key in fields},
            "by_model": {key: model[key] for key in fields}}


class CancelFlagUnreadable:
    """任務查不到取消旗標（Docker 模式的 Redis 斷線時，寧可讓任務繼續），其餘照轉：取消端點照樣把
    紀錄記成已取消。用 ``run_mode.use`` 換上。"""

    def __init__(self, inner):
        self._inner = inner

    def is_cancel_requested(self, task_id):
        return False

    def __getattr__(self, name):
        return getattr(self._inner, name)


class CancelWhilePricing:
    """任務記下完成之前、正在計價時，使用者剛好按下取消：任務看得到取消旗標了，紀錄還沒記成已取消（這裡只立旗標）。
    其餘照轉；用 ``run_mode.use`` 換上。"""

    def __init__(self, inner):
        self._inner = inner

    def publish(self, message):
        if message.get("status_text") == "計算費用中":
            self._inner.request_cancel(message["task_uuid"])
        self._inner.publish(message)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class TestUsageOfTasksThatDidNotComplete:
    """供應商已經回應、任務才失敗（或失敗時剛好被取消）時，供應商照樣收費（例如 Gemini 的回應被阻擋）：
    用量與費用照樣記在任務紀錄上，儀表板與計費頁才不會少算；沒有用量時留空（#155）。價目見
    TestSingleFileTask 的計價測試：一次呼叫 240,000 個 token、0.30 美元。"""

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
        # 供應商沒有回報用量（例如本機的模型不回報 token）：不記用量，歷史紀錄的 token 與費用留空，
        # 不會變成 0 元
        fake.usage = (0, 0)
        fake.script = [Fail("模型壞掉了")]
        end = transcribe(api, "uid-failed-unbilled")[-1]

        assert end["status_code"] == TaskStatus.FAILED
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert (record["total_tokens"], record["cost"]) == (None, None)

    def test_cancel_without_any_usage_leaves_it_empty(self, api, fake):
        # 取消也一樣：供應商照樣轉完、卻沒有回報用量時，不記成 0 個 token、0 元
        fake.usage = (0, 0)
        fake.script = list(SCRIPT)
        end = cancel_after_the_provider_finished(api, fake, "uid-cancelled-unbilled")

        assert end["status_code"] == TaskStatus.CANCELLED
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert (record["total_tokens"], record["cost"]) == (None, None)

    def test_failure_after_the_cancel_was_recorded_is_billed_as_a_cancel(self, api, fake):
        # 任務查不到取消旗標，取消端點已經把紀錄記成已取消；供應商之後才回報失敗：失敗不蓋掉取消，
        # 這次呼叫的用量照樣記在已取消的紀錄上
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
        # 正在記下完成時使用者剛好按下取消，片段又寫不進去：記成已取消，供應商已經轉完的這次呼叫照樣
        # 記下用量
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
        # 切成 4.9 秒與 2.3 秒兩段（見 TestSplitRetryAfterFailure）：第一段轉完，第二段失敗。切段重試
        # 時第二段再切成兩個 1.15 秒，前一個又失敗、短於下限 2 秒，任務失敗。轉完的段與失敗的每一次
        # 呼叫都照樣收費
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
        # 分段轉錄裡冒出非預期的例外（程式錯誤）時也一樣（#198）：切成 4.9 秒與 2.3 秒兩段，兩段都
        # 轉完，第二段的轉接器卻回傳不是數字的開始時間，合併時出錯。兩次呼叫照樣收費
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
        # 供應商轉完了，片段卻寫不進資料庫（例如磁碟剛好滿了）：任務照失敗處理，這次呼叫照樣收費
        fake.script = list(SCRIPT)
        with writes_fail(test_engine, "transcript_segments", "INSERT"):
            end = transcribe(api, "uid-unwritable-billed")[-1]

        assert end["status_code"] == TaskStatus.FAILED
        record = api.get(f"/api/v1/history/{end['task_uuid']}").json()
        assert record["status"] == TaskStatus.FAILED
        assert record["total_tokens"] == 240_000
        assert record["cost"] == pytest.approx(0.30)

    def test_usage_counts_failed_and_cancelled_tasks_but_only_completed_files(self, api, fake):
        # 取消、失敗、完成的任務各一個，各呼叫供應商一次：三次的 token 與費用都算進每日與各模型的
        # 用量，檔案數只算完成的那一個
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
