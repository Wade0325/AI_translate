"""向系統要求不要自動睡眠（#411）：打真的 Windows 電源要求，不是 Windows 時什麼都不做。

要求有沒有生效，讀系統的執行狀態看（CallNtPowerInformation 的 SystemExecutionState，不需要系統管理員）。
那是整台電腦的狀態：別的程式（例如正在播放的音訊）也可能正在要求，所以只比對持有前後的差異，不斷言某個
旗標一定不在。看不到要求寫的原因：``powercfg /requests`` 要系統管理員權限，由使用者自己確認。
"""
import ctypes
import sys

import pytest

from app.runtime.keep_awake import system_stay_awake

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


@windows_only
def test_the_system_is_kept_awake_while_the_request_is_held():
    withdraw = system_stay_awake(REASON)
    try:
        held = execution_state()
    finally:
        withdraw()

    assert held & ES_SYSTEM_REQUIRED


@windows_only
def test_the_request_does_not_keep_the_display_on():
    # 螢幕照樣會關：只要求系統，不要求螢幕
    before = execution_state()
    withdraw = system_stay_awake(REASON)
    try:
        held = execution_state()
    finally:
        withdraw()

    assert not held & ~before & ES_DISPLAY_REQUIRED


@windows_only
def test_withdrawing_leaves_no_request_behind():
    before = execution_state()
    system_stay_awake(REASON)()

    assert not execution_state() & ~before & ES_SYSTEM_REQUIRED


def test_elsewhere_than_windows_nothing_is_asked(monkeypatch):
    # 例如 Docker 模式的容器（Linux）：不碰 Windows 的 API，撤銷也什麼都不做
    def no_windows_api(*args, **kwargs):
        raise AssertionError("不是 Windows 時不該載入 Windows 的 DLL")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ctypes, "WinDLL", no_windows_api, raising=False)

    system_stay_awake(REASON)()
