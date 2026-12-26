import threading

import pytest

import app.runtime.keep_awake  # noqa: F401
from app.core.task_status import TaskStatus
from tests.support.fake_provider import FAKE_MODEL, Fail
from tests.support.task_api import dispatched, receive_until, upload
from tests.support.waiting import TIMEOUT, cancel_when_dispatched

SCRIPT = [[(0.2, 1.5, 0, "おはよう。"), (2.3, 3.6, 1, "こんにちは。")]]
ENDED = (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)


def submit(ws, filename: str) -> None:
    ws.send_json({"filename": filename, "original_filename": filename,
                  "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja"})


def test_a_local_task_keeps_the_computer_awake_until_the_grace_period_after_it_completes(
        api, fake, system_power):
    fake.script = list(SCRIPT)
    fake.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-awake") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        awake_while_transcribing = system_power.awake
        fake.hold.set()
        end = receive_until(ws, *ENDED)[-1]

    assert awake_while_transcribing
    assert end["status_code"] == TaskStatus.COMPLETED
    assert system_power.awake
    system_power.end_grace()
    assert (system_power.awake, len(system_power.reasons), system_power.withdrawn) == (False, 1, 1)


def test_the_request_names_the_app_and_says_local_transcription_is_in_progress(
        api, fake, system_power):
    fake.script = list(SCRIPT)
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-awake-reason") as ws:
        submit(ws, filename)
        receive_until(ws, *ENDED)

    [reason] = system_power.reasons
    assert "Mimiji" in reason and "本機轉錄進行中" in reason


def test_a_failed_local_task_withdraws_the_request(api, fake, system_power):
    fake.script = [Fail("顯卡記憶體不足")]
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-awake-failed") as ws:
        submit(ws, filename)
        end = receive_until(ws, *ENDED)[-1]

    assert end["status_code"] == TaskStatus.FAILED
    system_power.end_grace()
    assert (system_power.awake, len(system_power.reasons), system_power.withdrawn) == (False, 1, 1)


def test_a_local_task_cancelled_while_transcribing_withdraws_the_request(api, fake, system_power):
    fake.script = list(SCRIPT)
    fake.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-awake-cancelled") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        cancel_when_dispatched(api, "uid-awake-cancelled")
        end = receive_until(ws, *ENDED)[-1]

    assert end["status_code"] == TaskStatus.CANCELLED
    system_power.end_grace()
    assert fake.cancelled == 1
    assert (system_power.awake, len(system_power.reasons), system_power.withdrawn) == (False, 1, 1)


def test_a_local_task_cancelled_in_the_queue_does_not_keep_the_computer_awake(
        api, fake, system_power):
    fake.script = list(SCRIPT)
    fake.hold = threading.Event()
    running_file, queued_file = upload(api, "a.wav"), upload(api, "b.wav")
    with api.websocket_connect("/api/v1/ws/uid-awake-running") as running, \
            api.websocket_connect("/api/v1/ws/uid-awake-queued") as queued:
        submit(running, running_file)
        assert fake.started.wait(TIMEOUT)
        submit(queued, queued_file)
        cancel_when_dispatched(api, "uid-awake-queued")
        queued_end = receive_until(queued, *ENDED)[-1]
        awake_after_the_cancel = system_power.awake
        fake.hold.set()
        running_end = receive_until(running, *ENDED)[-1]

    assert queued_end["status_code"] == TaskStatus.CANCELLED
    assert awake_after_the_cancel
    assert running_end["status_code"] == TaskStatus.COMPLETED
    system_power.end_grace()
    assert (system_power.awake, len(system_power.reasons), system_power.withdrawn) == (False, 1, 1)


def test_two_local_tasks_in_a_row_keep_the_computer_awake_without_a_gap(api, fake, system_power):
    fake.script = list(SCRIPT) * 2
    fake.hold = threading.Event()
    first_file, second_file = upload(api, "a.wav"), upload(api, "b.wav")
    with api.websocket_connect("/api/v1/ws/uid-awake-first") as first, \
            api.websocket_connect("/api/v1/ws/uid-awake-second") as second:
        submit(first, first_file)
        assert fake.started.wait(TIMEOUT)
        submit(second, second_file)
        dispatched(second)
        fake.hold.set()
        ends = [receive_until(ws, *ENDED)[-1] for ws in (first, second)]

    assert [end["status_code"] for end in ends] == [TaskStatus.COMPLETED] * 2
    assert len(system_power.reasons) == 1
    system_power.end_grace()
    assert (system_power.awake, system_power.withdrawn) == (False, 1)


def test_a_local_task_that_cannot_be_dispatched_does_not_keep_the_computer_awake(
        api, fake, system_power, in_process_run_mode):
    filename = upload(api)
    in_process_run_mode.close()
    with api.websocket_connect("/api/v1/ws/uid-awake-not-dispatched") as ws:
        submit(ws, filename)
        end = receive_until(ws, *ENDED)[-1]

    assert end["status_code"] == TaskStatus.FAILED
    assert system_power.reasons == []
    assert fake.calls == []


