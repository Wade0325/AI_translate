"""每個任務與批次最近的一則狀態廣播，記在 API 行程的記憶體裡（#428，規格 #422 的決定 29）。

狀態文字、進度與提示只在狀態廣播裡，任務紀錄沒有。兩種執行模式的廣播都經過 :mod:`app.websocket.manager` 的監聽，
在那裡記下來，問現在的狀況時（:mod:`app.api.tasks`）才給得出和 WebSocket 收到的一樣的文字。API 重新啟動之後是空的，
直到任務報下一則進度。
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Optional

from app.core.task_status import TaskStatus

_ONGOING = (TaskStatus.PROCESSING, TaskStatus.BATCH_SUBMITTED)


class LatestStatuses:
    """任務與批次最近的一則狀態廣播；結束的宣告（完成時帶著轉錄結果）不留，收到就清掉那一個。

    任務以任務 id 為鍵。批次層級的廣播沒有 ``file_uid``，它的 ``task_uuid`` 是那次執行的代號，不是任務，所以以批次 id 為鍵。

    最多記 :attr:`LIMIT` 個，超過時丟掉最久沒有消息的：沒有宣告結束就停了的任務（例如紀錄已經刪掉的）不會一直佔著。
    event loop 寫、執行緒讀，所以上鎖。
    """

    LIMIT = 1024

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest: OrderedDict[str, dict] = OrderedDict()

    def remember(self, message: dict) -> None:
        key = message.get("task_uuid") if message.get("file_uid") else message.get("batch_id")
        if not key:
            return
        with self._lock:
            self._latest.pop(key, None)
            if message.get("status_code") in _ONGOING:
                self._latest[key] = message
            while len(self._latest) > self.LIMIT:
                self._latest.popitem(last=False)

    def of(self, key: str) -> Optional[dict]:
        """這個任務（或批次）最近的一則；沒有消息或已經宣告結束時是 None。"""
        with self._lock:
            return self._latest.get(key)
