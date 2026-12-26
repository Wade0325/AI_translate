"""Gemini 的單檔任務透過 API 跑完：Gemini 轉接器接上假的 google-genai 用戶端（#107、#110）。

這裡不換供應商，只換掉 google-genai 用戶端：遠端檔只有 Gemini 會留下。其他都走真的：TestClient、
sqlite、行程內執行模式、WebSocket 狀態廣播、ffmpeg 與去靜音。測試只從外部觀察：狀態廣播、API 回應、
送給 Gemini 的提示詞，以及遠端還留著哪些檔案。

批次透過 API 跑完的測試在 test_batch.py（假供應商，#115）；Gemini 轉接器的批次在
tests/unit/test_gemini_adapter.py。
"""
import json
import sys
import threading
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.default_prompt import USER_TEXT_OMITTED, build_user_text_prompt, speaker_instruction
from app.core.error_codes import ErrorCode
from app.core.task_status import TaskStatus
from app.core.version import APP_VERSION
from app.provider import registry
from app.provider.google.provider import GeminiProvider
from tests.support.fake_genai import FakeGenaiClient, Reply, invalid_argument, unavailable
from tests.support.synthetic_audio import VOICED
from tests.support.task_api import receive_until, stored_segments, task_record, upload
from tests.support.waiting import TIMEOUT, wait_until

MODEL = "gemini-4-hydrogen"

# 設定頁存的提示詞範本照樣代入變數，裡面的 JSON 之類的大括號原樣送給 Gemini（#143）
JSON_TEMPLATE = '請轉錄{source_lang}音檔，每一行寫成 {"speaker": "S0", "text": "…"}'
JSON_TEMPLATE_SENT = '請轉錄日文音檔，每一行寫成 {"speaker": "S0", "text": "…"}'


# ─── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def genai():
    return FakeGenaiClient()


class _GeminiWithFakeClient:
    """供應商「google」：建立的 Gemini 轉接器都接上同一個假用戶端，也不真的等。"""

    info = GeminiProvider.info

    def __init__(self, genai: FakeGenaiClient):
        self._genai = genai
        self.sleep = lambda seconds: None
        """轉接器等待（輪詢上傳檔、Flex 退避）時呼叫；預設不等。"""

    def capabilities(self):
        return GeminiProvider.capabilities()

    def __call__(self, model: str, api_key: str, *, device: str | None = None) -> GeminiProvider:
        return GeminiProvider(model, api_key, client=self._genai, sleep=lambda s: self.sleep(s), device=device)


@pytest.fixture
def gemini(genai):
    provider = _GeminiWithFakeClient(genai)
    previous = registry.register("google", provider)
    yield provider
    registry.register("google", previous)


@pytest.fixture
def api(gemini, embedder, api):
    """供應商「google」換成接上假用戶端的 Gemini 轉接器；換回之前先等任務跑完。

    說話者嵌入也換成假的（tests/support/fake_embedder.py）：分段轉錄的說話者對齊（#335）不載入、也不下載
    CAM++。"""
    return api


# ─── helpers ─────────────────────────────────────────────────────────────────

def transcribe(api: TestClient, run_mode, name: str, voiced=VOICED, **fields) -> list[dict]:
    """上傳、送出單檔任務，收下所有廣播直到任務結束。file_uid 就是檔名。

    ``voiced`` 是合成音檔的有聲段（見 tests/support/synthetic_audio.py）；fields 是請求的其他欄位，例如
    提示詞。
    """
    filename = upload(api, name, voiced)
    with api.websocket_connect(f"/api/v1/ws/{name}") as ws:
        ws.send_json({"filename": filename, "original_filename": name,
                      "provider": "Google", "model": MODEL, "source_lang": "ja", **fields})
        messages = receive_until(ws, TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)
    # 結束的廣播之後任務還在收尾（刪遠端檔就在這裡），等它整個跑完
    wait_until(lambda: not run_mode.is_alive(messages[-1]["task_uuid"]))
    return messages


def history(api: TestClient, original_filename: str) -> dict:
    items = api.get("/api/v1/history", params={"keyword": original_filename}).json()["items"]
    assert len(items) == 1, items
    return items[0]


