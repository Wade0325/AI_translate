"""本機有任務在跑時，不讓電腦自動睡眠（#411、#402 Q10）。

筆電常見閒置 15～30 分鐘就睡眠，睡了轉錄就停住，等喚醒才繼續；用 CPU 轉 1 小時的錄音要 1.5～2 小時。
:class:`KeepAwake` 計算還沒放開的持有：從第一個持有開始向系統要求不要自動睡眠，最後一個放開時撤銷。
系統不接受要求時只記 log，轉錄照樣進行。向系統要求的方法見 :func:`system_stay_awake`。
"""

from __future__ import annotations

import sys
import threading
from typing import Callable, Optional

from app.utils.logger import setup_logger

logger = setup_logger(__name__)

Withdraw = Callable[[], None]
"""撤銷一次向系統提出的要求。"""

StayAwake = Callable[[str], Withdraw]
"""向系統要求不要自動睡眠，參數是給使用者看的原因；回傳撤銷這次要求的函式。不接受時拋出例外。"""

REASON = "Mimiji：本機轉錄進行中"
"""向系統提出要求時寫的原因：使用者在 ``powercfg /requests`` 看到這一行，認得出是這個 app。"""


def _withdraw_nothing() -> None:
    pass


def system_stay_awake(reason: str) -> Withdraw:
    """向 Windows 要求不要自動睡眠，回傳撤銷的函式；不是 Windows 時什麼都不做（例如 Docker 模式的容器）。

    用電源要求（``PowerCreateRequest``＋``PowerSetRequest`` 的 ``PowerRequestSystemRequired``）：要求綁在
    handle 上，哪個執行緒撤銷都可以，``powercfg /requests`` 列出 ``reason``；行程結束時系統關掉 handle，
    要求跟著消失。不用 ``SetThreadExecutionState``：它綁在呼叫的執行緒上，執行緒結束就失效，而持有與放開
    常在不同的執行緒（派送在 API 的執行緒，結束在本機佇列的執行緒）。

    只要求系統、不要求螢幕：螢幕照樣會關。使用者自己讓電腦睡眠（闔上螢幕、按電源鍵、從開始功能表選睡眠）
    時，Windows 結束電源要求，照樣會睡。Modern Standby 的筆電用電池時，Windows 在自動睡眠的時間到了之後
    5 分鐘結束要求。

    Raises:
        OSError: Windows 不接受要求。
    """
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

    system_required = 1  # PowerRequestSystemRequired
    text = ctypes.create_unicode_buffer(reason)
    context = ReasonContext(Version=0, Flags=0x1)  # POWER_REQUEST_CONTEXT_VERSION、_SIMPLE_STRING
    context.Reason.SimpleReasonString = ctypes.cast(text, wintypes.LPWSTR)
    handle = kernel32.PowerCreateRequest(ctypes.byref(context))
    if not handle or handle == wintypes.HANDLE(-1).value:  # INVALID_HANDLE_VALUE
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel32.PowerSetRequest(handle, system_required):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(handle)
        raise ctypes.WinError(error)
    logger.info(f"已向 Windows 要求不要自動睡眠（{reason}）")

    def withdraw() -> None:
        cleared = kernel32.PowerClearRequest(handle, system_required)
        error = ctypes.get_last_error()
        # 清不掉也照樣關掉 handle：要求跟著 handle 消失
        kernel32.CloseHandle(handle)
        if not cleared:
            raise ctypes.WinError(error)
        logger.info(f"已撤銷不要自動睡眠的要求（{reason}）")

    return withdraw


class KeepAwake:
    """還有持有沒放開，就向系統要求不要自動睡眠。"""

    def __init__(self, stay_awake: StayAwake):
        self._stay_awake = stay_awake
        self._lock = threading.Lock()
        self._holds = 0
        self._withdraw: Optional[Withdraw] = None

    def hold(self) -> Callable[[], None]:
        """持有一次，回傳放開的函式；每次持有放開一次。"""
        with self._lock:
            if self._holds == 0:
                self._request()
            self._holds += 1
        return self._release

    def _request(self) -> None:
        try:
            self._withdraw = self._stay_awake(REASON)
        except Exception as e:
            logger.warning(f"無法要求系統不要自動睡眠，轉錄途中電腦可能會自動睡眠: {e}")

    def _release(self) -> None:
        with self._lock:
            self._holds -= 1
            if self._holds == 0 and self._withdraw is not None:
                withdraw, self._withdraw = self._withdraw, None
                try:
                    withdraw()
                except Exception as e:
                    logger.warning(f"無法撤銷不要自動睡眠的要求，電腦可能要等關閉 app 之後才會自動睡眠: {e}")
