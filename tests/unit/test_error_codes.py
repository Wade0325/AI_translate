import re
from pathlib import Path

import httpx
import pytest
from google.genai import errors as genai_errors
from sqlalchemy.exc import OperationalError

from app.core.error_codes import MAX_DETAIL_CHARS, ErrorCode, Failure, TaskFailedError, describe
from app.exceptions import (
    ApiKeyMissingError,
    GeminiFileRejectedError,
    GeminiPermanentError,
    GeminiTransientError,
    TaskDatabaseError,
)
from app.transcription.local.weights import LocalNotReady
from app.provider.registry import UnsupportedInputError, UnsupportedModelError
from app.runtime.run_mode import RunModeClosedError
from app.services.api_keys import PlaintextApiKeyError
from app.utils.paths import MissingUploadError, UnsafeUploadFilenameError
from tests.support.fake_genai import invalid_argument, rate_limited, unavailable

FRONTEND_CONSTANTS = (
    Path(__file__).resolve().parents[2] / "frontend" / "src" / "constants" / "errorCodes.js"
)


def _genai_error(code: int, status: str, message: str, details=None) -> genai_errors.APIError:
    """內容格式見 https://ai.google.dev/gemini-api/docs/api-errors"""
    error = {"code": code, "message": message, "status": status}
    if details is not None:
        error["details"] = details
    cls = genai_errors.ClientError if code < 500 else genai_errors.ServerError
    return cls(code, {"error": error}, None)


def _wrapped(cause: BaseException, outer: BaseException) -> BaseException:
    try:
        raise outer from cause
    except BaseException as e:
        return e


@pytest.mark.parametrize("error, code", [
    (_genai_error(401, "UNAUTHENTICATED", "Request had invalid authentication credentials."),
     ErrorCode.GEMINI_KEY_REJECTED),
    (_genai_error(403, "PERMISSION_DENIED", "Your API key was reported as leaked."),
     ErrorCode.GEMINI_KEY_REJECTED),
    (_genai_error(400, "INVALID_ARGUMENT", "API key not valid. Please pass a valid API key."),
     ErrorCode.GEMINI_KEY_REJECTED),
    (_genai_error(400, "INVALID_ARGUMENT", "Bad request.",
                  details=[{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                            "reason": "API_KEY_INVALID"}]),
     ErrorCode.GEMINI_KEY_REJECTED),
    (_genai_error(402, "PAYMENT_REQUIRED", "Billing account required."),
     ErrorCode.GEMINI_BILLING),
    (_genai_error(400, "FAILED_PRECONDITION",
                  "Gemini API free tier is not available in your country. Please enable billing "
                  "on your project in Google AI Studio."),
     ErrorCode.GEMINI_BILLING),
    (_genai_error(400, "FAILED_PRECONDITION", "User location is not supported for the API use."),
     ErrorCode.GEMINI_BILLING),
    (rate_limited(), ErrorCode.GEMINI_QUOTA),
    (unavailable(), ErrorCode.GEMINI_UNAVAILABLE),
    (_genai_error(500, "INTERNAL", "An internal error has occurred."), ErrorCode.GEMINI_UNAVAILABLE),
    (_genai_error(504, "DEADLINE_EXCEEDED", "Deadline exceeded."), ErrorCode.GEMINI_UNAVAILABLE),
    (invalid_argument("Request contains an invalid argument."), ErrorCode.GEMINI_REQUEST_FAILED),
    (_genai_error(404, "NOT_FOUND", "models/gemini-x is not found."),
     ErrorCode.GEMINI_REQUEST_FAILED),
])
def test_gemini_api_errors_by_http_status(error, code):
    assert describe(error).code == code


def test_failed_precondition_without_billing_is_not_a_billing_problem():
    error = _genai_error(400, "FAILED_PRECONDITION", "The File files/abc is not in an ACTIVE state.")
    assert describe(error).code == ErrorCode.GEMINI_REQUEST_FAILED


def test_gemini_detail_is_the_status_and_message():
    error = _genai_error(403, "PERMISSION_DENIED", "Your API key was reported as leaked.")
    assert describe(error).detail == "403 PERMISSION_DENIED: Your API key was reported as leaked."


