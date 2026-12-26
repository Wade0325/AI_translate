from __future__ import annotations

import sys
import threading
from typing import Callable, Optional, Protocol

from app.utils import power_status
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

Withdraw = Callable[[], None]


class SystemPower(Protocol):
    def stay_awake(self, reason: str) -> Withdraw:
        ...

    def keep_display_on(self, reason: str) -> Withdraw:
        ...

    def modern_standby(self) -> bool:
        ...

    def on_battery(self) -> bool:
        ...


REASON = "Mimiji：本機轉錄進行中"

GRACE_SECONDS = 60.0
"""Windows 的閒置時間早就到了時，撤銷的那一刻就可能睡著。"""

CHECK_SECONDS = 15.0
"""短於 Windows 可以設定的最短關螢幕時間（1 分鐘）"""

Later = Callable[[float, Callable[[], None]], Callable[[], None]]

Every = Callable[[float, Callable[[], None]], Callable[[], None]]


def _withdraw_nothing() -> None:
    pass


def _later(seconds: float, fn: Callable[[], None]) -> Callable[[], None]:
    timer = threading.Timer(seconds, fn)
    timer.daemon = True
    timer.start()
    return timer.cancel


def _every(seconds: float, fn: Callable[[], None]) -> Callable[[], None]:
    stop = threading.Event()

    def run() -> None:
        while not stop.wait(seconds):
            fn()

    threading.Thread(target=run, name="keep-awake-battery", daemon=True).start()
    # 停止時不等這條執行緒結束：呼叫端（KeepAwake）拿著鎖停止，而 fn 可能正在等同一把鎖
    return stop.set


_DISPLAY_REQUIRED = 0
_SYSTEM_REQUIRED = 1


def system_stay_awake(reason: str) -> Withdraw:
    """不用 ``SetThreadExecutionState``：它綁在呼叫的執行緒上，執行緒結束就失效，而提出與撤銷在不同的執行緒。
    電源要求綁在 handle 上，行程結束時系統關掉 handle，要求跟著消失。
    """
    return _power_request(reason, _SYSTEM_REQUIRED, "不要自動睡眠")


def system_keep_display_on(reason: str) -> Withdraw:
    """新式待命的筆電在螢幕關掉時進入待命；用電池時，不要睡眠的要求最多再擋 5 分鐘（#402 Q29）。
    螢幕的要求要和系統的要求一起持有（``PowerSetRequest`` 的說明）。
    """
    return _power_request(reason, _DISPLAY_REQUIRED, "螢幕保持亮著")


def _power_request(reason: str, request_type: int, what: str) -> Withdraw:
    if sys.platform != "win32":
        return _withdraw_nothing
    import ctypes
    from ctypes import wintypes

    class Detailed(ctypes.Structure):
        _fields_ = [("LocalizedReasonModule", wintypes.HMODULE),
                    ("LocalizedReasonId", wintypes.ULONG),
                    ("ReasonStringCount", wintypes.ULONG),
                    ("ReasonStrings", ctypes.POINTER(wintypes.LPWSTR))]

    class Reason(ctypes.Union):
        _fields_ = [("Detailed", Detailed), ("SimpleReasonString", wintypes.LPWSTR)]

    class ReasonContext(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG), ("Flags", wintypes.DWORD), ("Reason", Reason)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.PowerCreateRequest.argtypes = [ctypes.POINTER(ReasonContext)]
    kernel32.PowerCreateRequest.restype = wintypes.HANDLE
    kernel32.PowerSetRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
    kernel32.PowerSetRequest.restype = wintypes.BOOL
    kernel32.PowerClearRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
    kernel32.PowerClearRequest.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    text = ctypes.create_unicode_buffer(reason)
    context = ReasonContext(Version=0, Flags=0x1)  # POWER_REQUEST_CONTEXT_VERSION、_SIMPLE_STRING
    context.Reason.SimpleReasonString = ctypes.cast(text, wintypes.LPWSTR)
    handle = kernel32.PowerCreateRequest(ctypes.byref(context))
    if not handle or handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel32.PowerSetRequest(handle, request_type):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(handle)
        raise ctypes.WinError(error)
    logger.info(f"已向 Windows 要求{what}（{reason}）")

    def withdraw() -> None:
        cleared = kernel32.PowerClearRequest(handle, request_type)
        error = ctypes.get_last_error()
        kernel32.CloseHandle(handle)
        if not cleared:
            raise ctypes.WinError(error)
        logger.info(f"已撤銷{what}的要求（{reason}）")

    return withdraw


