"""本機的任務開始之前，請語言模型讓出顯示卡（#442、ADR 0016）：透過 API 跑任務，供應商與語言模型都是假的。

其他都走真的：TestClient、sqlite、行程內執行模式與 WebSocket 狀態廣播。Strata 的請求長什麼樣子、等多久，見
tests/unit/test_strata.py。
"""
import threading
import time
from dataclasses import replace

import pytest

import app.tasks.transcribe_core  # noqa: F401  app_log 只接得到 fixture 啟動前已經建立的 logger
from app import language_model
from app.core.config import get_settings
from app.core.error_codes import ErrorCode
from app.core.task_status import TaskStatus
from app.language_model import LanguageModelNotReleased
from app.provider.base import DEFAULT_QUEUE
from app.runtime import run_mode
from tests.support.fake_provider import CAPABILITIES, FAKE_MODEL
from tests.support.synthetic_audio import synthetic_audio
from tests.support.task_api import leftovers, receive_until, task_record, upload
from tests.support.waiting import TIMEOUT, cancel_when_dispatched, wait_until

SCRIPT = [[(0.2, 1.5, 0, "おはよう。"), (2.3, 3.6, 1, "こんにちは。")]]
ENDED = (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)

SECRET = "王小明說預算改成八十萬"
"""認得出來的一段會議內容。"""


@pytest.fixture
def loaded(fake_language_model, fake):
    """語言模型開著、佔著顯示卡；假供應商收到音檔時記下那時它還在不在。"""
    fake_language_model.loaded = True
    fake.script = list(SCRIPT)
    fake.examine = lambda _audio: "語言模型還在顯示卡上" if fake_language_model.loaded else "顯示卡空出來了"
    return fake_language_model


def submit(ws, filename: str, **fields) -> None:
    ws.send_json({"filename": filename, "original_filename": filename, "provider": "fake",
                  "model": FAKE_MODEL, "source_lang": "ja", **fields})


def run(api, uid: str, **fields) -> dict:
    """用假供應商（本機的佇列）跑完一個單檔任務，回傳最後一則廣播。"""
    filename = upload(api)
    with api.websocket_connect(f"/api/v1/ws/{uid}") as ws:
        submit(ws, filename, **fields)
        return receive_until(ws, *ENDED)[-1]


def dispatched(file_uid: str) -> str:
    """等到這個檔案的任務派送好了，回傳任務 id。登記在派送之後，任務可能已經先開始等了。"""
    wait_until(lambda: run_mode.get().registered_task(file_uid) is not None)
    return run_mode.get().registered_task(file_uid).task_id


@pytest.mark.parametrize("device", [None, "cpu"], ids=["default-device", "cpu"])
def test_a_local_task_starts_once_the_language_model_has_let_go_of_the_card(
        api, fake, loaded, device):
    end = run(api, f"uid-release-{device}", device=device)

    assert end["status_code"] == TaskStatus.COMPLETED
    assert fake.devices == [device]
    assert fake.examined == ["顯示卡空出來了"]
    assert loaded.releases == 1


def test_a_task_in_the_cloud_leaves_the_language_model_alone(api, fake, loaded):
    fake.model_capabilities = replace(CAPABILITIES, queue=DEFAULT_QUEUE)

    end = run(api, "uid-release-cloud")

    assert end["status_code"] == TaskStatus.COMPLETED
    assert loaded.releases == 0


@pytest.mark.parametrize("setting, value", [
    ("language_model_url", ""),
    ("language_model_url", "http://192.168.1.20:8080"),
    ("app_mode", "docker"),
], ids=["no-address", "another-computer", "docker-mode"])
def test_nothing_changes_while_meetings_are_off(api, fake, loaded, monkeypatch, setting, value):
    monkeypatch.setattr(get_settings(), setting, value)

    end = run(api, "uid-release-off")

    assert end["status_code"] == TaskStatus.COMPLETED
    assert loaded.releases == 0


