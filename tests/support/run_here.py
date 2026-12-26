from __future__ import annotations

import pickle
from typing import Any, Callable

from app.provider.base import ProgressAndCancel


class _Child:
    def __init__(self, progress: ProgressAndCancel, loaded: Callable[[], None]):
        self.progress = progress
        self.loaded = loaded


class RunHere:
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
