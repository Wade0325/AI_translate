from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from app.core.config import get_settings

if TYPE_CHECKING:
    from app.services.transcription.models import TranscriptionTaskResult


class AppError(Exception):
    pass


class TransientError(AppError):
    def __init__(self, message: str = "", retry_after: Optional[float] = None,
                 reason: Optional[str] = None):
        super().__init__(message)
        self.retry_after = retry_after
        self.reason = reason

    def wait_seconds(self, retry: int) -> float:
        settings = get_settings()
        suggested = self.retry_after
        if suggested is None:
            suggested = settings.transient_error_initial_wait_seconds * 2 ** (retry - 1)
        return max(0.0, min(suggested, settings.transient_error_max_wait_seconds))

    def retry_text(self, retry: int) -> str:
        return (f"暫時錯誤，{self.wait_seconds(retry):g} 秒後重試"
                f"（{retry}/{get_settings().transient_error_retries}）")


class GeminiTransientError(TransientError):
    pass


class GeminiPermanentError(AppError):
    pass


class GeminiFileRejectedError(GeminiPermanentError):
    pass


class ApiKeyMissingError(AppError, ValueError):
    pass


class TaskDatabaseError(AppError):
    pass


class TranscriptionCancelledError(AppError):
    def __init__(self, message: str = "使用者已取消任務"):
        super().__init__(message)
        self.billed_usage: Optional[TranscriptionTaskResult] = None