def listed_gemini_models(api: TestClient) -> list[str]:
    """畫面上 Gemini 的模型選單（``GET /api/v1/providers``），照畫面的順序。"""
    providers = api.get("/api/v1/providers").json()
    return [m["model"] for p in providers if p["provider"] == "google" for m in p["models"]]


# ─── 模型清單（#393） ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("service_tier", [None, "flex"])
def test_every_listed_model_transcribes_with_a_thinking_level_gemini_accepts(
        api, in_process_run_mode, genai, service_tier):
    # 每個模型的思考層級跟著模型宣告；假用戶端只接受官方文件列出的層級，送錯了 Gemini 回 400、任務
    # 失敗。費用照那個模型在計費表上的單價：假用戶端的回應是 1,000 個輸入 token、200 個輸出 token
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
    # 每個模型都明確送出思考層級，不靠 Gemini 的預設（Hydrogen 預設 high，思考 token 照算錢）
    assert [model for model, _ in genai.thinking] == models
    assert all(level for _, level in genai.thinking), genai.thinking


@pytest.mark.parametrize("model", ["gemini-3.5-flash", "gemini-2.5-flash", "gemini-2.5-pro"])
def test_a_model_taken_off_the_list_is_rejected_and_nothing_reaches_gemini(api, genai, model):
    # 上次選了舊模型、開著舊分頁就按 Start：任務不執行，音檔不送到 Google（#393）
    filename = upload(api, "gemini-retired.wav")
    with api.websocket_connect("/api/v1/ws/uid-gemini-retired") as ws:
        ws.send_json({"filename": filename, "original_filename": "gemini-retired.wav",
                      "provider": "Google", "model": model, "source_lang": "ja"})
        end = receive_until(ws, TaskStatus.FAILED)[-1]

    assert f"模型 {model} 不屬於供應商" in end["status_text"]
    assert genai.display_names == []
    assert genai.generated == []


# ─── 單檔 ────────────────────────────────────────────────────────────────────

