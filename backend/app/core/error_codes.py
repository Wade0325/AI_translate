from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Iterator, Optional, Self

from sqlalchemy.exc import SQLAlchemyError

from app.exceptions import (
    ApiKeyMissingError,
    AppError,
    GeminiFileRejectedError,
    GeminiPermanentError,
    TaskDatabaseError,
    TransientError,
)


class ErrorCode(StrEnum):
    GEMINI_NO_API_KEY = "GEMINI_NO_API_KEY"
    GEMINI_KEY_REJECTED = "GEMINI_KEY_REJECTED"
    GEMINI_BILLING = "GEMINI_BILLING"
    GEMINI_QUOTA = "GEMINI_QUOTA"
    GEMINI_UNAVAILABLE = "GEMINI_UNAVAILABLE"
    GEMINI_BLOCKED = "GEMINI_BLOCKED"
    GEMINI_REQUEST_FAILED = "GEMINI_REQUEST_FAILED"
    NETWORK = "NETWORK"
    LOCAL_NO_GPU = "LOCAL_NO_GPU"
    LOCAL_DRIVER_TOO_OLD = "LOCAL_DRIVER_TOO_OLD"
    LOCAL_CUDA_INIT_FAILED = "LOCAL_CUDA_INIT_FAILED"
    LOCAL_TORCH_LOAD_FAILED = "LOCAL_TORCH_LOAD_FAILED"
    LOCAL_UNSUPPORTED_GPU = "LOCAL_UNSUPPORTED_GPU"
    LOCAL_PACKAGE_MISSING = "LOCAL_PACKAGE_MISSING"
    LOCAL_PACKAGE_LOAD_FAILED = "LOCAL_PACKAGE_LOAD_FAILED"
    LOCAL_MISSING_WEIGHTS = "LOCAL_MISSING_WEIGHTS"
    LOCAL_OUT_OF_MEMORY = "LOCAL_OUT_OF_MEMORY"
    LOCAL_NOT_ENOUGH_MEMORY = "LOCAL_NOT_ENOUGH_MEMORY"
    LANGUAGE_MODEL_SETTINGS = "LANGUAGE_MODEL_SETTINGS"
    LANGUAGE_MODEL_BAD_ANSWER = "LANGUAGE_MODEL_BAD_ANSWER"
    LANGUAGE_MODEL_FAILED = "LANGUAGE_MODEL_FAILED"
    AUDIO_UNREADABLE = "AUDIO_UNREADABLE"
    NO_TRANSCRIPT = "NO_TRANSCRIPT"
    UNSUPPORTED_REQUEST = "UNSUPPORTED_REQUEST"
    UPLOAD_MISSING = "UPLOAD_MISSING"
    SUBMIT_FAILED = "SUBMIT_FAILED"
    INTERRUPTED = "INTERRUPTED"
    DATABASE = "DATABASE"
    BATCH_FAILED = "BATCH_FAILED"
    INTERNAL = "INTERNAL"


@dataclass(frozen=True)
class Failure:
    code: ErrorCode
    detail: str = ""

    def fields(self) -> dict:
        return {"error_code": self.code, "error_message": self.detail or None}


class TaskFailedError(AppError):
    def __init__(self, code: ErrorCode, detail: str = ""):
        super().__init__(detail)
        self.failure = Failure(code, _clean(detail))

    @classmethod
    def because(cls, step: str, error: BaseException) -> Self:
        cause = describe(error)
        return cls(cause.code, f"{step}: {cause.detail}" if cause.detail else step)


class MaybeBilledError(TaskFailedError):
    """供應商收下了請求卻沒有回答：可能已經計費，不自動重送。"""


MAX_DETAIL_CHARS = 500


def describe(error: BaseException) -> Failure:
    for cause in _causes(error):
        failure = _known(cause)
        if failure is not None:
            return failure
    if isinstance(error, TransientError):
        return Failure(ErrorCode.GEMINI_UNAVAILABLE, _clean(error.reason or str(error)))
    if isinstance(error, GeminiPermanentError):
        return Failure(ErrorCode.GEMINI_REQUEST_FAILED, _clean(str(error)))
    return Failure(ErrorCode.INTERNAL, _clean(str(error)) or type(error).__name__)


