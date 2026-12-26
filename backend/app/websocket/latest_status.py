from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Optional

from app.core.task_status import TaskStatus

_ONGOING = (TaskStatus.PROCESSING, TaskStatus.BATCH_SUBMITTED)


class LatestStatuses:
    LIMIT = 1024

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest: OrderedDict[str, dict] = OrderedDict()

    def remember(self, message: dict) -> None:
        batch_id = message.get("batch_id")
        ongoing = message.get("status_code") in _ONGOING
        if batch_id and message.get("file_uid") and not ongoing:
            return
        key = batch_id or message.get("task_uuid")
        if not key:
            return
        with self._lock:
            self._latest.pop(key, None)
            if ongoing:
                self._latest[key] = message
            while len(self._latest) > self.LIMIT:
                self._latest.popitem(last=False)

    def of(self, key: str) -> Optional[dict]:
        with self._lock:
            return self._latest.get(key)
