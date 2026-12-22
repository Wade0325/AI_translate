"""本機轉錄進行中，電腦不自動睡眠（#411、#402 Q10）：透過 API 跑任務，只把供應商與系統的電源要求換成假的。

其他都走真的：TestClient、sqlite、行程內執行模式與 WebSocket 狀態廣播。系統的電源要求是作業系統的邊界
（Windows 的電源要求），換成假的（tests/support/fake_system_power.py）：測試從它看現在有沒有在要求系統
不要自動睡眠，以及要求、撤銷過幾次。

最後一個本機任務結束之後，過了寬限時間才撤銷。寬限時間的計時器也換成假的：測試用
``system_power.end_grace()`` 讓寬限時間結束，不真的等。

新式待命的筆電用電池時，連螢幕也要求亮著（#402 Q29）。假的系統電源也假裝這台電腦是不是新式待命、
是不是在用電池；定期看一次電源狀態的檢查由測試用 ``system_power.check_power()`` 讓它跑。
"""
import threading

import pytest

import app.runtime.keep_awake  # noqa: F401  app_log 只接得到 fixture 啟動前已經建立的 logger
from app.core.task_status import TaskStatus
from app.runtime import run_mode
from tests.support.fake_provider import FAKE_MODEL, Fail
from tests.support.task_api import receive_until, upload
from tests.support.waiting import TIMEOUT, cancel_when_dispatched, wait_until

SCRIPT = [[(0.2, 1.5, 0, "おはよう。"), (2.3, 3.6, 1, "こんにちは。")]]
ENDED = (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)


def submit(ws, filename: str) -> None:
    """用假供應商（本機的佇列）送出單檔任務。"""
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
    assert system_power.awake  # 寬限時間還沒過
    system_power.end_grace()
    assert (system_power.awake, len(system_power.reasons), system_power.withdrawn) == (False, 1, 1)


def test_the_request_names_the_app_and_says_local_transcription_is_in_progress(
        api, fake, system_power):
    # 使用者在 powercfg /requests 看到的那一行：認得出是這個 app、為什麼不讓電腦睡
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
        # 不放行：假供應商從進度與取消物件得知取消，停下之後任務自己結束
        end = receive_until(ws, *ENDED)[-1]

    assert end["status_code"] == TaskStatus.CANCELLED
    # 寬限時間在任務自己停下、結束之後才開始計時（上面那則已取消是取消端點送的）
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
        # 本機一次只跑一個：第二個任務排在佇列裡，取消之後就不會開始
        submit(queued, queued_file)
        cancel_when_dispatched(api, "uid-awake-queued")
        queued_end = receive_until(queued, *ENDED)[-1]
        awake_after_the_cancel = system_power.awake
        fake.hold.set()
        running_end = receive_until(running, *ENDED)[-1]

    assert queued_end["status_code"] == TaskStatus.CANCELLED
    assert awake_after_the_cancel  # 前一個還在轉錄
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
        # 派送好了（登記了）才放行：第二個排在佇列裡，前一個一結束就開始
        wait_until(lambda: run_mode.get().registered_task("uid-awake-second") is not None)
        fake.hold.set()
        ends = [receive_until(ws, *ENDED)[-1] for ws in (first, second)]

    assert [end["status_code"] for end in ends] == [TaskStatus.COMPLETED] * 2
    # 只要求一次：前一個結束到下一個開始之間沒有撤銷；最後一個結束之後過了寬限時間才撤銷
    assert len(system_power.reasons) == 1
    system_power.end_grace()
    assert (system_power.awake, system_power.withdrawn) == (False, 1)


def test_a_local_task_that_cannot_be_dispatched_does_not_keep_the_computer_awake(
        api, fake, system_power, in_process_run_mode):
    filename = upload(api)
    # 應用程式正在關閉：執行緒池不再收任務，任務交不出去、沒有開始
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
    # 不擋轉錄，但寫進 log：使用者回報轉錄途中電腦睡著了時查得到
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
        # 寬限時間過了、撤銷失敗之後才送下一個：下一個是重新開始的持有
        system_power.end_grace()

    assert len(system_power.reasons) == 2
    assert any("睡眠" in entry and "控制代碼無效" in entry for entry in app_log)


# ─── 新式待命的筆電用電池時，連螢幕也要求亮著（#402 Q29） ─────────────────────

def test_a_local_task_on_a_modern_standby_laptop_on_battery_keeps_the_display_on_too(
        api, fake, system_power):
    # 這類筆電用電池時，Windows 在自動睡眠的時間到了 5 分鐘後收回不要睡眠的要求；螢幕亮著就不進入待命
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
    assert (system_power.awake, system_power.display_on) == (True, True)  # 寬限時間還沒過
    system_power.end_grace()
    assert (system_power.awake, system_power.display_on, system_power.checking) == (False, False, False)
    # 兩種要求寫同一行原因，使用者在 powercfg /requests 的 DISPLAY 與 SYSTEM 底下都認得出來
    assert system_power.display_reasons == system_power.reasons


@pytest.mark.parametrize("on_battery", [False, True], ids=["桌機", "不是新式待命的筆電用電池"])
def test_a_computer_without_modern_standby_never_keeps_the_display_on(
        api, fake, system_power, on_battery):
    # 螢幕照樣會關：只有新式待命的筆電用電池時，Windows 會收回不要睡眠的要求（#402 Q10、Q29）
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

    assert while_transcribing == (True, False, False)  # 也不定期看電源狀態
    assert end["status_code"] == TaskStatus.COMPLETED
    system_power.end_grace()
    assert system_power.display_reasons == []


def test_unplugging_a_modern_standby_laptop_mid_task_keeps_the_display_on_until_it_is_plugged_in_again(
        api, fake, system_power):
    # 筆電最常見的情況：接著電源開始轉錄，途中拔掉、再接上
    system_power.uses_modern_standby = True
    fake.script = list(SCRIPT)
    fake.hold = threading.Event()
    filename = upload(api)
    seen = []
    with api.websocket_connect("/api/v1/ws/uid-display-unplugged") as ws:
        submit(ws, filename)
        assert fake.started.wait(TIMEOUT)
        seen.append((system_power.awake, system_power.display_on))
        system_power.uses_battery = True  # 拔掉電源
        system_power.check_power()
        seen.append((system_power.awake, system_power.display_on))
        system_power.uses_battery = False  # 接上電源
        system_power.check_power()
        seen.append((system_power.awake, system_power.display_on))
        fake.hold.set()
        end = receive_until(ws, *ENDED)[-1]

    assert seen == [(True, False), (True, True), (True, False)]
    assert end["status_code"] == TaskStatus.COMPLETED
    # 系統的要求從頭到尾都在：只要求過一次，寬限時間過了才撤銷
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
    assert system_power.awake  # 系統的要求照樣留著，寬限時間還沒過
    system_power.check_power()  # 寬限時間內照樣定期看電源狀態
    # 寫進 log 一次，這段持有期間不再要求：每 15 秒重試會洗版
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
    # 螢幕的撤銷失敗不能讓系統的要求留下來：電腦會一直到關閉 app 才自動睡眠
    assert (system_power.awake, system_power.withdrawn, system_power.checking) == (False, 1, False)
    assert any("螢幕" in entry and "控制代碼無效" in entry for entry in app_log)
