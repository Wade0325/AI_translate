"""假的 google-genai 用戶端：只實作 Gemini 轉接器用到的 files、models 與 batches。

回傳真的 ``google.genai.types`` 物件、拋真的 ``google.genai.errors``，行為照 Gemini API：

- 上傳的檔案處理完（ACTIVE）才能拿來轉錄，還在處理中就回 400；
- 回應的 header ``x-gemini-service-tier`` 是實際用到的處理模式；
- 回應寫明產生它的模型版本（``model_version``），沒有另外指定時是請求的模型名稱；
- 批次每查一次就往下一個狀態走；成功結束時，每個請求一份回應，順序和送出時相同。
  沒有另外指定的請求，回應的文字是 ``[00:00.00]<這個請求的提示詞>``；
  送出時請求引用的檔案不在遠端，那個請求回錯誤。

- 每個模型只接受官方文件列出的思考層級（:data:`THINKING_LEVELS`），其他層級與 ``thinking_budget``
  一律回 400；不認得的模型直接讓測試失敗。

測試從 ``stored`` 看遠端還留著哪些檔案，從 ``prompts`` 看收到了哪些提示詞，從 ``generated`` 看
送出了哪些生成請求（Gemini 照次收費），從 ``thinking`` 看每個請求的模型與思考層級，從
``display_names`` 看上傳的檔案叫什麼名稱。
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple, Union

import httpx
from google.genai import errors, types


def _error(cls, code: int, status: str, message: str, *,
           retry_delay: Optional[str] = None, retry_after: Optional[str] = None):
    """``retry_delay`` 是錯誤內容裡 RetryInfo 建議的等待（例如 ``"37s"``），``retry_after`` 是回應的
    Retry-After 標頭；兩者都是 Gemini 建議等多久再重試的方式。"""
    error: Dict[str, Any] = {"code": code, "message": message, "status": status}
    if retry_delay is not None:
        # 和 Gemini 配額用完時一樣，RetryInfo 排在配額說明後面
        error["details"] = [
            {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
             "violations": [{"quotaMetric": "generativelanguage.googleapis.com/generate_content"}]},
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay},
        ]
    response = httpx.Response(code, headers={"Retry-After": retry_after}) if retry_after else None
    return cls(code, {"error": error}, response)


THINKING_LEVELS: Dict[str, FrozenSet[str]] = {
    # Gemini 4 Hydrogen：low、medium、high（預設）、xhigh，minimal 回錯誤
    # （https://aistudio.google.com/docs/whats-new-gemini-4-hydrogen）
    "gemini-4-hydrogen": frozenset({"LOW", "MEDIUM", "HIGH", "XHIGH"}),
    # Gemini 3.8 Flash：low、medium（預設）、high，minimal 回錯誤
    # （https://ai.google.dev/gemini-api/docs/generate-content/whats-new-gemini-3.8）
    "gemini-3.8-flash": frozenset({"LOW", "MEDIUM", "HIGH"}),
    # Gemini 3.5 Flash-Lite：minimal（預設）、medium、high，文件沒有 low
    # （https://ai.google.dev/gemini-api/docs/generate-content/whats-new-gemini-3.6）
    "gemini-3.5-flash-lite": frozenset({"MINIMAL", "MEDIUM", "HIGH"}),
}
"""每個模型接受的思考層級（``thinking_level``），照 Google 官方文件（2026-12-08 查，#393）。用字串而不是
``types.ThinkingLevel``：google-genai 2.6.0 的列舉還沒有 Hydrogen 的 xhigh。

