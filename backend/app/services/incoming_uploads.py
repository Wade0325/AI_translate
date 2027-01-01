"""還在傳過來的檔案。轉錄頁收到上傳的回應之後，才另外送出任務，所以剛收完、還沒有任務的也算。"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Dict, Iterator, Set, Tuple

from app.services import audio_store

SUBMITTED_WITHIN = timedelta(seconds=60)

_lock = threading.Lock()
_receiving = 0
_received: Dict[str, datetime] = {}


@contextmanager
def receiving() -> Iterator[None]:
    global _receiving
    with _lock:
        _receiving += 1
    try:
        yield
    finally:
        with _lock:
            _receiving -= 1


def received(filename: str) -> None:
    global _received
    now = datetime.now()
    with _lock:
        _received = {**_recent(now), filename: now}


def incoming(now: datetime) -> Tuple[bool, Set[str]]:
    """有沒有正在收的，和剛收完、檔案還在的檔名。"""
    with _lock:
        receiving, recent = _receiving > 0, _recent(now)
    return receiving, recent.keys() & audio_store.temporary_files() if recent else set()


def _recent(now: datetime) -> Dict[str, datetime]:
    return {filename: at for filename, at in _received.items() if now - at < SUBMITTED_WITHIN}
