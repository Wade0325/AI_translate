"""假的系統電源要求（#411）：本機有任務在跑時，app 向系統要求不要自動睡眠（Windows 的電源要求）。測試把這個
作業系統的邊界換成這個假的，記下每一次要求與撤銷。

行程內執行模式都接上它（tests/conftest.py 的 ``system_power``），測試不會真的向 Windows 提出電源要求。
"""

from __future__ import annotations

import threading
from typing import Callable, List, Optional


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
        self._lock = threading.Lock()

    @property
    def awake(self) -> bool:
        """現在有沒有在要求系統不要自動睡眠（有還沒撤銷的要求）。"""
        with self._lock:
            return len(self.reasons) > self.withdrawn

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
