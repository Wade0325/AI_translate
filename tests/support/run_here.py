"""換掉 :func:`app.transcription.local.model_process.run`：跑模型的工作在同一個行程裡執行（#408）。

測轉錄流程用 CPU 時怎麼用跑模型的行程：每個模型各跑一次、什麼時候說模型載入完了、行程失敗或被結束時流程怎麼收。
子行程本身（spawn、取消、結束代碼、不留下行程）在 tests/integration/test_model_process.py 測。

工作、參數與結果照樣 pickle 一次：真的跑時它們要跨行程，pickle 不了的（例如不是模組最上層的函式）在這裡就失敗。
"""

from __future__ import annotations

import pickle
from typing import Any, Callable

from app.provider.base import ProgressAndCancel


class _Child:
    def __init__(self, progress: ProgressAndCancel, loaded: Callable[[], None]):
        self.progress = progress
        self.loaded = loaded


class RunHere:
    """``names`` 是每次跑的名稱（例如「MOSS」），照順序；``on_loaded(name)`` 在工作呼叫 ``child.loaded()`` 時呼叫。
    ``instead`` 給了某個名稱時，那次不跑工作，改呼叫 ``instead[name](job)``（模擬行程失敗、被結束）。"""

    def __init__(self, on_loaded: Callable[[str], None] | None = None,
                 instead: dict[str, Callable[[Any], Any]] | None = None):
        self.names: list[str] = []
        self._on_loaded = on_loaded or (lambda name: None)
        self._instead = instead or {}

    def __call__(self, work: Callable[[Any, Any], Any], job: Any, progress: ProgressAndCancel, *, name: str) -> Any:
        self.names.append(name)
        work, job = pickle.loads(pickle.dumps((work, job)))
        if name in self._instead:
            return self._instead[name](job)
        result = work(job, _Child(progress, lambda: self._on_loaded(name)))
        return pickle.loads(pickle.dumps(result))
