"""假的系統電源與計時器（#411）：本機有任務在跑時，app 向系統要求不要自動睡眠（Windows 的電源要求），
最後一個任務結束之後過了寬限時間才撤銷。新式待命的筆電用電池時，連螢幕也要求亮著（#402 Q29）。

測試把這些作業系統的邊界換成這個假的（實作 :class:`app.runtime.keep_awake.SystemPower`）：記下每一次要求與
撤銷，假裝這台電腦是不是新式待命、是不是在用電池。寬限時間由測試明確結束（:meth:`FakeSystemPower.end_grace`），
定期看一次電源狀態的檢查也由測試讓它跑（:meth:`FakeSystemPower.check_power`），不真的等。

每個測試的行程都接上它（tests/conftest.py 的 ``system_power``），測試不會真的向 Windows 提出電源要求。
"""

from __future__ import annotations

import threading
import time
from typing import Callable, List, Optional

from tests.support.waiting import TIMEOUT


class ManualTimers:
    """取消不了、由測試呼叫的計時器（:class:`app.runtime.keep_awake.KeepAwake` 的 ``later``）：依序記下排定的函式。

    寬限時間的計時器在別的執行緒呼叫：新的任務開始、取消計時器時，它可能已經在呼叫的路上（``threading.Timer.cancel``
    擋不住），所以這裡取消什麼都不做，由測試決定什麼時候呼叫哪一個。也用來在測試結束前把排定的撤銷做完。
    """

    def __init__(self) -> None:
        self.started: List[Callable[[], None]] = []
        """依序排定的函式。"""

    def later(self, seconds: float, fn: Callable[[], None]) -> Callable[[], None]:
        self.started.append(fn)
        return lambda: None


class _Timer:
    def __init__(self, fn: Callable[[], None]):
        self.fn = fn
        self.cancelled = False


class FakeSystemPower:
    def __init__(self) -> None:
        self.reasons: List[str] = []
        """依序收到的每一次要求寫的原因（``powercfg /requests`` 列出的那一行）。"""
        self.withdrawn = 0
        """撤銷過幾次（撤銷失敗的也算）。"""
        self.failure: Optional[OSError] = None
        """設定後，要求時改拋它：模擬 Windows 不接受電源要求（例如 PowerCreateRequest 失敗）。"""
        self.withdraw_failure: Optional[OSError] = None
        """設定後，撤銷時改拋它：模擬撤銷失敗（例如 PowerClearRequest 失敗）。"""
        self.display_reasons: List[str] = []
        """依序收到的每一次要求螢幕保持亮著寫的原因。"""
        self.display_withdrawn = 0
        """撤銷過幾次螢幕的要求（撤銷失敗的也算）。"""
        self.display_failure: Optional[OSError] = None
        """設定後，要求螢幕保持亮著時改拋它：模擬 Windows 不接受螢幕的要求。"""
        self.display_withdraw_failure: Optional[OSError] = None
        """設定後，撤銷螢幕的要求時改拋它。"""
        self.uses_modern_standby = False
        """這台電腦用新式待命（Modern Standby）；預設不是，和維護者的桌機一樣。"""
        self.uses_battery = False
        """這台電腦現在正在用電池；預設接著電源。"""
        self._timers: List[_Timer] = []
        self._checks: List[_Timer] = []
        self._lock = threading.Lock()

    @property
    def awake(self) -> bool:
        """現在有沒有在要求系統不要自動睡眠（有還沒撤銷的要求）。"""
        with self._lock:
            return len(self.reasons) > self.withdrawn

    @property
    def display_on(self) -> bool:
        """現在有沒有在要求螢幕保持亮著（有還沒撤銷的要求）。"""
        with self._lock:
            return len(self.display_reasons) > self.display_withdrawn

    @property
    def checking(self) -> bool:
        """現在有沒有在定期看電源狀態（有還沒停掉的 :meth:`every`）。"""
        with self._lock:
            return any(not check.cancelled for check in self._checks)

    def stay_awake(self, reason: str) -> Callable[[], None]:
        """向系統要求不要自動睡眠，回傳撤銷的函式；和 :func:`app.runtime.keep_awake.system_stay_awake` 相同。"""
        if self.failure is not None:
            raise self.failure
        with self._lock:
            self.reasons.append(reason)

        def withdraw() -> None:
            with self._lock:
                self.withdrawn += 1
            if self.withdraw_failure is not None:
                raise self.withdraw_failure

        return withdraw

    def keep_display_on(self, reason: str) -> Callable[[], None]:
        """向系統要求螢幕保持亮著，回傳撤銷的函式。"""
        if self.display_failure is not None:
            raise self.display_failure
        with self._lock:
            self.display_reasons.append(reason)

        def withdraw() -> None:
            with self._lock:
                self.display_withdrawn += 1
            if self.display_withdraw_failure is not None:
                raise self.display_withdraw_failure

        return withdraw

    def modern_standby(self) -> bool:
        return self.uses_modern_standby

    def on_battery(self) -> bool:
        return self.uses_battery

    def every(self, seconds: float, fn: Callable[[], None]) -> Callable[[], None]:
        """定期檢查：記下來，等測試讓檢查的時間到（:meth:`check_power`）才呼叫；回傳停止的函式。"""
        check = _Timer(fn)
        with self._lock:
            self._checks.append(check)

        def stop() -> None:
            with self._lock:
                check.cancelled = True

        return stop

    def check_power(self) -> None:
        """定期檢查的時間到了：呼叫每個還沒停掉的檢查一次。沒有在檢查時失敗。"""
        with self._lock:
            due = [check for check in self._checks if not check.cancelled]
        assert due, "沒有在定期看電源狀態"
        for check in due:
            check.fn()

    def later(self, seconds: float, fn: Callable[[], None]) -> Callable[[], None]:
        """計時器：記下來，等測試結束寬限時間（:meth:`end_grace`）才呼叫；回傳取消的函式。"""
        timer = _Timer(fn)
        with self._lock:
            self._timers.append(timer)

        def cancel() -> None:
            with self._lock:
                timer.cancelled = True

        return cancel

    def end_grace(self) -> None:
        """寬限時間過了：等到寬限時間開始計時，呼叫還沒取消的計時器。

        任務在結束的廣播送出之後才放開要求、開始計時，所以先等它開始（逾時就失敗）。
        """
        deadline = time.monotonic() + TIMEOUT
        while True:
            with self._lock:
                due = [timer for timer in self._timers if not timer.cancelled]
                if due:
                    self._timers.clear()
                    break
            assert time.monotonic() < deadline, "寬限時間一直沒有開始計時"
            time.sleep(0.02)
        for timer in due:
            timer.fn()
