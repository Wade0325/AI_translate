"""本機有任務在跑時，不讓電腦自動睡眠（#411、#402 Q10）。

筆電常見閒置 15～30 分鐘就睡眠，睡了轉錄就停住，等喚醒才繼續；用 CPU 轉 1 小時的錄音要 1.5～2 小時。

- 本機的任務在哪個行程執行，就在那裡持有（:func:`hold`，由 :func:`app.tasks.transcribe_core.run_transcription`
  呼叫）：免安裝模式是 app 本身，Docker 模式是主機的 GPU worker（``local_worker.bat``，Windows 上的行程）。
  每個行程一個 :class:`KeepAwake`。
- :class:`KeepAwake` 從第一個持有開始向系統要求不要自動睡眠；最後一個放開之後，過了寬限時間
  （:data:`GRACE_SECONDS`）才撤銷，寬限時間內又有本機的任務開始就繼續原本的要求，所以接著跑的任務中間
  不撤銷。
- 螢幕照樣會關，只有新式待命（Modern Standby）的筆電用電池時例外，連螢幕也要求亮著（#402 Q29）：這類筆電在
  螢幕關掉時進入待命，用電池時不要睡眠的要求最多再擋 5 分鐘。要求期間（含寬限時間）每隔 :data:`CHECK_SECONDS`
  看一次是不是在用電池：拔掉電源就要求螢幕，接上就撤銷螢幕的要求。
- 系統不接受要求或撤銷失敗時只記 log，轉錄照樣進行。向系統要求的方法見 :func:`system_stay_awake` 與
  :func:`system_keep_display_on`。
"""

from __future__ import annotations

import sys
import threading
from typing import Callable, Optional, Protocol

from app.utils import power_status
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

Withdraw = Callable[[], None]
"""撤銷一次向系統提出的要求。"""


class SystemPower(Protocol):
    """作業系統的電源：向系統提出要求、讀電源狀態。正式的是 :data:`WINDOWS`，測試換成假的。"""

    def stay_awake(self, reason: str) -> Withdraw:
        """向系統要求不要自動睡眠，參數是給使用者看的原因；回傳撤銷這次要求的函式。不接受時拋出例外。"""
        ...

    def keep_display_on(self, reason: str) -> Withdraw:
        """向系統要求螢幕保持亮著，其他同 :meth:`stay_awake`。"""
        ...

    def modern_standby(self) -> bool:
        """這台電腦用新式待命（Modern Standby）。"""
        ...

    def on_battery(self) -> bool:
        """這台電腦現在正在用電池。"""
        ...


REASON = "Mimiji：本機轉錄進行中"
"""向系統提出要求時寫的原因：使用者在 ``powercfg /requests`` 看到這一行，認得出是這個 app。"""

GRACE_SECONDS = 60.0
"""最後一個持有放開之後，等這麼久才撤銷。

接著跑的兩個任務之間不撤銷：Windows 的閒置時間早就到了時，撤銷的那一刻就可能睡著。本機一次跑一個，前一個
結束、下一個馬上開始（免安裝模式從行程內的佇列拿，Docker 模式由 GPU worker 從 Redis 拿），中間遠短於這個
時間；GPU worker 看不到 Redis 裡還有沒有排隊的任務，所以用等待時間，不看佇列。"""

CHECK_SECONDS = 15.0
"""新式待命的電腦每隔這麼久看一次是不是在用電池：短於 Windows 可以設定的最短關螢幕時間（1 分鐘），拔掉電源之後
來得及在螢幕關掉之前要求螢幕保持亮著。"""

Later = Callable[[float, Callable[[], None]], Callable[[], None]]
"""``later(seconds, fn)``：過 seconds 秒在別的執行緒呼叫 fn，回傳取消的函式。"""

Every = Callable[[float, Callable[[], None]], Callable[[], None]]
"""``every(seconds, fn)``：每隔 seconds 秒在別的執行緒呼叫 fn，回傳停止的函式。停止的函式不等那條執行緒結束：
它可能正在等停止的人拿著的鎖。"""


def _withdraw_nothing() -> None:
    pass


def _later(seconds: float, fn: Callable[[], None]) -> Callable[[], None]:
    timer = threading.Timer(seconds, fn)
    timer.daemon = True  # 寬限時間不擋住行程結束：行程結束時系統跟著撤銷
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


_DISPLAY_REQUIRED = 0  # POWER_REQUEST_TYPE 的 PowerRequestDisplayRequired
_SYSTEM_REQUIRED = 1  # PowerRequestSystemRequired