def test_a_language_model_that_is_not_open_changes_nothing(
        api, fake, monkeypatch, app_log, no_real_language_model):
    # 不換上假的語言模型：從設定一路走到真的轉接器，連線由 no_real_language_model 擋下
    monkeypatch.setattr(get_settings(), "app_mode", "standalone")
    monkeypatch.setattr(get_settings(), "language_model_url", "http://localhost:8080/v1")
    fake.script = list(SCRIPT)

    end = run(api, "uid-release-not-open")

    assert end["status_code"] == TaskStatus.COMPLETED
    assert no_real_language_model == [("localhost", 8080)]
    no_real_language_model.clear()
    assert [line for line in app_log if "語言模型" in line] == []


def test_a_language_model_that_does_not_let_go_does_not_stop_the_task(api, fake, loaded, app_log):
    loaded.release_error = LanguageModelNotReleased("正在使用中，等了 300 秒")

    end = run(api, "uid-release-kept")

    assert end["status_code"] == TaskStatus.COMPLETED
    [line] = [line for line in app_log if "語言模型" in line]
    assert end["task_uuid"] in line
    assert "正在使用中，等了 300 秒" in line and "照樣轉錄" in line


@pytest.mark.parametrize("breaks", ["release", "current"])
def test_an_unexpected_error_does_not_stop_the_task_and_its_text_is_not_logged(
        api, fake, loaded, app_log, monkeypatch, breaks):
    def broken(*_, **__):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(loaded if breaks == "release" else language_model, breaks, broken)

    end = run(api, "uid-release-broken")

    assert end["status_code"] == TaskStatus.COMPLETED
    [line] = [line for line in app_log if "語言模型" in line]
    assert end["task_uuid"] in line and "RuntimeError" in line
    assert SECRET not in "\n".join(app_log)


def test_a_task_cancelled_while_waiting_for_the_card_never_starts(api, fake, loaded, db_session):
    loaded.hang()
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-release-cancelled") as ws:
        submit(ws, filename)
        assert loaded.waiting.wait(TIMEOUT)
        task_uuid = dispatched("uid-release-cancelled")
        # 還沒開始轉錄：等的時候紀錄是排隊中（#426）
        assert task_record(db_session, task_uuid).status == TaskStatus.QUEUED
        assert cancel_when_dispatched(api, "uid-release-cancelled")["cancelled"]
        wait_until(lambda: not run_mode.get().is_alive(task_uuid))

    record = task_record(db_session, task_uuid)
    assert (record.status, record.started_at) == (TaskStatus.CANCELLED, None)
    assert (fake.opened, fake.calls) == (0, [])


def test_closing_the_language_model_frees_the_card(api, fake, loaded):
    loaded.hang()
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-release-closed") as ws:
        submit(ws, filename)
        assert loaded.waiting.wait(TIMEOUT)
        loaded.opened = False
        end = receive_until(ws, *ENDED)[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert fake.examined == ["顯示卡空出來了"]


def test_waiting_for_the_card_is_not_processing_time(api, fake, loaded, db_session):
    loaded.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-release-time") as ws:
        submit(ws, filename)
        assert loaded.waiting.wait(TIMEOUT)
        time.sleep(0.5)
        released_at = time.time()
        loaded.hold.set()
        end = receive_until(ws, *ENDED)[-1]
        since_release = time.time() - released_at

    assert end["status_code"] == TaskStatus.COMPLETED
    assert task_record(db_session, end["task_uuid"]).processing_time_seconds <= since_release


def test_closing_the_app_while_waiting_ends_the_task_like_one_still_in_the_queue(
        api, fake, loaded, in_process_run_mode, data_dir, db_session):
    loaded.hang()
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-release-closing") as ws:
        submit(ws, filename)
        assert loaded.waiting.wait(TIMEOUT)
        task_uuid = dispatched("uid-release-closing")
        run_mode.close()
        # 行程要等這個任務結束才關得掉
        started = time.monotonic()
        in_process_run_mode.close(wait=True)
        waited = time.monotonic() - started

    record = task_record(db_session, task_uuid)
    assert (record.status, record.error_code) == (TaskStatus.FAILED, ErrorCode.INTERRUPTED)
    assert "沒有開始轉錄" in record.error_message
    # 上傳檔搬進了保留區，之後可以重新轉錄
    assert leftovers(data_dir) == []
    assert api.get(f"/api/v1/transcripts/{task_uuid}/audio").content == synthetic_audio()
    assert waited < 5
    assert fake.calls == []
