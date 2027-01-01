from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple, Union

import httpx
from google.genai import errors, types

from app.provider.google.provider import GeminiProvider


def _error(cls, code: int, status: str, message: str, *,
           retry_delay: Optional[str] = None, retry_after: Optional[str] = None):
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
    # https://aistudio.google.com/docs/whats-new-gemini-4-hydrogen
    "gemini-4-hydrogen": frozenset({"LOW", "MEDIUM", "HIGH", "XHIGH"}),
    # https://ai.google.dev/gemini-api/docs/generate-content/whats-new-gemini-3.8
    "gemini-3.8-flash": frozenset({"LOW", "MEDIUM", "HIGH"}),
    # 文件沒有 low
    # https://ai.google.dev/gemini-api/docs/generate-content/whats-new-gemini-3.6
    "gemini-3.5-flash-lite": frozenset({"MINIMAL", "MEDIUM", "HIGH"}),
}
"""用字串而不是 ``types.ThinkingLevel``：google-genai 2.6.0 的列舉還沒有 Hydrogen 的 xhigh。"""


def _thinking_level(model: str, config: Optional[types.GenerateContentConfig]) -> Optional[str]:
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
    return _error(errors.ServerError, 503, "UNAVAILABLE", "The model is overloaded.",
                  retry_delay=retry_delay, retry_after=retry_after)


def rate_limited(*, retry_delay: Optional[str] = None,
                 retry_after: Optional[str] = None) -> errors.ClientError:
    return _error(errors.ClientError, 429, "RESOURCE_EXHAUSTED", "Resource has been exhausted.",
                  retry_delay=retry_delay, retry_after=retry_after)


def server_error(code: int = 500, status: str = "INTERNAL") -> errors.ServerError:
    return _error(errors.ServerError, code, status, "An internal error has occurred.")


def disconnected() -> httpx.TransportError:
    return httpx.RemoteProtocolError("Server disconnected without sending a response.")


def invalid_argument(message: str = "Request contains an invalid argument.") -> errors.ClientError:
    return _error(errors.ClientError, 400, "INVALID_ARGUMENT", message)


@dataclass
class Reply:
    text: str = "[00:01.00]こんにちは"
    input_tokens: int = 1000
    output_tokens: int = 200
    served: Optional[str] = None
    finish_reason: Optional[types.FinishReason] = None
    model_version: Optional[str] = None


@dataclass
class Blocked:
    reason: types.BlockedReason = types.BlockedReason.PROHIBITED_CONTENT


Outcome = Union[Reply, Blocked, Exception]

BatchOutcome = Union[Reply, Blocked, types.JobError]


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
        self.processing_polls = 0
        self.processing_fails = False
        self.failing: Dict[str, Exception] = {}
        self.silent: Set[str] = set()
        self.answer_seconds = 0.0
        self.waited = 0.0
        self.replies: List[Outcome] = []
        self.generated: List[str] = []
        self.thinking: List[Tuple[str, Optional[str]]] = []
        self.overloaded: Set[str] = set()
        self.tier_header = True
        self.batch_states: List[Union[str, BaseException]] = ["JOB_STATE_SUCCEEDED"]
        self.batch_answered_early = 0
        self.batch_outcomes: Dict[int, BatchOutcome] = {}
        self.prompts: List[str] = []
        self.display_names: List[Optional[str]] = []
        self._ids = itertools.count(1)
        self._polls_left: Dict[str, int] = {}
        self._jobs: Dict[str, _Job] = {}

    def _check(self, operation: str, config: Any = None) -> None:
        if operation in self.silent:
            self.waited += _time_limit(config)
            raise httpx.ReadTimeout("The read operation timed out")
        self.waited += self.answer_seconds
        if operation in self.failing:
            raise self.failing[operation]


def _time_limit(config: Any) -> float:
    options = config.http_options if config else None
    return options.timeout / 1000 if options and options.timeout else math.inf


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

    def get(self, *, name: str, config: Optional[types.GetFileConfig] = None) -> types.File:
        self._client._check("files.get", config)
        stored = self._client.stored[name]
        left = self._client._polls_left[name] - 1
        self._client._polls_left[name] = left
        if left <= 0 and stored.state == types.FileState.PROCESSING:
            stored.state = (types.FileState.FAILED if self._client.processing_fails
                            else types.FileState.ACTIVE)
        return stored.model_copy()

    def delete(self, *, name: str, config: Optional[types.DeleteFileConfig] = None) -> None:
        self._client._check("files.delete", config)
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


def _prompt_of(request: types.InlinedRequest) -> str:
    return next(p.text for p in request.contents[0].parts if p.text)


@dataclass
class _Job:
    model: str
    requests: List[types.InlinedRequest]
    responses: List[types.InlinedResponse] = field(default_factory=list)
    polls: int = 0


class _Batches:
    def __init__(self, client: FakeGenaiClient):
        self._client = client

    def create(self, *, model: str, src: List[Any], config: Any = None) -> types.BatchJob:
        config = types.CreateBatchJobConfig.model_validate(config or {})
        self._client._check("batches.create", config)
        requests = [types.InlinedRequest.model_validate(r) for r in src]
        levels = [_thinking_level(model, request.config) for request in requests]
        self._client.thinking.extend((model, level) for level in levels)
        self._client.prompts.extend(_prompt_of(request) for request in requests)
        name = f"batches/{next(self._client._ids)}"
        job = self._client._jobs[name] = _Job(model, requests)
        self._answer(job, self._client.batch_answered_early)
        return types.BatchJob(name=name, display_name=config.display_name, model=model,
                              state=types.JobState.JOB_STATE_PENDING)

    def get(self, *, name: str, config: Optional[types.GetBatchJobConfig] = None) -> types.BatchJob:
        self._client._check("batches.get", config)
        states = self._client.batch_states
        job = self._client._jobs[name]
        answer = states[min(job.polls, len(states) - 1)]
        job.polls += 1
        if isinstance(answer, BaseException):
            raise answer
        state = types.JobState(answer)
        dest = None
        if state == types.JobState.JOB_STATE_SUCCEEDED:
            self._answer(job, len(job.requests))
            dest = types.BatchJobDestination(inlined_responses=job.responses)
        return types.BatchJob(name=name, state=state, dest=dest)

    def _answer(self, job: _Job, count: int) -> None:
        for index in range(len(job.responses), count):
            job.responses.append(self._respond(index, job.requests[index], job.model))

    def _respond(self, index: int, request: types.InlinedRequest, model: str) -> types.InlinedResponse:
        prompt = _prompt_of(request)
        uri = next(p.file_data.file_uri for p in request.contents[0].parts if p.file_data)
        if not any(f.uri == uri for f in self._client.stored.values()):
            return types.InlinedResponse(error=types.JobError(code=5, message=f"File {uri} not found."))
        outcome = self._client.batch_outcomes.get(index, Reply(text=f"[00:00.00]{prompt}"))
        if isinstance(outcome, types.JobError):
            return types.InlinedResponse(error=outcome)
        return types.InlinedResponse(response=_response(outcome, None, model))


class GeminiWithFakeClient:
    info = GeminiProvider.info

    def __init__(self, genai: FakeGenaiClient):
        self._genai = genai
        self.sleep = lambda seconds: None

    def capabilities(self):
        return GeminiProvider.capabilities()

    def __call__(self, model: str, api_key: str, *, device: Optional[str] = None) -> GeminiProvider:
        return GeminiProvider(model, api_key, client=self._genai, sleep=lambda s: self.sleep(s), device=device)
