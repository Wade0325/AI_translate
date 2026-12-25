"""假的語言模型：照劇本回答，讓測試只把語言模型換掉、其他都走真的（#442）。

用 conftest 的 ``fake_language_model`` 換上。它和 Strata 轉接器在每種情形的結果相同，見
tests/unit/test_language_model_contract.py。
"""

from __future__ import annotations

import threading
from typing import Callable, List, Optional, Sequence, Union

from app.core.error_codes import ErrorCode, TaskFailedError
from app.language_model import (
    A, Answer, LanguageModelCancelled, LanguageModelNotOpen, Message)

FAKE_LANGUAGE_MODEL = "fake-language-model"
"""回報的模型名稱。"""


class Breaks:
    """劇本的這一步答到一半斷線。"""


BREAKS = Breaks()

Step = Union[str, Breaks]
"""劇本的一步：語言模型寫的內容（要的格式的 JSON；別的就是格式不對），或答到一半斷線。"""


class FakeLanguageModel:
    def __init__(self, script: Sequence[Step] = ()):
        self.script: List[Step] = list(script)
        # 使用者打開它了沒有；測試隨時可以改
        self.opened = True
        # 模型在不在顯示卡上，以及載入過幾次、被請過幾次讓出
        self.loaded = False
        self.loads = 0
        self.releases = 0
        # 每次提問收到的訊息；重問算同一次
        self.asked: List[List[Message]] = []
        # 設定後，提問與讓出都停在這裡，直到它被 set 或使用者取消。停下來時 waiting 會 set
        self.hold: Optional[threading.Event] = None
        self.waiting = threading.Event()
        # 請它讓出時拋這個例外，模型留在顯示卡上：例如 LanguageModelNotReleased
        self.release_error: Optional[Exception] = None

    def hang(self) -> None:
        """之後的提問與讓出都沒有回應，直到使用者取消。"""
        self.hold = threading.Event()

    # ── LanguageModel ────────────────────────────────────────────
    def ask(self, messages: Sequence[Message], answer_type: type[A], *,
            cancelled: Callable[[], bool]) -> Answer[A]:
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
                raise LanguageModelCancelled()
            assert self.script, "假的語言模型：劇本用完了"
            step = self.script.pop(0)
            if isinstance(step, Breaks):
                raise TaskFailedError(ErrorCode.LANGUAGE_MODEL_FAILED, "連線中斷")
            try:
                return Answer(answer_type.model_validate_json(step), step, FAKE_LANGUAGE_MODEL)
            except Exception:
                continue
        raise TaskFailedError(ErrorCode.LANGUAGE_MODEL_BAD_ANSWER, "重問一次，格式還是不對")

    def is_open(self) -> bool:
        return self.opened

    def release(self, *, cancelled: Callable[[], bool]) -> None:
        self.releases += 1
        if not self._wait(cancelled) or not self.opened:
            return
        if self.release_error is not None:
            raise self.release_error
        self.loaded = False

    def _wait(self, cancelled: Callable[[], bool]) -> bool:
        """停在 hold；使用者取消時是 False。"""
        if self.hold is None:
            return not cancelled()
        self.waiting.set()
        while not self.hold.wait(0.02):
            if cancelled():
                return False
        return True