def system_stay_awake(reason: str) -> Withdraw:
    """向 Windows 要求不要自動睡眠，回傳撤銷的函式；不是 Windows 時什麼都不做（例如 Docker 模式的容器）。

    用電源要求（``PowerCreateRequest``＋``PowerSetRequest`` 的 ``PowerRequestSystemRequired``）：要求綁在
    handle 上，哪個執行緒撤銷都可以，``powercfg /requests`` 列出 ``reason``；行程結束時系統關掉 handle，
    要求跟著消失。不用 ``SetThreadExecutionState``：它綁在呼叫的執行緒上，執行緒結束就失效，而提出與撤銷
    在不同的執行緒（提出在執行任務的執行緒，撤銷在寬限時間的計時器執行緒）。

    只要求系統、不要求螢幕：螢幕照樣會關，只有新式待命的筆電用電池時，:class:`KeepAwake` 另外要求螢幕保持亮著
    （:func:`system_keep_display_on`）。使用者自己讓電腦睡眠（闔上螢幕、按電源鍵、從開始功能表選睡眠）時，
    Windows 結束電源要求，照樣會睡。新式待命的筆電用電池時，Windows 在自動睡眠的時間到了之後 5 分鐘結束這個要求。

    Raises:
        OSError: Windows 不接受要求。
    """
    return _power_request(reason, _SYSTEM_REQUIRED, "不要自動睡眠")


def system_keep_display_on(reason: str) -> Withdraw:
    """向 Windows 要求螢幕保持亮著（``PowerRequestDisplayRequired``），其他同 :func:`system_stay_awake`。

    新式待命的筆電在螢幕關掉時進入待命；用電池時，不要睡眠的要求最多再擋 5 分鐘（#402 Q29）。螢幕的要求要和
    系統的要求一起持有（``PowerSetRequest`` 的說明）。
    """
    return _power_request(reason, _DISPLAY_REQUIRED, "螢幕保持亮著")


def _power_request(reason: str, request_type: int, what: str) -> Withdraw:
    """提出一個 Windows 的電源要求（一個 handle），回傳撤銷的函式；``what`` 是寫進 log 的要求內容。"""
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

    class ReasonContext(ctypes.Structure):  # REASON_CONTEXT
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
    if not handle or handle == wintypes.HANDLE(-1).value:  # INVALID_HANDLE_VALUE
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel32.PowerSetRequest(handle, request_type):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(handle)
        raise ctypes.WinError(error)
    logger.info(f"已向 Windows 要求{what}（{reason}）")

    def withdraw() -> None:
        cleared = kernel32.PowerClearRequest(handle, request_type)
        error = ctypes.get_last_error()
        # 清不掉也照樣關掉 handle：要求跟著 handle 消失
        kernel32.CloseHandle(handle)
        if not cleared:
            raise ctypes.WinError(error)
        logger.info(f"已撤銷{what}的要求（{reason}）")

    return withdraw


class _Windows:
    """:class:`SystemPower` 接到 Windows：兩種電源要求，電源狀態讀 :mod:`app.utils.power_status`。"""

    def stay_awake(self, reason: str) -> Withdraw:
        return system_stay_awake(reason)

    def keep_display_on(self, reason: str) -> Withdraw:
        return system_keep_display_on(reason)

    def modern_standby(self) -> bool:
        return power_status.modern_standby()

    def on_battery(self) -> bool:
        return power_status.on_battery()


WINDOWS: SystemPower = _Windows()
"""正式的系統電源：Windows；不是 Windows 時什麼都不做。"""


class KeepAwake:
    """還有持有沒放開，就向系統要求不要自動睡眠；最後一個放開之後，過了寬限時間才撤銷，寬限時間內又有
    持有就繼續原本的要求。

    新式待命的電腦在要求期間定期看電源狀態，用電池時連螢幕也要求亮著；寬限時間結束時一起撤銷，停掉檢查。
    系統不接受不要睡眠的要求時，也不要求螢幕。"""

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
        # 正在計時的寬限時間與取消它的函式；計時器只撤銷自己那一段
        self._grace_period: Optional[object] = None
        self._cancel_grace: Callable[[], None] = _withdraw_nothing

    def hold(self) -> Callable[[], None]:
        """持有一次，回傳放開的函式；每次持有放開一次。"""
        with self._lock:
            self._holds += 1
            if self._grace_period is not None:
                # 寬限時間內又有持有：繼續原本的要求。計時器可能已經在呼叫的路上，取消不了，它認不得
                # 自己那一段就不撤銷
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
            # 停掉檢查之前就在等鎖的那一次：已經撤銷了，不再要求
            if self._withdraw is not None:
                self._check_battery()

    def _check_battery(self) -> None:
        on_battery = self._power.on_battery()
        if on_battery and self._withdraw_display is None and not self._display_refused:
            try:
                self._withdraw_display = self._power.keep_display_on(REASON)
            except Exception as e:
                # 這段持有期間不再要求：每次檢查都重試只會一直寫同樣的 log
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
    """這個行程持有一次，回傳放開的函式；每次持有放開一次。

    每個行程一個 :class:`KeepAwake`，第一次用時建立，接到 Windows（:data:`WINDOWS`）。
    """
    global _current
    with _current_lock:
        if _current is None:
            _current = KeepAwake(WINDOWS)
        keep_awake = _current
    return keep_awake.hold()


def use(keep_awake: Optional[KeepAwake]) -> Optional[KeepAwake]:
    """換上指定的 :class:`KeepAwake`（測試用；None 代表下次持有時重新建立），回傳原本的。"""
    global _current
    with _current_lock:
        previous, _current = _current, keep_awake
    return previous