def _causes(error: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__


def _known(error: BaseException) -> Optional[Failure]:
    if isinstance(error, TaskFailedError):
        return error.failure
    if isinstance(error, (TaskDatabaseError, SQLAlchemyError)):
        return Failure(ErrorCode.DATABASE)
    if isinstance(error, ApiKeyMissingError):
        return Failure(ErrorCode.GEMINI_NO_API_KEY, str(error))
    if isinstance(error, GeminiFileRejectedError):
        return Failure(ErrorCode.AUDIO_UNREADABLE, str(error))
    return (_gemini_api_error(error) or _network_error(error) or _out_of_memory(error)
            or _out_of_system_memory(error) or _app_error(error))


def _gemini_api_error(error: BaseException) -> Optional[Failure]:
    """https://ai.google.dev/gemini-api/docs/api-errors
    https://ai.google.dev/gemini-api/docs/troubleshooting
    """
    try:
        from google.genai import errors as genai_errors
    except ImportError:
        return None
    if not isinstance(error, genai_errors.APIError):
        return None
    code, status, message = error.code, error.status or "", error.message or ""
    detail = _clean(f"{code} {status}: {message}" if message else f"{code} {status}")
    if code in (401, 403) or (code == 400 and _says_api_key_invalid(error)):
        return Failure(ErrorCode.GEMINI_KEY_REJECTED, detail)
    if code == 402 or (code == 400 and status == "FAILED_PRECONDITION" and _says_billing(message)):
        return Failure(ErrorCode.GEMINI_BILLING, detail)
    if code == 429:
        return Failure(ErrorCode.GEMINI_QUOTA, detail)
    if code in (500, 502, 503, 504):
        return Failure(ErrorCode.GEMINI_UNAVAILABLE, detail)
    return Failure(ErrorCode.GEMINI_REQUEST_FAILED, detail)


def _says_api_key_invalid(error) -> bool:
    return "api key" in (error.message or "").lower() or "API_KEY_INVALID" in str(error.details)


def _says_billing(message: str) -> bool:
    """FAILED_PRECONDITION 不全是計費：音檔還沒處理好（「File … is not in an ACTIVE state」）也是它。"""
    message = message.lower()
    return "billing" in message or "location" in message


def _network_error(error: BaseException) -> Optional[Failure]:
    try:
        import httpx
        transport_errors: tuple[type[BaseException], ...] = (httpx.TransportError, ConnectionError)
    except ImportError:
        transport_errors = (ConnectionError,)
    if isinstance(error, transport_errors):
        return Failure(ErrorCode.NETWORK, _clean(f"{type(error).__name__}: {error}"))
    return None


def _out_of_memory(error: BaseException) -> Optional[Failure]:
    """torch 的 ``torch.cuda.OutOfMemoryError``（舊版是訊息寫著 CUDA out of memory 的 RuntimeError）。
    不 import torch：Docker 模式的 API 與 CI 都沒裝。
    """
    if type(error).__name__ == "OutOfMemoryError" or "out of memory" in str(error).lower():
        return Failure(ErrorCode.LOCAL_OUT_OF_MEMORY, _clean(str(error)))
    return None


def _out_of_system_memory(error: BaseException) -> Optional[Failure]:
    """torch 的訊息是「DefaultCPUAllocator: not enough memory」（c10/core/impl/alloc_cpu.cpp），不含 out of memory"""
    if isinstance(error, MemoryError) or "DefaultCPUAllocator: not enough memory" in str(error):
        return Failure(ErrorCode.LOCAL_NOT_ENOUGH_MEMORY, _clean(str(error)) or type(error).__name__)
    return None


def _app_error(error: BaseException) -> Optional[Failure]:
    from app.transcription.local.weights import LocalNotReady
    from app.provider.registry import UnsupportedModelError
    from app.runtime.run_mode import RunModeClosedError
    from app.services.api_keys import PlaintextApiKeyError
    from app.utils.paths import MissingUploadError, UnsafeUploadFilenameError

    if isinstance(error, LocalNotReady):
        code = _LOCAL_NOT_READY.get(error.reason)
        return Failure(code, str(error)) if code else None
    if isinstance(error, (UnsupportedModelError, PlaintextApiKeyError)):
        return Failure(ErrorCode.UNSUPPORTED_REQUEST, str(error))
    if isinstance(error, (MissingUploadError, UnsafeUploadFilenameError)):
        return Failure(ErrorCode.UPLOAD_MISSING, str(error))
    if isinstance(error, RunModeClosedError):
        return Failure(ErrorCode.INTERRUPTED, str(error))
    return None


_LOCAL_NOT_READY = {
    "no_gpu": ErrorCode.LOCAL_NO_GPU,
    "driver_too_old": ErrorCode.LOCAL_DRIVER_TOO_OLD,
    "cuda_init_failed": ErrorCode.LOCAL_CUDA_INIT_FAILED,
    "torch_load_failed": ErrorCode.LOCAL_TORCH_LOAD_FAILED,
    "unsupported_gpu": ErrorCode.LOCAL_UNSUPPORTED_GPU,
    "missing_package": ErrorCode.LOCAL_PACKAGE_MISSING,
    "package_load_failed": ErrorCode.LOCAL_PACKAGE_LOAD_FAILED,
    "missing_weights": ErrorCode.LOCAL_MISSING_WEIGHTS,
    "not_enough_memory": ErrorCode.LOCAL_NOT_ENOUGH_MEMORY,
    "unsupported_device": ErrorCode.UNSUPPORTED_REQUEST,
}


def _clean(text: str) -> str:
    text = text.strip().removeprefix("[[").removesuffix("]]").strip()
    return text if len(text) <= MAX_DETAIL_CHARS else text[:MAX_DETAIL_CHARS] + "…"
