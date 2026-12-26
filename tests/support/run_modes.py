"""執行模式的小改裝：測試裡換掉執行模式的幾個方法，模擬 Redis 連不上、撤銷送不到這類情形。"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Iterator

from app.runtime import run_mode


class _Altered:
    def __init__(self, inner: Any, methods: dict[str, Callable]):
        self._inner = inner
        self._methods = methods

    def __getattr__(self, name: str) -> Any:
        return self._methods.get(name) or getattr(self._inner, name)


@contextmanager
def run_mode_with(**methods: Callable) -> Iterator[None]:
    """這段期間執行模式的這幾個方法換成給的，其餘照轉；結束時換回。"""
    previous = run_mode.use(_Altered(run_mode.get(), methods))
    try:
        yield
    finally:
        run_mode.use(previous)


def unreachable(*_args, **_kwargs):
    """連不上：Docker 模式的 Redis 斷線時，每個方法都像這樣出錯。文字帶著不該讓使用者看到的連線字串。"""
    raise ConnectionError("Redis 連不上：redis://:secret-password@localhost:6379")
