from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from app.runtime import run_mode
from tests.support.waiting import TIMEOUT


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


@contextmanager
def dispatch_held() -> Iterator[tuple[threading.Event, threading.Event]]:
    reached, release = threading.Event(), threading.Event()
    submit = run_mode.get().submit_transcription

    def hold(*message) -> None:
        reached.set()
        release.wait(TIMEOUT)
        submit(*message)

    with run_mode_with(submit_transcription=hold):
        try:
            yield reached, release
        finally:
            release.set()


def recording_broadcasts(mode: Any) -> Any:
    publish, lock, sent = mode.publish, threading.Lock(), []

    def publish_and_keep(message: dict) -> None:
        with lock:  # 別處已經看得到的那一則，來這裡查時也要查得到
            publish(message)
            sent.append(json.loads(json.dumps(message, default=str)))

    def broadcasts() -> list[dict]:
        with lock:
            return list(sent)

    mode.publish, mode.broadcasts = publish_and_keep, broadcasts
    return mode


def unreachable(*_args, **_kwargs):
    raise ConnectionError("Redis 連不上：redis://:secret-password@localhost:6379")
