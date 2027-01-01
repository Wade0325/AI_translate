"""https://ai.google.dev/gemini-api/docs/flex-inference"""

from __future__ import annotations

import hashlib
import math
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import httpx
from google.genai import errors, types

from app.core.config import get_settings
from app.core.error_codes import ErrorCode, MaybeBilledError
from app.exceptions import (
    ApiKeyMissingError,
    GeminiFileRejectedError,
    GeminiPermanentError,
    GeminiTransientError,
)
from app.provider.base import (
    DEFAULT_QUEUE,
    BatchStatus,
    ModelCapabilities,
    ProgressAndCancel,
    ProviderInfo,
    TranscribeRequest,
    UploadNotice,
)
from app.provider.google.gemini import QUERY_SECONDS, GeminiClient, time_limit
from app.runtime import run_mode
from app.services.transcription.models import TranscriptionTaskResult
from app.utils.audio import get_audio_duration, get_mime_type
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

# 第一個是預設；值是送出的思考層級。
# preview 模型隨時可能被下架或改名（#18 Q5）。每個模型接受的層級不同，換模型時照它的文件選
MODELS: Dict[str, types.ThinkingLevel] = {
    "gemini-4-hydrogen": types.ThinkingLevel.LOW,
    "gemini-3.8-flash": types.ThinkingLevel.LOW,
    # 文件沒有 low，選文件的預設
    "gemini-3.5-flash-lite": types.ThinkingLevel.MINIMAL,
}

# Gemini API Additional Terms of Service（Effective March 23, 2026）：免費層的內容會用來改善產品、可能有人工審閱。
# 付費層不拿去改善產品。層級看金鑰所屬的專案有沒有啟用計費，不看金鑰本身。條款改版時跟著改
UPLOAD_NOTICE = UploadNotice(
    text=("音檔、提示詞與使用者文稿會上傳到 Google。金鑰所屬的專案沒有啟用計費時（免費層），"
          "Google 可能拿這些內容改善產品，也可能由人工審閱；條款要求不要送出敏感或個人資訊。"),
    terms_url="https://ai.google.dev/gemini-api/terms",
)

UPLOAD_POLL_SECONDS = 2
UPLOAD_BASE_SECONDS = 60
UPLOAD_PART_BYTES = 8 * 1024 * 1024
"""google-genai 一個請求傳這麼多；時限是一個請求的，不是整個檔案的。"""
SLOWEST_UPLOAD_BYTES_PER_SECOND = 32 * 1024
RELEASE_SECONDS = 60
MIN_DEADLINE_SECONDS = 10
"""時限比這個短的請求，Google 回 400。"""
GENERATE_BASE_SECONDS = 900
LONGEST_SECONDS = 1200
"""Google 建議的時限。https://aistudio.google.com/docs/long-decode"""
FLEX_MAX_RETRIES = 3
FLEX_BASE_DELAY = 5
NO_CACHE_WRITES = {"cacheControl": {"mode": "OFF"}}
"""Gemini 4 起的模型，2027-01-12 開始寫進快取的輸入按 1.25 倍計費。https://aistudio.google.com/docs/caching"""

_UNCANCELLABLE = ProgressAndCancel(report=lambda text: None, cancel_requested=lambda: False)


def _capabilities() -> ModelCapabilities:
    return ModelCapabilities(
        single_pass_seconds=get_settings().long_audio_split_threshold_seconds,
        queue=DEFAULT_QUEUE,
        can_terminate=True,
        split_retry_on_failure=True,
        continuation=False,
        align_speakers_across_chunks=True,
        converge_to_speaker_count=False,
        accepts_prompt=True,
        accepts_user_text=True,
        supports_batch=True,
        supports_flex=True,
        pricing="per_token",
        remove_silence=True,
    )


