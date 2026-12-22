"""向系統要求不要自動睡眠、要求螢幕保持亮著（#411）：打真的 Windows 電源要求，不是 Windows 時什麼都不做。

要求有沒有生效，讀系統的執行狀態看（CallNtPowerInformation 的 SystemExecutionState，不需要系統管理員）。
那是整台電腦的狀態：別的程式（例如正在播放的音訊）也可能正在要求，所以只比對持有前後的差異，不斷言某個
旗標一定不在。別的程式已經在要求同一種時看不出差異，那個測試跳過（例如這台電腦上正在轉錄的另一個 Mimiji、
正在播放影片的瀏覽器），不讓它什麼都沒驗就通過。看不到要求寫的原因：``powercfg /requests`` 要系統管理員權限，
由使用者自己確認。
"""
import ctypes
import sys

import pytest

from app.runtime.keep_awake import WINDOWS, KeepAwake, system_keep_display_on, system_stay_awake
from app.utils import power_status

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="要 Windows：電源要求")

ES_SYSTEM_REQUIRED = 0x1
ES_DISPLAY_REQUIRED = 0x2
REASON = "Mimiji 的測試：本機轉錄進行中"


def execution_state() -> int:
    """整台電腦現在的執行狀態（ES_ 旗標）。"""
    from ctypes import wintypes

    powrprof = ctypes.WinDLL("powrprof")
    powrprof.CallNtPowerInformation.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
                                                ctypes.c_void_p, wintypes.ULONG]
    powrprof.CallNtPowerInformation.restype = ctypes.c_long
    state = wintypes.ULONG(0)
    system_execution_state = 16
    status = powrprof.CallNtPowerInformation(system_execution_state, None, 0, ctypes.byref(state),
                                             ctypes.sizeof(state))
    assert status == 0, f"CallNtPowerInformation 回傳 0x{status & 0xFFFFFFFF:08X}"
    return state.value


def state_before(flag: int) -> int:
    """持有前的執行狀態。別的程式已經在要求 ``flag`` 時跳過這個測試：看不出這個要求的差異。"""
    state = execution_state()
    if state & flag:
        pytest.skip(f"別的程式正在要求 0x{flag:X}（系統管理員的 powercfg /requests 看得到是誰），看不出這個要求的差異")
    return state


@windows_only
def test_the_system_is_kept_awake_while_the_request_is_held():
    state_before(ES_SYSTEM_REQUIRED)
    withdraw = system_stay_awake(REASON)
    try:
        held = execution_state()
    finally:
        withdraw()

    assert held & ES_SYSTEM_REQUIRED


@windows_only
def test_the_request_does_not_keep_the_display_on():
    # 螢幕照樣會關：只要求系統，不要求螢幕
    before = state_before(ES_DISPLAY_REQUIRED)
    withdraw = system_stay_awake(REASON)
    try:
        held = execution_state()
    finally:
        withdraw()

    assert not held & ~before & ES_DISPLAY_REQUIRED


@windows_only
def test_withdrawing_leaves_no_request_behind():
    before = state_before(ES_SYSTEM_REQUIRED)
    system_stay_awake(REASON)()

    assert not execution_state() & ~before & ES_SYSTEM_REQUIRED


def test_elsewhere_than_windows_nothing_is_asked(monkeypatch):
    # 例如 Docker 模式的容器（Linux）：不碰 Windows 的 API，撤銷也什麼都不做
    def no_windows_api(*args, **kwargs):
        raise AssertionError("不是 Windows 時不該載入 Windows 的 DLL")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ctypes, "WinDLL", no_windows_api, raising=False)

    system_stay_awake(REASON)()
    system_keep_display_on(REASON)()


# ─── 螢幕保持亮著：只在新式待命的筆電用電池時要求（#402 Q29） ─────────────────

@windows_only
def test_the_display_is_kept_on_while_the_display_request_is_held():
    # 這台的流程從不要求螢幕（不是新式待命），這裡直接要求一次，確認向 Windows 要求的這一段是對的
    state_before(ES_DISPLAY_REQUIRED)
    withdraw = system_keep_display_on(REASON)
    try:
        held = execution_state()
    finally:
        withdraw()

    assert held & ES_DISPLAY_REQUIRED


@windows_only
def test_withdrawing_the_display_request_leaves_no_request_behind():
    before = state_before(ES_DISPLAY_REQUIRED)
    system_keep_display_on(REASON)()

    assert not execution_state() & ~before & ES_DISPLAY_REQUIRED


class Grace:
    """寬限時間的計時器：記下來，由測試結束。"""

    def __init__(self):
        self.pending = []

    def later(self, seconds, fn):
        self.pending.append(fn)
        return lambda: None


@windows_only
def test_the_app_asks_only_for_the_system_unless_this_is_a_modern_standby_laptop_on_battery():
    # 維護者的桌機不是新式待命：照 #402 Q10，螢幕照樣會關。正式的系統電源，讀的是這台電腦真的電源狀態
    if power_status.modern_standby() and power_status.on_battery():
        pytest.skip("新式待命的筆電正在用電池：照 #402 Q29 連螢幕也要求")
    grace = Grace()
    keep_awake = KeepAwake(WINDOWS, later=grace.later)
    before = state_before(ES_DISPLAY_REQUIRED)
    release = keep_awake.hold()
    try:
        held = execution_state()
    finally:
        release()
        for end in grace.pending:
            end()

    assert held & ES_SYSTEM_REQUIRED
    assert not held & ~before & ES_DISPLAY_REQUIRED