@pytest.mark.parametrize("cause, outer, code", [
    (rate_limited(), GeminiTransientError("429 …", reason="429 RESOURCE_EXHAUSTED"),
     ErrorCode.GEMINI_QUOTA),
    (unavailable(), GeminiTransientError("503 …", reason="503 UNAVAILABLE"),
     ErrorCode.GEMINI_UNAVAILABLE),
    (_genai_error(403, "PERMISSION_DENIED", "Permission denied."), GeminiPermanentError("403 …"),
     ErrorCode.GEMINI_KEY_REJECTED),
])
def test_wrapped_gemini_errors_are_classified_by_the_cause(cause, outer, code):
    assert describe(_wrapped(cause, outer)).code == code


def test_transient_error_without_a_known_cause_uses_its_reason():
    failure = describe(GeminiTransientError("很長的錯誤內容", reason="503 UNAVAILABLE"))
    assert failure == Failure(ErrorCode.GEMINI_UNAVAILABLE, "503 UNAVAILABLE")


def test_permanent_gemini_error_without_a_known_cause():
    failure = describe(GeminiPermanentError("Gemini 回報這個請求失敗"))
    assert failure == Failure(ErrorCode.GEMINI_REQUEST_FAILED, "Gemini 回報這個請求失敗")


def test_rejected_upload_is_an_audio_problem_not_a_gemini_problem():
    error = GeminiFileRejectedError("Gemini 處理不了上傳的音檔（檔案狀態是 FAILED）")
    assert describe(error) == Failure(
        ErrorCode.AUDIO_UNREADABLE, "Gemini 處理不了上傳的音檔（檔案狀態是 FAILED）")


def test_missing_api_key():
    assert describe(ApiKeyMissingError("沒有設定 Gemini 的 API 金鑰")).code == ErrorCode.GEMINI_NO_API_KEY


@pytest.mark.parametrize("error", [
    httpx.ConnectError("[Errno -3] Temporary failure in name resolution"),
    httpx.ReadTimeout("The read operation timed out"),
    ConnectionResetError("Connection reset by peer"),
])
def test_network_errors(error):
    failure = describe(_wrapped(error, GeminiTransientError(str(error))))
    assert failure.code == ErrorCode.NETWORK
    assert failure.detail.startswith(type(error).__name__ + ": ")


@pytest.mark.parametrize("reason, code", [
    ("no_gpu", ErrorCode.LOCAL_NO_GPU),
    ("driver_too_old", ErrorCode.LOCAL_DRIVER_TOO_OLD),
    ("cuda_init_failed", ErrorCode.LOCAL_CUDA_INIT_FAILED),
    ("torch_load_failed", ErrorCode.LOCAL_TORCH_LOAD_FAILED),
    ("unsupported_gpu", ErrorCode.LOCAL_UNSUPPORTED_GPU),
    ("missing_weights", ErrorCode.LOCAL_MISSING_WEIGHTS),
    ("missing_package", ErrorCode.LOCAL_PACKAGE_MISSING),
    ("package_load_failed", ErrorCode.LOCAL_PACKAGE_LOAD_FAILED),
    ("not_enough_memory", ErrorCode.LOCAL_NOT_ENOUGH_MEMORY),
    ("unsupported_device", ErrorCode.UNSUPPORTED_REQUEST),
])
def test_local_not_ready(reason, code):
    assert describe(LocalNotReady(reason, "本機還不能轉錄")) == Failure(code, "本機還不能轉錄")


def test_gpu_out_of_memory():
    class OutOfMemoryError(RuntimeError):
        pass

    assert describe(OutOfMemoryError("CUDA out of memory.")).code == ErrorCode.LOCAL_OUT_OF_MEMORY
    old = RuntimeError("CUDA error: out of memory")
    assert describe(old).code == ErrorCode.LOCAL_OUT_OF_MEMORY


@pytest.mark.parametrize("error", [
    # torch 2.8 配置不到這台電腦的記憶體時的原文（c10/core/impl/alloc_cpu.cpp），不含 out of memory
    RuntimeError("[enforce fail at alloc_cpu.cpp:121] data. DefaultCPUAllocator: not enough memory: "
                 "you tried to allocate 1073741824 bytes."),
    MemoryError(),
], ids=["torch", "python"])
def test_running_out_of_the_computers_memory_is_not_an_internal_error(error):
    assert describe(error).code == ErrorCode.LOCAL_NOT_ENOUGH_MEMORY


@pytest.mark.parametrize("error, code", [
    (UnsupportedModelError("所選的模型不支援批次"), ErrorCode.UNSUPPORTED_REQUEST),
    (UnsupportedInputError("所選的模型不吃提示詞"), ErrorCode.UNSUPPORTED_REQUEST),
    (PlaintextApiKeyError(), ErrorCode.UNSUPPORTED_REQUEST),
    (MissingUploadError("a.mp3"), ErrorCode.UPLOAD_MISSING),
    (UnsafeUploadFilenameError("../a.mp3"), ErrorCode.UPLOAD_MISSING),
    (RunModeClosedError("執行模式已經關閉"), ErrorCode.INTERRUPTED),
])
def test_refused_requests(error, code):
    failure = describe(error)
    assert failure.code == code
    assert failure.detail == str(error)