def test_a_local_task_still_completes_when_the_system_refuses_the_request(
        api, fake, system_power, app_log):
    system_power.failure = OSError(22, "參數不正確")
    fake.script = list(SCRIPT)
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-awake-refused") as ws:
        submit(ws, filename)
        end = receive_until(ws, *ENDED)[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert any("睡眠" in entry and "參數不正確" in entry for entry in app_log)


def test_a_failed_withdrawal_is_logged_and_the_next_local_task_asks_again(
        api, fake, system_power, app_log):
    system_power.withdraw_failure = OSError(6, "控制代碼無效")
    fake.script = list(SCRIPT) * 2
    for uid in ("uid-awake-withdraw-1", "uid-awake-withdraw-2"):
        filename = upload(api)
        with api.websocket_connect(f"/api/v1/ws/{uid}") as ws:
            submit(ws, filename)
            assert receive_until(ws, *ENDED)[-1]["status_code"] == TaskStatus.COMPLETED
        system_power.end_grace()

    assert len(system_power.reasons) == 2
    assert any("睡眠" in entry and "控制代碼無效" in entry for entry in app_log)


def test_a_local_task_on_a_modern_standby_laptop_on_battery_keeps_the_display_on_too(
        api, fake, system_power):
    system_power.uses_modern_standby = True
    system_power.uses_battery = True
    fake.script = list(SCRIPT)
    fake.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-display-battery") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        while_transcribing = (system_power.awake, system_power.display_on)
        fake.hold.set()
        end = receive_until(ws, *ENDED)[-1]

    assert while_transcribing == (True, True)
    assert end["status_code"] == TaskStatus.COMPLETED
    assert (system_power.awake, system_power.display_on) == (True, True)
    system_power.end_grace()
    assert (system_power.awake, system_power.display_on, system_power.checking) == (False, False, False)
    assert system_power.display_reasons == system_power.reasons


@pytest.mark.parametrize("on_battery", [False, True], ids=["桌機", "不是新式待命的筆電用電池"])
def test_a_computer_without_modern_standby_never_keeps_the_display_on(
        api, fake, system_power, on_battery):
    system_power.uses_battery = on_battery
    fake.script = list(SCRIPT)
    fake.hold = threading.Event()
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-display-never") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        while_transcribing = (system_power.awake, system_power.display_on, system_power.checking)
        fake.hold.set()
        end = receive_until(ws, *ENDED)[-1]

    assert while_transcribing == (True, False, False)
    assert end["status_code"] == TaskStatus.COMPLETED
    system_power.end_grace()
    assert system_power.display_reasons == []


def test_unplugging_a_modern_standby_laptop_mid_task_keeps_the_display_on_until_it_is_plugged_in_again(
        api, fake, system_power):
    system_power.uses_modern_standby = True
    fake.script = list(SCRIPT)
    fake.hold = threading.Event()
    filename = upload(api)
    seen = []
    with api.websocket_connect("/api/v1/ws/uid-display-unplugged") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        seen.append((system_power.awake, system_power.display_on))
        system_power.uses_battery = True
        system_power.check_power()
        seen.append((system_power.awake, system_power.display_on))
        system_power.uses_battery = False
        system_power.check_power()
        seen.append((system_power.awake, system_power.display_on))
        fake.hold.set()
        end = receive_until(ws, *ENDED)[-1]

    assert seen == [(True, False), (True, True), (True, False)]
    assert end["status_code"] == TaskStatus.COMPLETED
    assert (len(system_power.reasons), system_power.withdrawn) == (1, 0)
    system_power.end_grace()
    assert (system_power.awake, system_power.display_on, system_power.checking) == (False, False, False)


def test_a_local_task_still_completes_when_the_display_request_is_refused(
        api, fake, system_power, app_log):
    system_power.uses_modern_standby = True
    system_power.uses_battery = True
    system_power.display_failure = OSError(87, "參數不正確")
    fake.script = list(SCRIPT)
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-display-refused") as ws:
        submit(ws, filename)
        end = receive_until(ws, *ENDED)[-1]

    assert end["status_code"] == TaskStatus.COMPLETED
    assert system_power.awake
    system_power.check_power()
    assert len([entry for entry in app_log if "螢幕" in entry and "參數不正確" in entry]) == 1


def test_a_failed_display_withdrawal_is_logged_and_the_system_request_is_still_withdrawn(
        api, fake, system_power, app_log):
    system_power.uses_modern_standby = True
    system_power.uses_battery = True
    system_power.display_withdraw_failure = OSError(6, "控制代碼無效")
    fake.script = list(SCRIPT)
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-display-withdraw") as ws:
        submit(ws, filename)
        assert receive_until(ws, *ENDED)[-1]["status_code"] == TaskStatus.COMPLETED

    system_power.end_grace()
    assert (system_power.awake, system_power.withdrawn, system_power.checking) == (False, 1, False)
    assert any("螢幕" in entry and "控制代碼無效" in entry for entry in app_log)
