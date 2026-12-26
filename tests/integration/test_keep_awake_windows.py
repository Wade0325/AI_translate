"""那是整台電腦的狀態：別的程式（例如正在播放的音訊）也可能正在要求，所以只比對持有前後的差異，
不斷言某個旗標一定不在。
"""
import ctypes
import sys

import pytest

from app.runtime.keep_awake import WINDOWS, KeepAwake, system_keep_display_on, system_stay_awake
from app.utils import power_status
from tests.support.fake_system_power import ManualTimers

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="要 Windows：電源要求")

ES_SYSTEM_REQUIRED = 0x1
ES_DISPLAY_REQUIRED = 0x2
REASON = "Mimiji 的測試：本機轉錄進行中"


def execution_state() -> int:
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
    def no_windows_api(*args, **kwargs):
        raise AssertionError("不是 Windows 時不該載入 Windows 的 DLL")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ctypes, "WinDLL", no_windows_api, raising=False)

    system_stay_awake(REASON)()
    system_keep_display_on(REASON)()


@windows_only
def test_the_display_is_kept_on_while_the_display_request_is_held():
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


@windows_only
def test_the_app_asks_only_for_the_system_unless_this_is_a_modern_standby_laptop_on_battery():
    if power_status.modern_standby() and power_status.on_battery():
        pytest.skip("新式待命的筆電正在用電池：照 #402 Q29 連螢幕也要求")
    grace = ManualTimers()
    keep_awake = KeepAwake(WINDOWS, later=grace.later)
    before = state_before(ES_DISPLAY_REQUIRED)
    release = keep_awake.hold()
    try:
        held = execution_state()
    finally:
        release()
        for end in grace.started:
            end()

    assert held & ES_SYSTEM_REQUIRED
    assert not held & ~before & ES_DISPLAY_REQUIRED
