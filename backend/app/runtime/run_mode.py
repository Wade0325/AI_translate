from __future__ import annotations

import threading
from typing import TYPE_CHECKING, AsyncIterator, Optional, Protocol

from app.core.task_status import TaskStatus
from app.utils.logger import setup_logger

if TYPE_CHECKING:
    from app.core.config import Settings

logger = setup_logger(__name__)


class RunMode(Protocol):
    def submit_transcription(self, task_id: str, task_params_dict: dict, queue: str) -> None:
        ...

    def submit_batch(self, task_params_dict: dict) -> str:
        ...

    def submit_recover(self, batch_id: str, api_key: str) -> str:
        ...

    def submit_minutes(self, minutes_id: str) -> None:
        ...

    def revoke(self, task_id: str, terminate: bool = False) -> None:
        ...

    def is_alive(self, task_id: str) -> Optional[bool]:
        ...

    def publish(self, message: dict) -> None:
        ...

    def subscribe(self) -> AsyncIterator[dict]:
        ...

    def request_cancel(self, task_id: str) -> None:
        ...

    def is_cancel_requested(self, task_id: str) -> bool: ...

    def clear_cancel(self, task_id: str) -> None:
        ...

    def close(self) -> None: ...


def select(settings: Optional["Settings"] = None) -> RunMode:
    if settings is None:
        from app.core.config import get_settings
        settings = get_settings()

    if settings.is_standalone:
        from app.runtime.in_process import InProcessRunMode
        return InProcessRunMode(settings.standalone_worker_concurrency)

    from app.runtime.celery_redis import CeleryRedisRunMode
    return CeleryRedisRunMode.from_url(settings.redis_url)


class RunModeClosedError(RuntimeError):
    pass


_current: Optional[RunMode] = None
_closing = threading.Event()
_lock = threading.Lock()


def get() -> RunMode:
    global _current
    if _current is None:
        with _lock:
            if _current is None:
                raise_if_closing()
                _current = select()
    return _current


def use(mode: Optional[RunMode]) -> Optional[RunMode]:
    global _current
    with _lock:
        previous, _current = _current, mode
        _closing.clear()
    return previous


def close() -> None:
    global _current
    _closing.set()
    with _lock:
        mode = _current
    if mode is not None:
        mode.close()
    with _lock:
        _current = None


def wait(seconds: float) -> None:
    """應用程式一開始關閉就丟 :class:`RunModeClosedError`，不等執行模式收拾完。"""
    if _closing.wait(seconds):
        raise RunModeClosedError("執行模式已經關閉：應用程式正在關閉")


def raise_if_closing() -> None:
    wait(0)


def publish_status(
    client_id: str,
    task_uuid: str,
    status_text: str,
    status_code: TaskStatus = TaskStatus.PROCESSING,
    *,
    file_uid: Optional[str] = None,
    result_data: Optional[dict] = None,
    extra: Optional[dict] = None,
) -> None:
    message = {
        "client_id": client_id,
        "task_uuid": task_uuid,
        "status_code": status_code,
        "status_text": status_text,
    }
    if file_uid:
        message["file_uid"] = file_uid
    if result_data:
        message["result"] = result_data
    if extra:
        message.update(extra)

    try:
        get().publish(message)
    except Exception as e:
        logger.error(f"發布狀態更新時失敗: {e}")
