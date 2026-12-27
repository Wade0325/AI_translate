"""worker 被強制結束時，Celery 還是說任務在執行，所以轉錄時每分鐘更新一次檔案，停了就是 worker 不在了。

不記在 Redis 或資料庫：它們停著的時候，主機上的 GPU worker 照樣在轉。
"""

import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Iterator, Set

from app.core.config import get_settings
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

INTERVAL_SECONDS = 60.0
STOPPED_AFTER_SECONDS = 600.0

_SUFFIX = ".heartbeat"


@contextmanager
def kept(upload: str) -> Iterator[None]:
    file = get_settings().temp_uploads_path / f"{Path(upload).name}{_SUFFIX}"
    ended = threading.Event()
    _beat(file)
    thread = threading.Thread(target=_keep_beating, args=(file, ended), daemon=True)
    thread.start()
    try:
        yield
    finally:
        ended.set()
        thread.join()
        with suppress(OSError):
            file.unlink()


def uploads_being_transcribed() -> Set[str]:
    return {file.stem for file in get_settings().temp_uploads_path.glob(f"*{_SUFFIX}") if _is_beating(file)}


def _keep_beating(file: Path, ended: threading.Event) -> None:
    while not ended.wait(INTERVAL_SECONDS):
        _beat(file)


def _beat(file: Path) -> None:
    try:
        file.touch()
    except OSError as e:
        logger.warning(f"心跳寫不進去 ({file.name}): {e}")


def _is_beating(file: Path) -> bool:
    try:
        return time.time() - file.stat().st_mtime < STOPPED_AFTER_SECONDS
    except FileNotFoundError:
        return False