def _prompt_fingerprint(prompt: str) -> str:
    digest = hashlib.md5(prompt.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"len={len(prompt)} md5={digest}"


def _is_retryable(err: Exception) -> bool:
    code = getattr(err, "code", None)
    if code in (429, 503):
        return True
    status_code = getattr(err, "status_code", None)
    if status_code in (429, 503):
        return True
    message = str(err).lower()
    return ("429" in message or "503" in message
            or "resource_exhausted" in message
            or "service unavailable" in message
            or "unavailable" in message)


def _classify(err: Exception) -> Exception:
    return _transient(err) if _is_retryable(err) else GeminiPermanentError(str(err))


def _transient(err: Exception) -> GeminiTransientError:
    code, status = getattr(err, "code", None), getattr(err, "status", None)
    return GeminiTransientError(
        str(err), retry_after=_suggested_wait(err),
        reason=f"{code} {status}" if code and status else None)


_RETRY_INFO = "type.googleapis.com/google.rpc.RetryInfo"
_DURATION_RE = re.compile(r"\s*(\d+(?:\.\d+)?)s\s*")
"""google.protobuf.Duration 寫成 JSON 的樣子，例如 ``"37s"``、``"1.500s"``。"""


def _suggested_wait(err: Exception) -> Optional[float]:
    seconds = _retry_after_header(err)
    return seconds if seconds is not None else _retry_info_delay(err)


def _retry_after_header(err: Exception) -> Optional[float]:
    headers = getattr(getattr(err, "response", None), "headers", None)
    if headers is None or not hasattr(headers, "get"):
        return None
    value = headers.get("Retry-After") or headers.get("retry-after")
    try:
        seconds = float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
    return max(0.0, seconds) if seconds is not None and math.isfinite(seconds) else None


def _retry_info_delay(err: Exception) -> Optional[float]:
    details = getattr(err, "details", None)
    status = details.get("error", details) if isinstance(details, dict) else None
    items = status.get("details") if isinstance(status, dict) else None
    for item in items if isinstance(items, list) else ():
        if isinstance(item, dict) and item.get("@type") == _RETRY_INFO:
            match = _DURATION_RE.fullmatch(str(item.get("retryDelay", "")))
            return float(match.group(1)) if match else None
    return None


def _upload_seconds(audio_path: Path) -> float:
    part = min(audio_path.stat().st_size, UPLOAD_PART_BYTES)
    return UPLOAD_BASE_SECONDS + part / SLOWEST_UPLOAD_BYTES_PER_SECOND


def _generation_seconds(audio_path: Path) -> float:
    length = get_audio_duration(audio_path)
    return LONGEST_SECONDS if length is None else min(GENERATE_BASE_SECONDS + length, LONGEST_SECONDS)


def _no_answer() -> MaybeBilledError:
    return MaybeBilledError(ErrorCode.NETWORK, "Gemini 一直沒有回應。這一次可能已經計費，所以沒有自動重送")


def _thinking_config(model: str) -> types.ThinkingConfig:
    return types.ThinkingConfig(thinking_level=MODELS[model])


def _generation_config(model: str, service_tier: Optional[str], seconds: float) -> types.GenerateContentConfig:
    options = time_limit(seconds)
    options.extra_body = None if model.startswith("gemini-3.") else NO_CACHE_WRITES
    return types.GenerateContentConfig(
        thinking_config=_thinking_config(model),
        service_tier=types.ServiceTier.FLEX if service_tier == "flex" else None,
        http_options=options,
    )


def _served_tier(response: Any) -> Optional[str]:
    try:
        headers = getattr(getattr(response, "sdk_http_response", None), "headers", None)
        if headers is None or not hasattr(headers, "get"):
            return None
        tier = headers.get("x-gemini-service-tier") or headers.get("X-Gemini-Service-Tier")
        return str(tier).strip().lower() if tier else None
    except Exception as e:
        logger.debug(f"讀取 x-gemini-service-tier header 失敗: {e}")
        return None


def _tier_used(response: Any, requested: Optional[str], sent_tier: str) -> str:
    served = _served_tier(response)
    if not served:
        logger.info(
            "[TIER] 無法從回應讀取 x-gemini-service-tier header"
            f"（可能 google-genai SDK < 1.69.0），維持以請求端判定 tier_used={sent_tier}")
        return sent_tier
    if requested == "flex" and served == "flex":
        logger.info("[FLEX VERIFIED] Gemini 回應 header x-gemini-service-tier=flex"
                    "（已確認使用 Flex API，享 50% 折扣）")
    elif requested == "flex":
        logger.warning(f"[FLEX DOWNGRADED] 請求送出 service_tier=flex，但回應 header "
                       f"x-gemini-service-tier={served}（API 端降級或未套用 Flex）")
    else:
        logger.info(f"[TIER] Gemini 回應 header x-gemini-service-tier={served}")
    return served if served in ("flex", "standard", "priority") else sent_tier


def _usage(response: Any) -> Tuple[int, int, int]:
    """某些回應（thinking 模式、部分阻擋、極短內容）的欄位可能是 None。"""
    usage = response.usage_metadata
    if usage is None:
        return 0, 0, 0
    return (usage.prompt_token_count or 0, usage.candidates_token_count or 0,
            usage.total_token_count or 0)


def _transcription_result(
    response: Any, tier: str, speaker_ids: _SpeakerIds,
) -> TranscriptionTaskResult:
    input_tokens, output_tokens, total_tokens = _usage(response)

    # 被安全機制阻擋的回應沒有 candidates
    if not response.candidates:
        reason = _block_reason(response)
        error_text = f"Gemini 的回應被阻擋（{reason}）" if reason else "Gemini 的回應被阻擋"
        logger.warning(f"Gemini 沒有回傳任何內容: {error_text}")
        return TranscriptionTaskResult(
            success=False, text=error_text, error_code=ErrorCode.GEMINI_BLOCKED,
            input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=total_tokens,
            service_tier_used=tier)

    thoughts_tokens = response.usage_metadata.thoughts_token_count if response.usage_metadata else None
    logger.info("Token 使用統計:")
    logger.info(f"  Input (Prompt) tokens: {input_tokens:>8,}")
    logger.info(f"  Output (Candidates) tokens: {output_tokens:>8,}")
    logger.info(f"  Thoughts tokens: {(thoughts_tokens if thoughts_tokens is not None else 'N/A'):>8}")
    logger.info(f"  Total tokens: {total_tokens:>8,}")

    segments = _segments_from_lrc(response.text or "", speaker_ids)
    stopped = _abnormal_finish(response)
    if not segments and stopped:
        error_text = f"Gemini 沒有寫出任何內容就停止（{stopped}）"
        logger.warning(error_text)
        code = ErrorCode.GEMINI_BLOCKED if stopped in _BLOCKING_FINISH else ErrorCode.NO_TRANSCRIPT
        return TranscriptionTaskResult(
            success=False, text=error_text, error_code=code, input_tokens=input_tokens,
            output_tokens=output_tokens, total_tokens=total_tokens, service_tier_used=tier)
    versions = [response.model_version] if response.model_version else []
    if segments:
        return TranscriptionTaskResult(
            success=True, input_tokens=input_tokens, output_tokens=output_tokens,
            total_tokens=total_tokens, service_tier_used=tier, segments=segments,
            model_versions=versions)
    logger.warning("Gemini 的回應沒有任何帶時間戳的文字，這一段沒有片段")
    return TranscriptionTaskResult(
        success=True, text="Gemini 的回應沒有任何帶時間戳的文字",
        error_code=ErrorCode.NO_TRANSCRIPT, input_tokens=input_tokens,
        output_tokens=output_tokens, total_tokens=total_tokens, service_tier_used=tier,
        model_versions=versions)


def _block_reason(response: Any) -> Optional[str]:
    reason = getattr(getattr(response, "prompt_feedback", None), "block_reason", None)
    if reason is None:
        return None
    return getattr(reason, "name", None) or str(reason)


_NORMAL_FINISH = frozenset({"STOP", "FINISH_REASON_UNSPECIFIED"})
_BLOCKING_FINISH = frozenset({
    "SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"})


def _abnormal_finish(response: Any) -> Optional[str]:
    reason = getattr(response.candidates[0], "finish_reason", None)
    if reason is None:
        return None
    name = getattr(reason, "name", None) or str(reason)
    return None if name in _NORMAL_FINISH else name


_LIST_MARKER_RE = re.compile(r"(?:[-+•・]|\*(?!\*))\s*")
_TIMESTAMP_RE = re.compile(r"\[(?:(\d+):)?(\d+):(\d{2}(?:\.\d+)?)\]\s*")
_BOLD = r"(?:\*\*|__)?"
_SPEAKER_CODE_RE = re.compile(
    rf"{_BOLD}\s*speaker(?:\s*([0-9０-９]+)|\s+([a-zａ-ｚ]))\s*{_BOLD}\s*[:：]\s*{_BOLD}\s*",
    re.IGNORECASE)


def _normalized_code(code: str) -> str:
    key = unicodedata.normalize("NFKC", code).upper()
    return str(int(key)) if key.isdigit() else key


class _SpeakerIds:
    def __init__(self) -> None:
        self._ids: Dict[str, str] = {}

    def of(self, code: str) -> str:
        return self._ids.setdefault(code, f"S{len(self._ids)}")


def _parse_line(line: str) -> Optional[Tuple[float, Optional[str], str]]:
    rest = line.strip()
    marker = _LIST_MARKER_RE.match(rest)
    if marker:
        rest = rest[marker.end():]
    code = _SPEAKER_CODE_RE.match(rest)
    if code:
        rest = rest[code.end():]
    stamp = _TIMESTAMP_RE.match(rest)
    if not stamp:
        return None
    rest = rest[stamp.end():]
    if not code:
        code = _SPEAKER_CODE_RE.match(rest)
        if code:
            rest = rest[code.end():]
    hours, minutes, seconds = stamp.groups()
    start = int(hours or 0) * 3600 + int(minutes) * 60 + float(seconds)
    return start, _normalized_code(code.group(1) or code.group(2)) if code else None, rest.strip()


def _segments_from_lrc(lrc_text: str, speaker_ids: _SpeakerIds) -> List[Dict[str, Any]]:
    """照 LRC 的慣例，緊接在文字行後（中間只能有空行）、只有時間戳的行是那一行的結束"""
    segments: List[Dict[str, Any]] = []
    after_text = False
    dropped = 0
    # splitlines() 連 U+2028 之類的字元也會斷
    for line in lrc_text.split("\n"):
        parsed = _parse_line(line)
        if parsed is None:
            if line.strip():
                dropped += 1
                after_text = False
            continue
        start, code, text = parsed
        if not text:
            if after_text and code is None and start > segments[-1]["start"]:
                segments[-1]["end"] = start
            else:
                dropped += 1
            after_text = False
            continue
        speaker = speaker_ids.of(code) if code else None
        segments.append({
            "seg_key": f"{len(segments):04d}", "seq": len(segments),
            "start": start, "end": None,
            "speaker": speaker, "text": text, "source": "gemini",
        })
        after_text = True
    if dropped:
        logger.info(f"Gemini 的 LRC 丟掉 {dropped} 行：沒有時間戳，或時間戳後面沒有文字")
    return segments


BATCH_DONE_STATES = frozenset({
    "JOB_STATE_SUCCEEDED",
    "JOB_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
})


def _batch_request(gemini_file: Any, prompt: str, model: str) -> Dict[str, Any]:
    return {
        "contents": [{
            "parts": [
                {"text": prompt},
                {"file_data": {"file_uri": gemini_file.uri, "mime_type": gemini_file.mime_type}},
            ],
            "role": "user",
        }],
        "config": {"thinking_config": _thinking_config(model)},
    }


def _batch_item_result(inline: Any) -> TranscriptionTaskResult:
    response = inline.response
    if not response:
        return TranscriptionTaskResult(
            success=False, text=f"Gemini 回報這個請求失敗：{inline.error or '未知錯誤'}",
            error_code=ErrorCode.GEMINI_REQUEST_FAILED, service_tier_used="batch")
    return _transcription_result(response, "batch", _SpeakerIds())


class GeminiProvider:
    info = ProviderInfo(label="Gemini", requires_api_key=True, upload_notice=UPLOAD_NOTICE)

    def __init__(
        self,
        model: str,
        api_key: str = "",
        *,
        client: Any = None,
        sleep: Callable[[float], None] = run_mode.wait,
        clock: Callable[[], float] = time.monotonic,
        device: Optional[str] = None,
    ):
        if client is None:
            if not api_key:
                raise ApiKeyMissingError("沒有設定 Gemini 的 API 金鑰")
            client = GeminiClient(api_key).client
            if not client:
                raise ValueError("無法用這把 API 金鑰建立 Gemini 的用戶端，請到 Settings 確認金鑰")
        self._client: Any = client
        self._model = model
        self._sleep = sleep
        self._clock = clock
        self._uploaded: List[Any] = []
        self._speaker_ids = _SpeakerIds()

    @staticmethod
    def capabilities() -> Dict[str, ModelCapabilities]:
        return {model: _capabilities() for model in MODELS}

    @staticmethod
    def check_ready(model: str, api_key: str, *, device: Optional[str] = None) -> str:
        status = GeminiClient(api_key=api_key).test_connection()
        if not status.success:
            raise ValueError(status.message or "測試失敗，但未提供具體原因。")
        return "Gemini API (Google) 測試成功。"

    def transcribe(
        self, audio_path: Path, request: TranscribeRequest, progress: ProgressAndCancel,
    ) -> TranscriptionTaskResult:
        progress.raise_if_cancelled()
        progress.report("上傳到 Gemini 中")
        gemini_file = self.upload(audio_path, progress)

        progress.report("Gemini 處理中")
        logger.info(f"正在使用 {request.model} 進行轉錄... "
                    f"(requested service_tier={request.service_tier or 'standard'})")
        logger.info(f"Prompt fingerprint: {_prompt_fingerprint(request.prompt)}")
        contents = [request.prompt, gemini_file]
        seconds = _generation_seconds(audio_path)
        sent_tier = "flex"
        response = (self._generate_flex(request.model, contents, seconds, progress)
                    if request.service_tier == "flex" else None)
        if response is None:
            sent_tier = "standard"
            response = self._generate_standard(request.model, contents, seconds, progress)
        return _transcription_result(
            response, _tier_used(response, request.service_tier, sent_tier), self._speaker_ids)

    def _generate_flex(self, model: str, contents: List[Any], seconds: float,
                       progress: ProgressAndCancel) -> Any:
        config = _generation_config(model, "flex", seconds)
        logger.info("[FLEX] 準備呼叫 Gemini Flex API (https://ai.google.dev/gemini-api/docs/flex-inference) "
                    f"model={model} config={config.model_dump(exclude_none=True)}")
        last_error: Optional[Exception] = None
        for attempt in range(FLEX_MAX_RETRIES):
            progress.raise_if_cancelled()
            try:
                return self._client.models.generate_content(
                    model=model, contents=contents, config=config)
            except httpx.ReadTimeout as e:
                raise _no_answer() from e
            except Exception as e:
                last_error = e
                if not _is_retryable(e) or attempt == FLEX_MAX_RETRIES - 1:
                    logger.warning(f"[FLEX] 呼叫失敗 (attempt {attempt + 1}/{FLEX_MAX_RETRIES}): {e}，停止重試")
                    break
                delay = FLEX_BASE_DELAY * (2 ** attempt)
                logger.warning(f"[FLEX] 呼叫失敗 (attempt {attempt + 1}/{FLEX_MAX_RETRIES}): {e}，"
                               f"{delay} 秒後重試...")
                self._sleep(delay)
        logger.warning(f"[FLEX] 推論耗盡，自動降級改以 Standard 層級重試: {last_error}")
        return None

    def _generate_standard(self, model: str, contents: List[Any], seconds: float,
                           progress: ProgressAndCancel) -> Any:
        progress.raise_if_cancelled()
        logger.info(f"[STANDARD] 呼叫 Gemini 標準同步 API model={model}")
        try:
            return self._client.models.generate_content(
                model=model, contents=contents, config=_generation_config(model, None, seconds))
        except httpx.ReadTimeout as e:
            raise _no_answer() from e
        except Exception as e:
            raise _classify(e) from e

    def upload(self, audio_path: Path, progress: ProgressAndCancel = _UNCANCELLABLE) -> Any:
        if not audio_path.exists():
            raise ValueError("檔案不存在。")

        logger.info(f"正在上傳檔案至 Gemini API: {audio_path.name}")
        config: Dict[str, Any] = {"display_name": audio_path.stem,
                                  "http_options": time_limit(_upload_seconds(audio_path))}
        mime_type = get_mime_type(audio_path)
        if mime_type:
            config["mime_type"] = mime_type
            logger.info(f"使用 MIME 類型: {mime_type}")

        try:
            with open(audio_path, "rb") as f:
                gemini_file = self._client.files.upload(file=f, config=config)
        except Exception as e:
            raise _classify(e) from e
        self._uploaded.append(gemini_file)

        polls = 0
        while gemini_file.state.name == "PROCESSING":
            polls += 1
            if polls % 10 == 1:
                logger.info("Gemini 檔案處理中...")
            self._sleep(UPLOAD_POLL_SECONDS)
            progress.raise_if_cancelled()
            try:
                gemini_file = self._client.files.get(
                    name=gemini_file.name, config=types.GetFileConfig(http_options=time_limit(QUERY_SECONDS)))
            except httpx.TimeoutException as e:
                raise _transient(e) from e
            except Exception as e:
                raise _classify(e) from e

        if gemini_file.state.name == "FAILED":
            raise GeminiFileRejectedError("Gemini 處理不了上傳的音檔（檔案狀態是 FAILED）")

        logger.info(f"檔案 '{audio_path.name}' 上傳並處理完畢")
        return gemini_file

    def submit_batch(self, requests: Sequence[Tuple[Any, str]], display_name: str) -> str:
        logger.info(f"建立批次: {len(requests)} 個請求, 模型: {self._model}")
        fingerprints = sorted({_prompt_fingerprint(prompt) for _, prompt in requests})
        logger.info(f"Batch prompt fingerprints ({len(fingerprints)} 種): {fingerprints}")
        try:
            batch_job = self._client.batches.create(
                model=self._model,
                src=[_batch_request(gemini_file, prompt, self._model)
                     for gemini_file, prompt in requests],
                config=types.CreateBatchJobConfig(
                    display_name=display_name, http_options=time_limit(LONGEST_SECONDS)),
            )
        except httpx.ReadTimeout as e:
            raise _no_answer() from e
        except Exception as e:
            raise _classify(e) from e
        logger.info(f"批次已建立: {batch_job.name}")
        return batch_job.name

    def poll_batch(self, name: str) -> BatchStatus:
        try:
            batch_job = self._client.batches.get(
                name=name, config=types.GetBatchJobConfig(http_options=time_limit(QUERY_SECONDS)))
        except (httpx.TransportError, errors.ServerError) as e:
            # 查詢不收費，斷線與 5xx 都可以再查一次
            raise _transient(e) from e
        except Exception as e:
            raise _classify(e) from e
        state = batch_job.state.name if hasattr(batch_job.state, "name") else str(batch_job.state)
        if state not in BATCH_DONE_STATES:
            return BatchStatus(state=state, done=False)
        if state != "JOB_STATE_SUCCEEDED":
            return BatchStatus(state=state, done=True)
        inlined = batch_job.dest.inlined_responses if batch_job.dest else None
        return BatchStatus(state=state, done=True, succeeded=True,
                           results=tuple(_batch_item_result(r) for r in inlined or ()))

    def release(self) -> None:
        left = RELEASE_SECONDS
        for tried, gemini_file in enumerate(self._uploaded):
            if left < MIN_DEADLINE_SECONDS:
                logger.warning(f"Gemini 一直沒有回應，{len(self._uploaded) - tried} 個檔案沒有清理，"
                               "Google 會在上傳 48 小時後自動刪除")
                break
            started = self._clock()
            try:
                self._client.files.delete(name=gemini_file.name, config=types.DeleteFileConfig(
                    http_options=time_limit(min(left, QUERY_SECONDS))))
                logger.info(f"已從 Gemini API 清理檔案: {gemini_file.name}")
            except Exception as e:
                left -= self._clock() - started
                logger.warning(f"清理 Gemini 檔案 {gemini_file.name} 失敗: {e}")
        self._uploaded.clear()