文件沒寫的層級當成不支援，寧可擋下。這張表記的是 Gemini API 怎麼回應，和產品選哪個層級（轉接器的
模型清單）是兩份來源：產品選了文件沒列的層級，或新增模型時沒照文件補上這裡，測試就會失敗。
"""


def _thinking_level(model: str, config: Optional[types.GenerateContentConfig]) -> Optional[str]:
    """照 Gemini API 檢查請求的思考設定，回傳送出的思考層級（沒有指定時是 None）。

    Raises:
        AssertionError: 不認得的模型：照官方文件在 :data:`THINKING_LEVELS` 補上它接受的層級。
        errors.ClientError: 400，``thinking_budget`` 或這個模型不支援的思考層級。
    """
    assert model in THINKING_LEVELS, (
        f"假的 google-genai 用戶端不認得模型 {model}：照官方文件在 tests/support/fake_genai.py 的 "
        "THINKING_LEVELS 補上它接受的思考層級")
    thinking = config.thinking_config if config else None
    if thinking is None:
        return None
    if thinking.thinking_budget is not None:
        raise invalid_argument(f"thinking_budget is not supported for {model}. Use thinking_level.")
    level = thinking.thinking_level.value if thinking.thinking_level else None
    if level is not None and level not in THINKING_LEVELS[model]:
        raise invalid_argument(f"Thinking level {level} is not supported for {model}.")
    return level


def unavailable(*, retry_delay: Optional[str] = None,
                retry_after: Optional[str] = None) -> errors.ServerError:
    """503：模型超載，可以重試。"""
    return _error(errors.ServerError, 503, "UNAVAILABLE", "The model is overloaded.",
                  retry_delay=retry_delay, retry_after=retry_after)


def rate_limited(*, retry_delay: Optional[str] = None,
                 retry_after: Optional[str] = None) -> errors.ClientError:
    """429：配額用完，可以重試。"""
    return _error(errors.ClientError, 429, "RESOURCE_EXHAUSTED", "Resource has been exhausted.",
                  retry_delay=retry_delay, retry_after=retry_after)


def invalid_argument(message: str = "Request contains an invalid argument.") -> errors.ClientError:
    """400：重試也不會好。"""
    return _error(errors.ClientError, 400, "INVALID_ARGUMENT", message)


@dataclass
class Reply:
    """一次成功的回應。"""

    text: str = "[00:01.00]こんにちは"
    input_tokens: int = 1000
    output_tokens: int = 200
    served: Optional[str] = None
    """實際用到的處理模式；None 表示照請求的處理模式。"""
    finish_reason: Optional[types.FinishReason] = None
    """模型為什麼停止產生；例如 SAFETY、RECITATION 時文字常常是空的。None 表示沒有寫。"""
    model_version: Optional[str] = None
    """回應寫明的模型版本；None 表示和請求的模型名稱相同。"""


@dataclass
class Blocked:
    """被安全機制阻擋：回應沒有 candidates。"""

    reason: types.BlockedReason = types.BlockedReason.PROHIBITED_CONTENT


Outcome = Union[Reply, Blocked, Exception]
"""generate_content 的一次結果：回應、被阻擋，或拋出這個例外。"""

BatchOutcome = Union[Reply, Blocked, types.JobError]
"""批次裡一個請求的結果：回應、被阻擋，或這個請求的錯誤。"""


def _response(outcome: Union[Reply, Blocked], tier: Optional[str],
              model: str) -> types.GenerateContentResponse:
    headers = {"x-gemini-service-tier": tier} if tier else {}
    if isinstance(outcome, Blocked):
        return types.GenerateContentResponse(
            prompt_feedback=types.GenerateContentResponsePromptFeedback(block_reason=outcome.reason),
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=100, total_token_count=100),
            sdk_http_response=types.HttpResponse(headers=headers),
            model_version=model,
        )
    return types.GenerateContentResponse(
        candidates=[types.Candidate(
            content=types.Content(role="model", parts=[types.Part(text=outcome.text)]),
            finish_reason=outcome.finish_reason)],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=outcome.input_tokens,
            candidates_token_count=outcome.output_tokens,
            total_token_count=outcome.input_tokens + outcome.output_tokens,
        ),
        sdk_http_response=types.HttpResponse(headers=headers),
        model_version=outcome.model_version or model,
    )


class FakeGenaiClient:
    def __init__(self) -> None:
        self.files = _Files(self)
        self.models = _Models(self)
        self.batches = _Batches(self)
        self.stored: Dict[str, types.File] = {}
        """遠端還留著的檔案，key 是檔名。"""
        self.processing_polls = 0
        """上傳之後還要再查幾次才處理完。"""
        self.processing_fails = False
        """處理的結果是 FAILED 而不是 ACTIVE。"""
        self.failing: Dict[str, Exception] = {}
        """操作名稱（例如 ``"files.upload"``）→ 這個操作每次都拋的錯。"""
        self.replies: List[Outcome] = []
        """generate_content 依序的結果；用完之後都回 ``Reply()``。"""
        self.generated: List[str] = []
        """每個送到 generate_content 的請求的處理模式（``"flex"``、``"standard"``），依送出順序。"""
        self.thinking: List[Tuple[str, Optional[str]]] = []
        """每個生成請求（generate_content 每次一個，送出的批次每個請求一個）的模型與思考層級
        （例如 ``("gemini-3.8-flash", "LOW")``；沒有指定層級時是 None），依送出順序。"""
        self.overloaded: Set[str] = set()
        """這些處理模式（``"flex"``、``"standard"``）的請求一律回 503。"""
        self.tier_header = True
        """回應帶不帶 ``x-gemini-service-tier``（google-genai 1.69 以前讀不到）。"""
        self.batch_states: List[str] = ["JOB_STATE_SUCCEEDED"]
        """每查一次批次依序回報的狀態，停在最後一個。"""
        self.batch_outcomes: Dict[int, BatchOutcome] = {}
        """批次裡第 i 個請求的結果；沒指定的照提示詞回應。"""
        self.prompts: List[str] = []
        """依序收到的提示詞：generate_content 每次一則，送出的批次每個請求一則。"""
        self.display_names: List[Optional[str]] = []
        """依序上傳的檔案的名稱（``display_name``）；遠端檔刪掉之後也留著。"""
        self._ids = itertools.count(1)
        self._polls_left: Dict[str, int] = {}
        self._jobs: Dict[str, List[types.InlinedResponse]] = {}
        self._job_polls: Dict[str, int] = {}

    def _check(self, operation: str) -> None:
        if operation in self.failing:
            raise self.failing[operation]


class _Files:
    def __init__(self, client: FakeGenaiClient):
        self._client = client

    def upload(self, *, file: Any, config: Dict[str, Any]) -> types.File:
        self._client._check("files.upload")
        self._client.display_names.append(config.get("display_name"))
        name = f"files/{next(self._client._ids)}"
        processing = self._client.processing_polls > 0
        uploaded = types.File(
            name=name,
            display_name=config.get("display_name"),
            mime_type=config.get("mime_type"),
            size_bytes=len(file.read()),
            uri=f"https://generativelanguage.googleapis.com/v1beta/{name}",
            state=types.FileState.PROCESSING if processing else types.FileState.ACTIVE,
        )
        self._client.stored[name] = uploaded
        self._client._polls_left[name] = self._client.processing_polls
        return uploaded.model_copy()

    def get(self, *, name: str) -> types.File:
        self._client._check("files.get")
        stored = self._client.stored[name]
        left = self._client._polls_left[name] - 1
        self._client._polls_left[name] = left
        if left <= 0 and stored.state == types.FileState.PROCESSING:
            stored.state = (types.FileState.FAILED if self._client.processing_fails
                            else types.FileState.ACTIVE)
        return stored.model_copy()

    def delete(self, *, name: str) -> None:
        self._client._check("files.delete")
        if self._client.stored.pop(name, None) is None:
            raise _error(errors.ClientError, 404, "NOT_FOUND", f"File {name} not found.")


class _Models:
    def __init__(self, client: FakeGenaiClient):
        self._client = client

    def generate_content(self, *, model: str, contents: List[Any],
                         config: types.GenerateContentConfig) -> types.GenerateContentResponse:
        level = _thinking_level(model, config)
        tier = "flex" if config.service_tier == "flex" else "standard"
        self._client.thinking.append((model, level))
        self._client.generated.append(tier)
        self._client.prompts.extend(part for part in contents if isinstance(part, str))
        for part in contents:
            if isinstance(part, types.File):
                stored = self._client.stored.get(part.name or "")
                if stored is None or stored.state != types.FileState.ACTIVE:
                    raise _error(errors.ClientError, 400, "FAILED_PRECONDITION",
                                 f"The File {part.name} is not in an ACTIVE state.")
        if tier in self._client.overloaded:
            raise unavailable()
        outcome = self._client.replies.pop(0) if self._client.replies else Reply()
        if isinstance(outcome, Exception):
            raise outcome
        served = outcome.served if isinstance(outcome, Reply) and outcome.served else tier
        return _response(outcome, served if self._client.tier_header else None, model)


class _Batches:
    def __init__(self, client: FakeGenaiClient):
        self._client = client

    def create(self, *, model: str, src: List[Any], config: Any = None) -> types.BatchJob:
        self._client._check("batches.create")
        # SDK 收 InlinedRequest 或同樣形狀的 dict；思考設定不對的話整批送不出去
        requests = [types.InlinedRequest.model_validate(r) for r in src]
        levels = [_thinking_level(model, request.config) for request in requests]
        self._client.thinking.extend((model, level) for level in levels)
        name = f"batches/{next(self._client._ids)}"
        # 檔案在送出時就要在遠端
        self._client._jobs[name] = [self._respond(i, request, model)
                                    for i, request in enumerate(requests)]
        self._client._job_polls[name] = 0
        config = types.CreateBatchJobConfig.model_validate(config or {})
        return types.BatchJob(name=name, display_name=config.display_name, model=model,
                              state=types.JobState.JOB_STATE_PENDING)

    def get(self, *, name: str) -> types.BatchJob:
        self._client._check("batches.get")
        states = self._client.batch_states
        polls = self._client._job_polls[name]
        self._client._job_polls[name] = polls + 1
        state = types.JobState(states[min(polls, len(states) - 1)])
        dest = None
        if state == types.JobState.JOB_STATE_SUCCEEDED:
            dest = types.BatchJobDestination(inlined_responses=self._client._jobs[name])
        return types.BatchJob(name=name, state=state, dest=dest)

    def _respond(self, index: int, request: types.InlinedRequest, model: str) -> types.InlinedResponse:
        parts = request.contents[0].parts
        prompt = next(p.text for p in parts if p.text)
        self._client.prompts.append(prompt)
        uri = next(p.file_data.file_uri for p in parts if p.file_data)
        if not any(f.uri == uri for f in self._client.stored.values()):
            return types.InlinedResponse(error=types.JobError(code=5, message=f"File {uri} not found."))
        outcome = self._client.batch_outcomes.get(index, Reply(text=f"[00:00.00]{prompt}"))
        if isinstance(outcome, types.JobError):
            return types.InlinedResponse(error=outcome)
        return types.InlinedResponse(response=_response(outcome, None, model))
