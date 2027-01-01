from __future__ import annotations

import threading
from typing import Callable, List, Optional, Sequence, Union

from app.core.error_codes import ErrorCode, TaskFailedError
from app.language_model import (
    Format, LanguageModelCancelled, LanguageModelNotOpen, Message, Reply)

FAKE_LANGUAGE_MODEL = "fake-language-model"


class Breaks:
    pass


BREAKS = Breaks()

Step = Union[str, Breaks]


class FakeLanguageModel:
    def __init__(self, script: Sequence[Step] = ()):
        self.script: List[Step] = list(script)
        self.loaded = False
        self.loads = 0
        self.releases = 0
        self.looked = 0
        self.dropped = 0
        self.asked: List[List[Message]] = []
        self.hold: Optional[threading.Event] = None
        self.waiting = threading.Event()
        self.release_error: Optional[Exception] = None
        self._opened = True

    @property
    def opened(self) -> bool:
        return self._opened

    @opened.setter
    def opened(self, opened: bool) -> None:
        self._opened = opened
        if not opened:
            self.loaded = False

    def hang(self) -> None:
        self.hold = threading.Event()

    def ask(self, messages: Sequence[Message], reply_format: type[Format], *,
            cancelled: Callable[[], bool]) -> Reply[Format]:
        if cancelled():
            raise LanguageModelCancelled()
        if not self.opened:
            raise LanguageModelNotOpen()
        self.asked.append(list(messages))
        if not self.loaded:
            self.loaded = True
            self.loads += 1
        for _ in range(2):
            if not self._wait(cancelled):
                self.dropped += 1
                raise LanguageModelCancelled()
            if not self.opened:
                raise _broken()
            assert self.script, "假的語言模型：劇本用完了"
            step = self.script.pop(0)
            if isinstance(step, Breaks):
                raise _broken()
            try:
                return Reply(reply_format.model_validate_json(step), step, FAKE_LANGUAGE_MODEL)
            except Exception:
                continue
        raise TaskFailedError(ErrorCode.LANGUAGE_MODEL_BAD_ANSWER, "重問一次，格式還是不對")

    def is_open(self) -> bool:
        self.looked += 1
        return self.opened

    def release(self, *, cancelled: Callable[[], bool]) -> None:
        self.releases += 1
        if not self._wait(cancelled) or not self.opened:
            return
        if self.release_error is not None:
            raise self.release_error
        self.loaded = False

    def _wait(self, cancelled: Callable[[], bool]) -> bool:
        if self.hold is None:
            return not cancelled()
        self.waiting.set()
        while self.opened and not self.hold.wait(0.02):
            if cancelled():
                return False
        return True


def _broken() -> TaskFailedError:
    return TaskFailedError(ErrorCode.LANGUAGE_MODEL_FAILED, "連線中斷")
