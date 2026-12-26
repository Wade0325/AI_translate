from __future__ import annotations

import threading
import time
from typing import Callable, List, Optional

from tests.support.waiting import TIMEOUT


class ManualTimers:
    """寬限時間的計時器在別的執行緒呼叫：新的任務開始、取消計時器時，它可能已經在呼叫的路上
    （``threading.Timer.cancel`` 擋不住），所以這裡取消什麼都不做
    """

    def __init__(self) -> None:
        self.started: List[Callable[[], None]] = []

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
        self.withdrawn = 0
        self.failure: Optional[OSError] = None
        self.withdraw_failure: Optional[OSError] = None
        self.display_reasons: List[str] = []
        self.display_withdrawn = 0
        self.display_failure: Optional[OSError] = None
        self.display_withdraw_failure: Optional[OSError] = None
        self.uses_modern_standby = False
        self.uses_battery = False
        self._timers: List[_Timer] = []
        self._checks: List[_Timer] = []
        self._lock = threading.Lock()

    @property
    def awake(self) -> bool:
        with self._lock:
            return len(self.reasons) > self.withdrawn

    @property
    def display_on(self) -> bool:
        with self._lock:
            return len(self.display_reasons) > self.display_withdrawn

    @property
    def checking(self) -> bool:
        with self._lock:
            return any(not check.cancelled for check in self._checks)

    def stay_awake(self, reason: str) -> Callable[[], None]:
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
        check = _Timer(fn)
        with self._lock:
            self._checks.append(check)

        def stop() -> None:
            with self._lock:
                check.cancelled = True

        return stop

    def check_power(self) -> None:
        with self._lock:
            due = [check for check in self._checks if not check.cancelled]
        assert due, "沒有在定期看電源狀態"
        for check in due:
            check.fn()

    def later(self, seconds: float, fn: Callable[[], None]) -> Callable[[], None]:
        timer = _Timer(fn)
        with self._lock:
            self._timers.append(timer)

        def cancel() -> None:
            with self._lock:
                timer.cancelled = True

        return cancel

    def end_grace(self) -> None:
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