class _Windows:
    def stay_awake(self, reason: str) -> Withdraw:
        return system_stay_awake(reason)

    def keep_display_on(self, reason: str) -> Withdraw:
        return system_keep_display_on(reason)

    def modern_standby(self) -> bool:
        return power_status.modern_standby()

    def on_battery(self) -> bool:
        return power_status.on_battery()


WINDOWS: SystemPower = _Windows()


class KeepAwake:
    def __init__(self, power: SystemPower, *, grace: float = GRACE_SECONDS, later: Later = _later,
                 every: Every = _every):
        self._power = power
        self._grace = grace
        self._later = later
        self._every = every
        self._lock = threading.Lock()
        self._holds = 0
        self._withdraw: Optional[Withdraw] = None
        self._withdraw_display: Optional[Withdraw] = None
        self._display_refused = False
        self._stop_checking: Callable[[], None] = _withdraw_nothing
        self._grace_period: Optional[object] = None
        self._cancel_grace: Callable[[], None] = _withdraw_nothing

    def hold(self) -> Callable[[], None]:
        with self._lock:
            self._holds += 1
            if self._grace_period is not None:
                self._grace_period = None
                self._cancel_grace()
            elif self._holds == 1:
                self._request()
        return self._release

    def _request(self) -> None:
        try:
            self._withdraw = self._power.stay_awake(REASON)
        except Exception as e:
            logger.warning(f"無法要求系統不要自動睡眠，轉錄途中電腦可能會自動睡眠: {e}")
            return
        if self._power.modern_standby():
            self._display_refused = False
            self._check_battery()
            self._stop_checking = self._every(CHECK_SECONDS, self._battery_checked)

    def _battery_checked(self) -> None:
        with self._lock:
            if self._withdraw is not None:
                self._check_battery()

    def _check_battery(self) -> None:
        on_battery = self._power.on_battery()
        if on_battery and self._withdraw_display is None and not self._display_refused:
            try:
                self._withdraw_display = self._power.keep_display_on(REASON)
            except Exception as e:
                self._display_refused = True
                logger.warning(f"無法要求螢幕保持亮著，新式待命的筆電用電池時轉錄途中電腦可能會睡著: {e}")
        elif not on_battery:
            self._withdraw_display_request()

    def _withdraw_display_request(self) -> None:
        if self._withdraw_display is None:
            return
        withdraw, self._withdraw_display = self._withdraw_display, None
        try:
            withdraw()
        except Exception as e:
            logger.warning(f"無法撤銷螢幕保持亮著的要求，螢幕可能要等關閉 app 之後才會自動關掉: {e}")

    def _release(self) -> None:
        with self._lock:
            self._holds -= 1
            if self._holds == 0 and self._withdraw is not None:
                period = object()
                self._grace_period = period
                self._cancel_grace = self._later(self._grace, lambda: self._grace_over(period))

    def _grace_over(self, period: object) -> None:
        with self._lock:
            if period is not self._grace_period or self._withdraw is None:
                return
            self._grace_period = None
            self._stop_checking()
            self._stop_checking = _withdraw_nothing
            self._withdraw_display_request()
            withdraw, self._withdraw = self._withdraw, None
            try:
                withdraw()
            except Exception as e:
                logger.warning(f"無法撤銷不要自動睡眠的要求，電腦可能要等關閉 app 之後才會自動睡眠: {e}")


_current: Optional[KeepAwake] = None
_current_lock = threading.Lock()


def hold() -> Callable[[], None]:
    global _current
    with _current_lock:
        if _current is None:
            _current = KeepAwake(WINDOWS)
        keep_awake = _current
    return keep_awake.hold()


def use(keep_awake: Optional[KeepAwake]) -> Optional[KeepAwake]:
    global _current
    with _current_lock:
        previous, _current = _current, keep_awake
    return previous
