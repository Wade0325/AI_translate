from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Optional

from app.utils.logger import setup_logger

logger = setup_logger(__name__)

PENDING = "PENDING"
STARTED = "STARTED"
SUCCESS = "SUCCESS"
FAILURE = "FAILURE"
REVOKED = "REVOKED"

_ACTIVE_STATES = (PENDING, STARTED)

Abandoned = Callable[[bool], None]


@dataclass
class _TaskEntry:
    state: str = PENDING
    future: Optional[Future] = None
    on_abandoned: Optional[Abandoned] = None


class LocalExecutor:
    def __init__(self, default_concurrency: int = 4):
        self._pools = {
            "local_asr": ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="local-asr"),
            "celery": ThreadPoolExecutor(
                max_workers=default_concurrency, thread_name_prefix="task"),
        }
        self._registry: dict[str, _TaskEntry] = {}
        self._lock = threading.Lock()

    def submit(
        self,
        fn: Callable,
        args: tuple = (),
        *,
        task_id: str,
        queue: str = "celery",
        on_abandoned: Optional[Abandoned] = None,
    ) -> str:
        pool = self._pools.get(queue) or self._pools["celery"]
        entry = _TaskEntry(on_abandoned=on_abandoned)
        with self._lock:
            self._registry[task_id] = entry

        def _run():
            with self._lock:
                entry.state = STARTED
            try:
                result = fn(*args)
            except BaseException:
                entry.state = FAILURE
                raise
            entry.state = SUCCESS
            return result

        entry.future = pool.submit(_run)
        return task_id

    def revoke(self, task_id: str) -> None:
        with self._lock:
            entry = self._registry.get(task_id)
            if entry is None or entry.state != PENDING:
                return
            entry.state = REVOKED
            abandoned = entry.future is not None and entry.future.cancel()
        if abandoned:
            self._abandon(task_id, entry, revoked=True)

    def is_alive(self, task_id: str) -> bool:
        entry = self._registry.get(task_id)
        return entry is not None and entry.state in _ACTIVE_STATES

    def state(self, task_id: str) -> Optional[str]:
        entry = self._registry.get(task_id)
        return entry.state if entry else None

    def shutdown(self, wait: bool = False) -> None:
        for pool in self._pools.values():
            pool.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            abandoned = [(task_id, entry) for task_id, entry in self._registry.items()
                         if entry.state == PENDING and entry.future is not None
                         and entry.future.cancelled()]
            for _, entry in abandoned:
                entry.state = REVOKED
        for task_id, entry in abandoned:
            self._abandon(task_id, entry, revoked=False)
        if wait:
            for pool in self._pools.values():
                pool.shutdown(wait=True)

    @staticmethod
    def _abandon(task_id: str, entry: _TaskEntry, *, revoked: bool) -> None:
        if entry.on_abandoned is None:
            return
        try:
            entry.on_abandoned(revoked)
        except Exception as e:
            logger.error(f"任務 {task_id} 沒有開始，收尾時失敗: {e}")
