from __future__ import annotations

import asyncio
import json
import threading
import uuid
from typing import AsyncIterator, Optional

from app.runtime.executor import LocalExecutor
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


class InProcessRunMode:
    def __init__(self, concurrency: int = 4):
        self._executor = LocalExecutor(concurrency)
        self._lock = threading.Lock()
        self._cancel_flags: set[str] = set()
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []

    def submit_transcription(self, task_id: str, task_params_dict: dict, queue: str) -> None:
        from app.tasks.transcribe_core import abandon_transcription, run_transcription

        def abandoned(revoked: bool) -> None:
            abandon_transcription(task_params_dict, task_id, cancelled=revoked)

        self._executor.submit(
            run_transcription,
            args=(task_params_dict, task_id),
            task_id=task_id,
            queue=queue,
            on_abandoned=abandoned,
        )

    def submit_batch(self, task_params_dict: dict) -> str:
        from app.tasks.batch_core import abandon_batch, run_batch

        task_id = str(uuid.uuid4())

        def abandoned(revoked: bool) -> None:
            abandon_batch(task_params_dict)

        self._executor.submit(
            run_batch,
            args=(task_params_dict, task_id),
            task_id=task_id,
            on_abandoned=abandoned,
        )
        return task_id

    def submit_recover(self, batch_id: str, api_key: str) -> str:
        from app.tasks.batch_core import run_recover

        task_id = str(uuid.uuid4())
        self._executor.submit(
            run_recover, args=(batch_id, api_key), task_id=task_id)
        return task_id

    def submit_minutes(self, minutes_id: str) -> None:
        from app.meetings import organizer
        from app.provider.base import LOCAL_QUEUE

        self._executor.submit(organizer.organize, args=(minutes_id,), task_id=minutes_id, queue=LOCAL_QUEUE,
                              on_abandoned=lambda _revoked: organizer.abandon(minutes_id))

    def revoke(self, task_id: str, terminate: bool = False) -> None:
        self._executor.revoke(task_id)

    def is_alive(self, task_id: str) -> Optional[bool]:
        if not task_id:
            return None
        return self._executor.is_alive(task_id)

    def publish(self, message: dict) -> None:
        payload = json.loads(json.dumps(message, default=str, ensure_ascii=False))
        with self._lock:
            subscribers = list(self._subscribers)
        if not subscribers:
            logger.warning("沒有狀態訂閱者，狀態訊息被丟棄")
            return
        for loop, queue in subscribers:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, payload)
            except RuntimeError:
                logger.warning("event loop 已關閉，狀態訊息未送出")

    async def subscribe(self) -> AsyncIterator[dict]:
        queue: asyncio.Queue = asyncio.Queue()
        subscriber = (asyncio.get_running_loop(), queue)
        with self._lock:
            self._subscribers.append(subscriber)
        logger.info("已訂閱行程內狀態 bus。")
        try:
            while True:
                yield await queue.get()
        finally:
            with self._lock:
                self._subscribers.remove(subscriber)

    def request_cancel(self, task_id: str) -> None:
        with self._lock:
            self._cancel_flags.add(task_id)

    def is_cancel_requested(self, task_id: str) -> bool:
        with self._lock:
            return task_id in self._cancel_flags

    def clear_cancel(self, task_id: str) -> None:
        with self._lock:
            self._cancel_flags.discard(task_id)

    def close(self, wait: bool = False) -> None:
        self._executor.shutdown(wait=wait)
