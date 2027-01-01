import threading
import time
from dataclasses import replace

import pytest

import app.tasks.transcribe_core  # noqa: F401
from app import language_model
from app.core.config import get_settings
from app.core.error_codes import ErrorCode
from app.core.task_status import TaskStatus
from app.language_model import LanguageModelNotReleased
from app.provider.base import DEFAULT_QUEUE
from app.runtime import run_mode
from tests.support.fake_provider import CAPABILITIES
from tests.support.synthetic_audio import synthetic_audio
from tests.support.task_api import cancel, leftovers, run_task, send_task, task_record, until_ended
from tests.support.waiting import TIMEOUT

SCRIPT = [[(0.2, 1.5, 0, "おはよう。"), (2.3, 3.6, 1, "こんにちは。")]]

SECRET = "王小明說預算改成八十萬"


@pytest.fixture
def loaded(fake_language_model, fake):
    fake_language_model.loaded = True
    fake.script = list(SCRIPT)
    fake.examine = lambda _audio: "語言模型還在顯示卡上" if fake_language_model.loaded else "顯示卡空出來了"
    return fake_language_model


@pytest.mark.parametrize("device", [None, "cpu"], ids=["default-device", "cpu"])
def test_a_local_task_starts_once_the_language_model_has_let_go_of_the_card(
        api, fake, loaded, device):
    end = run_task(api, f"uid-release-{device}", device=device)[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert fake.devices == [device]
    assert fake.examined == ["顯示卡空出來了"]
    assert loaded.releases == 1


def test_a_task_in_the_cloud_leaves_the_language_model_alone(api, fake, loaded):
    fake.model_capabilities = replace(CAPABILITIES, queue=DEFAULT_QUEUE)

    end = run_task(api, "uid-release-cloud")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert loaded.releases == 0


@pytest.mark.parametrize("setting, value", [
    ("language_model_url", ""),
    ("language_model_url", "http://192.168.1.20:8080"),
    ("app_mode", "docker"),
], ids=["no-address", "another-computer", "docker-mode"])
def test_nothing_changes_while_meetings_are_off(api, fake, loaded, monkeypatch, setting, value):
    monkeypatch.setattr(get_settings(), setting, value)

    end = run_task(api, "uid-release-off")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert loaded.releases == 0


def test_a_language_model_that_is_not_open_changes_nothing(
        api, fake, monkeypatch, app_log, no_real_language_model):
    monkeypatch.setattr(get_settings(), "app_mode", "standalone")
    monkeypatch.setattr(get_settings(), "language_model_url", "http://localhost:8080/v1")
    fake.script = list(SCRIPT)

    end = run_task(api, "uid-release-not-open")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert no_real_language_model == [("localhost", 8080)]
    no_real_language_model.clear()
    assert [line for line in app_log if "語言模型" in line] == []


def test_a_language_model_that_does_not_let_go_does_not_stop_the_task(api, fake, loaded, app_log):
    loaded.release_error = LanguageModelNotReleased("正在使用中，等了 300 秒")

    end = run_task(api, "uid-release-kept")[-1]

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

    end = run_task(api, "uid-release-broken")[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    [line] = [line for line in app_log if "語言模型" in line]
    assert end["task_uuid"] in line and "RuntimeError" in line
    assert SECRET not in "\n".join(app_log)


def test_a_task_cancelled_while_waiting_for_the_card_never_starts(api, fake, loaded, db_session):
    loaded.hang()
    task_uuid = send_task(api, "uid-release-cancelled")
    assert loaded.waiting.wait(TIMEOUT)
    assert task_record(db_session, task_uuid).status == TaskStatus.QUEUED
    assert cancel(api, task_uuid)["cancelled"]
    until_ended(task_uuid)

    record = task_record(db_session, task_uuid)
    assert (record.status, record.started_at) == (TaskStatus.CANCELLED, None)
    assert (fake.opened, fake.calls) == (0, [])


def test_closing_the_language_model_frees_the_card(api, fake, loaded):
    loaded.hang()
    task_uuid = send_task(api, "uid-release-closed")
    assert loaded.waiting.wait(TIMEOUT)
    loaded.opened = False
    end = until_ended(task_uuid)[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert fake.examined == ["顯示卡空出來了"]


def test_waiting_for_the_card_is_not_processing_time(api, fake, loaded, db_session):
    loaded.hold = threading.Event()
    task_uuid = send_task(api, "uid-release-time")
    assert loaded.waiting.wait(TIMEOUT)
    time.sleep(0.5)
    released_at = time.time()
    loaded.hold.set()
    end = until_ended(task_uuid)[-1]
    since_release = time.time() - released_at

    assert end["status_code"] == TaskStatus.COMPLETED
    assert task_record(db_session, end["task_uuid"]).processing_time_seconds <= since_release


def test_closing_the_app_while_waiting_ends_the_task_like_one_still_in_the_queue(
        api, fake, loaded, in_process_run_mode, data_dir, db_session):
    loaded.hang()
    task_uuid = send_task(api, "uid-release-closing")
    assert loaded.waiting.wait(TIMEOUT)
    run_mode.close()
    started = time.monotonic()
    in_process_run_mode.close(wait=True)
    waited = time.monotonic() - started

    record = task_record(db_session, task_uuid)
    assert (record.status, record.error_code) == (TaskStatus.FAILED, ErrorCode.INTERRUPTED)
    assert "沒有開始轉錄" in record.error_message
    assert leftovers(data_dir) == []
    assert api.get(f"/api/v1/transcripts/{task_uuid}/audio").content == synthetic_audio()
    assert waited < 5
    assert fake.calls == []