@pytest.mark.parametrize("error", [
    TaskDatabaseError("OperationalError: no such table: transcription_logs"),
    OperationalError("INSERT INTO transcription_logs VALUES (?)", ("祕密的檔名.mp3",), Exception("locked")),
])
def test_database_errors_have_no_detail(error):
    assert describe(error) == Failure(ErrorCode.DATABASE)


def test_database_error_inside_another_error_still_has_no_detail():
    wrapped = _wrapped(OperationalError("SELECT 1", ("祕密",), Exception("locked")), RuntimeError("寫不進去"))
    assert describe(wrapped) == Failure(ErrorCode.DATABASE)


def test_task_failed_error_keeps_its_code_and_detail():
    assert describe(TaskFailedError(ErrorCode.NO_TRANSCRIPT, "沒有轉錄出任何內容")) == Failure(
        ErrorCode.NO_TRANSCRIPT, "沒有轉錄出任何內容")


def test_because_names_the_step_and_keeps_the_cause_code():
    error = TaskFailedError.because("檔案上傳失敗", _wrapped(rate_limited(), GeminiTransientError("…")))
    assert error.failure == Failure(
        ErrorCode.GEMINI_QUOTA, "檔案上傳失敗: 429 RESOURCE_EXHAUSTED: Resource has been exhausted.")


def test_because_with_a_database_error_names_only_the_step():
    error = TaskFailedError.because("送出批次失敗", TaskDatabaseError("OperationalError: locked"))
    assert error.failure == Failure(ErrorCode.DATABASE, "送出批次失敗")


def test_unknown_errors_are_internal():
    assert describe(KeyError("segments")) == Failure(ErrorCode.INTERNAL, "'segments'")
    assert describe(RuntimeError()) == Failure(ErrorCode.INTERNAL, "RuntimeError")


def test_detail_is_trimmed():
    failure = describe(RuntimeError("[[ " + "長" * (MAX_DETAIL_CHARS + 50) + " ]]"))
    assert failure.detail == "長" * MAX_DETAIL_CHARS + "…"
    assert describe(RuntimeError("  [[分段 1 失敗]]  ")).detail == "分段 1 失敗"


def test_error_code_values_are_unchanged():
    assert {c.value for c in ErrorCode} == {
        "GEMINI_NO_API_KEY", "GEMINI_KEY_REJECTED", "GEMINI_BILLING", "GEMINI_QUOTA",
        "GEMINI_UNAVAILABLE", "GEMINI_BLOCKED", "GEMINI_REQUEST_FAILED", "NETWORK",
        "LOCAL_NO_GPU", "LOCAL_UNSUPPORTED_GPU", "LOCAL_MISSING_WEIGHTS", "LOCAL_OUT_OF_MEMORY",
        "LOCAL_DRIVER_TOO_OLD", "LOCAL_CUDA_INIT_FAILED", "LOCAL_TORCH_LOAD_FAILED",
        "LOCAL_PACKAGE_MISSING", "LOCAL_PACKAGE_LOAD_FAILED", "LOCAL_NOT_ENOUGH_MEMORY",
        "LANGUAGE_MODEL_SETTINGS", "LANGUAGE_MODEL_BAD_ANSWER", "LANGUAGE_MODEL_FAILED",
        "AUDIO_UNREADABLE", "NO_TRANSCRIPT",
        "UNSUPPORTED_REQUEST", "UPLOAD_MISSING", "SUBMIT_FAILED",
        "INTERRUPTED", "DATABASE", "BATCH_FAILED", "INTERNAL",
    }
    assert all(c.name == c.value for c in ErrorCode)


def _frontend_error_codes(source: str) -> set[str]:
    block = re.search(r"export const ERROR_CODES = Object\.freeze\(\{(.*?)\n\}\);", source, re.S)
    assert block, "errorCodes.js 找不到 ERROR_CODES 常數"
    return set(re.findall(r"^  (\w+): \{", block.group(1), re.M))


def test_every_error_code_has_frontend_copy():
    frontend = _frontend_error_codes(FRONTEND_CONSTANTS.read_text(encoding="utf-8"))
    assert {c.value for c in ErrorCode} <= frontend
