from __future__ import annotations

import json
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
    previous = run_mode.use(_Altered(run_mode.get(), methods))
    try:
        yield
    finally:
        run_mode.use(previous)


def recording(mode: Any) -> Any:
    """mode 廣播的每一則照送，也照先後留在 ``mode.broadcasts``，內容是收到的那一邊看到的 JSON。"""
    publish, mode.broadcasts = mode.publish, []

    def publish_and_keep(message: dict) -> None:
        mode.broadcasts.append(json.loads(json.dumps(message, default=str)))
        publish(message)

    mode.publish = publish_and_keep
    return mode


def unreachable(*_args, **_kwargs):
    raise ConnectionError("Redis 連不上：redis://:secret-password@localhost:6379")