def test_single_file_completes_and_its_remote_file_is_deleted(api, in_process_run_mode, genai):
    genai.replies = [Reply(text="[00:01.00]おはよう。")]

    end = transcribe(api, in_process_run_mode, "gemini-single-ok.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert "おはよう。" in end["result"]["transcripts"]["srt"]
    assert genai.stored == {}  # 任務結束時刪掉上傳到 Gemini 的檔案


def test_status_tells_uploading_from_waiting_for_gemini(api, in_process_run_mode, genai):
    # 使用者分得出音檔正在上傳，還是已經送到、正在等 Gemini（#420）
    genai.replies = [Reply(text="[00:01.00]おはよう。")]

    messages = transcribe(api, in_process_run_mode, "gemini-single-status.wav")

    assert messages[-1]["status_code"] == TaskStatus.COMPLETED
    texts = [m["status_text"] for m in messages]
    assert [text for text in texts if "Gemini" in text] == ["上傳到 Gemini 中", "Gemini 處理中"]


def test_gemini_gets_neither_the_original_filename_nor_does_the_log(
        api, in_process_run_mode, genai, log_file):
    # 原檔名只留在任務紀錄：上傳到 Gemini 的檔案名稱由磁碟上的隨機名稱衍生，日誌檔也不寫（#231 Q5）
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
    # Gemini 的 LRC 在轉接器裡解析一次就變成片段：任務存下片段，有兩位說話者時字幕的說話者標記和本機一樣
    genai.replies = [Reply(text="[00:00.50]Speaker 1: おはよう。\n[00:03.00]Speaker 2: こんにちは。")]

    end = transcribe(api, in_process_run_mode, "gemini-single-speakers.wav", speaker_count=2)[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    # 提示詞寫明整份音檔有幾位說話者（#352）
    assert genai.prompts[0].endswith(speaker_instruction(2).rstrip("\n"))
    assert "整份音檔共有 2 位說話者" in genai.prompts[0]
    assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (2, 2)
    segments = api.get(f"/api/v1/transcripts/{end['task_uuid']}").json()["segments"]
    assert [(s["speaker"], s["text"]) for s in segments] == [("S0", "おはよう。"), ("S1", "こんにちは。")]
    # 去靜音之後的時間還原回原音檔：第二句落在第二個有聲段（5–7 秒），不在被剪掉的靜音裡
    assert 4.5 <= segments[1]["start"] <= 7.5
    srt = api.get(f"/api/v1/history/{end['task_uuid']}/download/srt").text
    assert "[S0] おはよう。" in srt and "[S1] こんにちは。" in srt
    assert "Speaker" not in srt


def test_speaker_codes_gemini_writes_for_one_speaker_are_not_output(
        api, in_process_run_mode, genai):
    # 選 1 人（整份當成同一位說話者）：提示詞不提說話者，Gemini 自己寫了「Speaker 1:」也不輸出；片段照樣
    # 存說話者編號（#13 Q1、#351）。結果頁的人數是 1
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
    # 預設照模型判斷：提示詞請它有多位說話者才標。只有一個人說話、Gemini 照做沒寫代號時，輸出不帶
    # 說話者標記，結果頁的人數是 1
    genai.replies = [Reply(text="[00:00.50]おはよう。\n[00:03.00]こんにちは。")]

    end = transcribe(api, in_process_run_mode, "gemini-auto-one-speaker.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert genai.prompts[0].endswith(speaker_instruction("auto").rstrip("\n"))
    assert "只有一位說話者時不要加標籤" in genai.prompts[0]
    assert end["result"]["transcripts"]["txt"] == "おはよう。\nこんにちは。"
    assert (end["result"]["speaker_count"], end["result"]["selected_speaker_count"]) == (1, "auto")


def test_subtitles_end_where_gemini_wrote_it_and_otherwise_follow_the_old_rule(
        api, in_process_run_mode, genai):
    # 只有時間戳的行是 Gemini 寫明的結束時間，字幕照實際說話的時間顯示（ADR-0008）；沒寫結束時間
    # 的行照以前的規則，最後一行加 5 秒。兩行都在第一個有聲段，去靜音不改它們的時間
    genai.replies = [Reply(text="[00:00.50]おはよう。\n[00:01.50]\n[00:01.75]はい。")]

    end = transcribe(api, in_process_run_mode, "gemini-single-end-times.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert api.get(f"/api/v1/history/{end['task_uuid']}/download/srt").text == (
        "1\n00:00:00,500 --> 00:00:01,500\nおはよう。\n\n"
        "2\n00:00:01,750 --> 00:00:06,750\nはい。\n")


def test_single_file_failure_still_deletes_its_remote_file(api, in_process_run_mode, genai):
    # 假用戶端只在檔案已經上傳、處理完時才回這個錯：失敗之前遠端確實有檔案
    genai.replies = [invalid_argument("音檔無法解碼")]

    end = transcribe(api, in_process_run_mode, "gemini-single-fail.wav")[-1]

    assert end["status_code"] == TaskStatus.FAILED
    assert "音檔無法解碼" in end["status_text"]
    # 錯誤碼照 Gemini 回報的 HTTP 狀態碼歸類，細節是狀態碼、狀態與訊息，不是整份錯誤內容
    assert (end["error_code"], end["error_message"]) == (
        ErrorCode.GEMINI_REQUEST_FAILED, "400 INVALID_ARGUMENT: 音檔無法解碼")
    assert genai.stored == {}


def test_reply_without_any_line_fails_but_its_usage_is_recorded(api, in_process_run_mode, genai):
    # Gemini 回應了，只是沒有任何帶時間戳的行：沒有轉錄結果，任務失敗，這次生成照樣收費（#155）。
    # 假用戶端的回應是 1,000 個輸入 token、200 個輸出 token；gemini-4-hydrogen 的音訊輸入每百萬
    # token 1.50 美元、輸出 7.50 美元 → 0.0015 + 0.0015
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

    # 音檔上傳之後，Gemini 還要處理一下；使用者在等的期間按下取消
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

    # 沒有送出要收費的生成，已經上傳的遠端檔也刪掉了；任務紀錄是已取消，不會變回完成
    assert end["status_code"] == TaskStatus.CANCELLED
    assert genai.generated == []
    assert genai.stored == {}
    assert history(api, name)["status"] == TaskStatus.CANCELLED


def test_single_file_is_retried_after_a_transient_error(
        api, in_process_run_mode, genai, quick_transient_retries):
    # 503 是暫時錯誤：分段轉錄不把它當成這一段失敗，等一段時間（這裡調成 0.01 秒）再轉那一段
    genai.replies = [unavailable(), Reply(text="[00:01.00]おはよう。")]

    messages = transcribe(api, in_process_run_mode, "gemini-single-transient.wav")

    assert TaskStatus.FAILED not in [m["status_code"] for m in messages]
    assert messages[-1]["status_code"] == TaskStatus.COMPLETED
    assert "おはよう。" in messages[-1]["result"]["transcripts"]["srt"]
    assert history(api, "gemini-single-transient.wav")["status"] == TaskStatus.COMPLETED
    assert genai.stored == {}  # 兩次上傳的遠端檔都刪掉了


def test_single_file_prompt_with_braces_reaches_gemini_as_written(
        api, in_process_run_mode, genai, saved_prompt_template):
    # 轉錄頁填的提示詞是補充說明：照寫的送出（不代入變數），空一行接在範本後面（#144）
    saved_prompt_template("Google", JSON_TEMPLATE)
    genai.replies = [Reply(text="[00:01.00]おはよう。")]

    end = transcribe(api, in_process_run_mode, "gemini-single-braces.wav",
                     prompt="人名照寫：{佐藤}、{source_lang}", source_lang="ja-JP")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert genai.prompts == [JSON_TEMPLATE_SENT + "\n\n人名照寫：{佐藤}、{source_lang}"]


# ─── 轉錄環境與送出的提示詞（#343） ──────────────────────────────────────────

def test_the_task_records_its_environment_and_the_prompt_gemini_received(
        api, in_process_run_mode, genai, saved_prompt_template, db_session):
    # 記下的是真的送出去的那一份：範本代入之後，空一行接上補充說明。Gemini 沒有可以釘住的 revision，
    # 轉錄環境記模型名稱，回應寫明的模型版本在完成時補記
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
    # 免安裝模式裡 Gemini 的任務和 torch 在同一個行程：記轉錄環境不能因此初始化 CUDA、執行 nvidia-smi
    torch = MagicMock()
    monkeypatch.setitem(sys.modules, "torch", torch)

    end = transcribe(api, in_process_run_mode, "gemini-no-gpu-query.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert json.loads(task_record(db_session, end["task_uuid"]).transcription_environment)["gpu"] is None
    assert torch.cuda.mock_calls == []


def test_a_gemini_task_does_not_keep_the_computer_awake(api, in_process_run_mode, genai, system_power):
    # 只有本機的任務向系統要求不要自動睡眠（#411、#402 Q10）：Gemini 的批次模式可能要等一整天，不該讓電腦
    # 一直醒著；單檔也一樣不要求
    genai.replies = [Reply(text="[00:01.00]おはよう。")]

    end = transcribe(api, in_process_run_mode, "gemini-not-kept-awake.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert system_power.reasons == []


def test_the_log_file_still_has_no_prompt(api, in_process_run_mode, genai, log_file):
    # 日誌檔照舊不寫提示詞（#231 Q5），記進任務紀錄之後也一樣
    end = transcribe(api, in_process_run_mode, "gemini-prompt-not-logged.wav",
                     prompt="王小明的會議，人名照寫")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert "王小明的會議" in genai.prompts[0]
    assert "王小明的會議" not in log_file()


# ─── 使用者文稿（#66） ──────────────────────────────────────────────────────

USER_TEXT = "おはよう。\nこんにちは。"


def test_user_text_reaches_gemini_and_only_timestamps_are_asked_for(
        api, in_process_run_mode, genai, saved_prompt_template):
    # 附了使用者文稿：Gemini 收到只補時間戳的提示詞，帶著整份文稿；設定頁存的提示詞範本要求重新轉錄，不用。
    # 轉錄結果是 Gemini 照文稿寫出、補上時間戳的行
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
    # 文稿和音檔一起送到 Google，不存進資料庫（README）：記下的提示詞是送出的那一份把文稿換成一句說明，
    # 指示與補充說明照記；另外記下有附使用者文稿。日誌檔一樣沒有文稿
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
    # 單次只能處理 3 秒，去靜音之後還有約 7.2 秒：分段的話每一段都拿到整份文稿，所以音檔不上傳、也不送出
    # 要收費的請求，以失敗結束
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "long_audio_split_threshold_seconds", 3)

    end = transcribe(api, in_process_run_mode, "gemini-user-text-long.wav",
                     user_supplied_text=USER_TEXT)[-1]

    assert end["status_code"] == TaskStatus.FAILED
    assert end["error_code"] == ErrorCode.UNSUPPORTED_REQUEST
    assert genai.display_names == []
    assert genai.prompts == []


# ─── 分段轉錄 ────────────────────────────────────────────────────────────────

@pytest.fixture
def three_chunks(monkeypatch):
    """單次只能處理 3 秒：去靜音後約 7.2 秒的語音視圖在有聲段的交界切成三段，依序送進 Gemini，
    每一段是一個有聲段。"""
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "long_audio_split_threshold_seconds", 3)


def stored(api: TestClient, task_uuid: str) -> list[tuple]:
    """存下來的片段：（落在第幾個有聲段, 說話者編號, 文字）。"""
    segments = api.get(f"/api/v1/transcripts/{task_uuid}").json()["segments"]
    return [(next(i for i, (lo, hi) in enumerate(VOICED) if lo - 0.5 <= s["start"] <= hi + 0.5),
             s["speaker"], s["text"]) for s in segments]


def test_chunked_transcription_records_the_one_prompt_the_task_built(
        api, in_process_run_mode, genai, three_chunks, db_session):
    # 每一段送出的是任務這一層組出來的同一份提示詞：只記一次。各段回應寫明的模型版本不重複地記下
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
    # 一段沒有任何帶時間戳的行（例如那段沒人說話）：算成功、沒有片段，任務照樣完成。
    # 其他段的片段平移、還原回原音檔，落在各自的有聲段；Gemini 寫明的結束時間也一樣
    genai.replies = [Reply(text="[00:00.50]おはよう。"), Reply(text=""),
                     Reply(text="[00:01.00]またね。\n[00:01.80]")]

    end = transcribe(api, in_process_run_mode, "gemini-chunks-gap.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert stored(api, end["task_uuid"]) == [(0, None, "おはよう。"), (2, None, "またね。")]
    last = api.get(f"/api/v1/transcripts/{end['task_uuid']}").json()["segments"][-1]
    assert last["start"] + 0.7 < last["end"] < VOICED[2][1] + 0.5


TONE_A, TONE_B = 400, 700
TWO_SPEAKERS = [(0.0, 1.5, TONE_A), (1.5, 3.0, TONE_B), (7.0, 8.5, TONE_B), (8.5, 10.0, TONE_A)]
"""兩位說話者（正弦波的頻率）：A 先說、B 接著說，靜音 4 秒後換 B 先說、A 接著說。去靜音後 0–3.3、6.7–10 秒
接成 6.6 秒，單次 4 秒時在 3.3 秒切成兩段；後一段的音檔裡 0.3–1.8 秒是 B、1.8–3.3 秒是 A。"""


@pytest.fixture
def two_chunks(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "long_audio_split_threshold_seconds", 4)


def speakers(api: TestClient, task_uuid: str) -> list[tuple]:
    """存下來的片段：（說話者編號, 文字）。"""
    return [(s["speaker"], s["text"]) for s in stored_segments(api, task_uuid)]


def transcribe_two_speakers(api: TestClient, run_mode, genai: FakeGenaiClient, name: str) -> list[dict]:
    """轉錄 TWO_SPEAKERS（選 2 人）。每一段 Gemini 都把先聽到的人標成 Speaker 1：後一段的 Speaker 1
    是 B。只寫開始時間，各段最後一個片段後面寫了結束時間。"""
    genai.replies = [
        Reply(text="[00:00.00]Speaker 1: おはよう。\n[00:01.50]Speaker 2: こんにちは。\n[00:03.00]"),
        Reply(text="[00:00.30]Speaker 1: はい。\n[00:01.80]Speaker 2: またね。\n[00:03.30]"),
    ]
    return transcribe(api, run_mode, name, speaker_count=2, voiced=TWO_SPEAKERS)


def test_speaker_numbers_follow_the_voice_across_chunks(
        api, in_process_run_mode, genai, embedder, two_chunks):
    # 各段的 Speaker 1 互相獨立（每一段是另一次請求，Gemini 看不到前一段）：合併時用說話者嵌入把同一個人
    # 配成同一個說話者編號（#335）。後一段的 Speaker 1（B）配回前一段的 S1
    messages = transcribe_two_speakers(api, in_process_run_mode, genai, "gemini-chunks-speakers.wav")

    end = messages[-1]
    assert end["status_code"] == TaskStatus.COMPLETED
    assert len(genai.prompts) == 2
    # 每一段是分開的請求，送的是同一份提示詞：寫明整份音檔有 2 位，這一段不一定每一位都出現（#352）
    assert all("整份音檔共有 2 位說話者" in prompt and "這一段不一定每一位都出現" in prompt
               for prompt in genai.prompts)
    assert speakers(api, end["task_uuid"]) == [
        ("S0", "おはよう。"), ("S1", "こんにちは。"), ("S1", "はい。"), ("S0", "またね。")]
    assert "對齊說話者中" in [m["status_text"] for m in messages]
    assert embedder.opened == 1
    # 取嵌入的窗：沒寫結束時間的片段到下一個片段的開始，各段最後一個片段到 Gemini 寫的結束
    assert [spans for _, spans in embedder.calls] == [
        ((0.0, 1.5),), ((1.5, 3.0),), ((0.3, 1.8),), ((1.8, 3.3),)]


def test_without_the_embedder_later_chunks_get_new_numbers(
        api, in_process_run_mode, genai, embedder, two_chunks):
    # 說話者嵌入用不了（例如下載不到權重）：任務照樣完成，後一段的人都用新的編號，不沿用前一段的 S0、S1，
    # 狀態寫明對齊失敗（和本機一樣，#93 第 1 題）
    embedder.open_error = OSError("連不上 Hugging Face")

    messages = transcribe_two_speakers(api, in_process_run_mode, genai, "gemini-chunks-no-embedder.wav")

    end = messages[-1]
    assert end["status_code"] == TaskStatus.COMPLETED
    assert speakers(api, end["task_uuid"]) == [
        ("S0", "おはよう。"), ("S1", "こんにちは。"), ("S2", "はい。"), ("S3", "またね。")]
    assert "說話者對齊失敗" in [m["status_text"] for m in messages]


def test_first_use_of_the_embedder_is_shown(api, in_process_run_mode, genai, embedder, two_chunks):
    # 建立說話者嵌入時回報的進度（例如第一次用時下載權重）照樣廣播給畫面
    embedder.notice = "下載 CAM++ 中（約 30 MB）"

    messages = transcribe_two_speakers(api, in_process_run_mode, genai, "gemini-chunks-first-use.wav")

    assert messages[-1]["status_code"] == TaskStatus.COMPLETED
    assert "下載 CAM++ 中（約 30 MB）" in [m["status_text"] for m in messages]


def test_audio_sent_in_one_request_needs_no_embedder(api, in_process_run_mode, genai, embedder):
    # 一次送得完：同一次請求裡的兩個代號一定是不同的人，不必對齊，也不載入（不下載）說話者嵌入
    genai.replies = [Reply(text="[00:00.50]Speaker 1: おはよう。\n[00:03.00]Speaker 2: こんにちは。")]

    end = transcribe(api, in_process_run_mode, "gemini-one-request-speakers.wav")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert speakers(api, end["task_uuid"]) == [("S0", "おはよう。"), ("S1", "こんにちは。")]
    assert embedder.opened == 0


def test_task_fails_only_when_no_chunk_has_any_line(
        api, in_process_run_mode, genai, three_chunks, monkeypatch):
    # 整個任務合併完一個片段都沒有才算失敗，原因寫明。沒有內容不是轉錄失敗：每一段都長過切段重試
    # 的下限（調成 1 秒），也不切段重試（重試的話，後面的回應會被切出的段用掉，任務反而完成）
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "transcription_max_duration_seconds", 1)
    genai.replies = [Reply(text=""), Reply(text="這段聽不出任何語音。"), Reply(text="[00:01.00]")]

    end = transcribe(api, in_process_run_mode, "gemini-chunks-empty.wav")[-1]

    assert end["status_code"] == TaskStatus.FAILED
    assert "Gemini 的回應沒有任何帶時間戳的文字" in end["status_text"]
    assert "Gemini 的回應沒有任何帶時間戳的文字" in history(
        api, "gemini-chunks-empty.wav")["error_message"]
