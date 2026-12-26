"""回應的樣子照 Strata 的原始碼（v0.2.30，terminal/serve/）。"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Union

import httpx

from app.language_model.strata import StrataLanguageModel

ADDRESS = "http://127.0.0.1:8080"

HttpReply = Union[tuple[int, Any], tuple[int, Any, dict[str, str]]]

RELEASED: HttpReply = (200, {"status": "unloaded"})
BUSY: HttpReply = (409, {"status": "busy"})


def chat_reply(content: str) -> HttpReply:
    return 200, {
        "id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": "qwen4-35b-a3b",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}}


def error_reply(status: int, message: str) -> HttpReply:
    return status, {"error": {"type": "invalid_request_error", "message": message}}


def refused_format(message: str) -> HttpReply:
    return 502, {"error": {"type": "structured_output_failed", "code": "structured_output_failed",
                           "message": message}}


class FakeStrata:
    def __init__(self, *replies: HttpReply | Exception):
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        status, content, *headers = reply
        body = {"text" if isinstance(content, str) else "json": content}
        return httpx.Response(status, headers=headers[0] if headers else None, **body)

    @property
    def bodies(self) -> list[dict]:
        return [json.loads(request.content) for request in self.requests]

    def model(self, name: str = "qwen4-35b-a3b", address: str = ADDRESS) -> StrataLanguageModel:
        return StrataLanguageModel(address, name, transport=httpx.MockTransport(self))


PATIENCE = 5


class SilentStrata:
    def __init__(self):
        self.received = 0
        self.dropped = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.received += 1
        try:
            await asyncio.sleep(PATIENCE)
        except asyncio.CancelledError:
            self.dropped += 1
            raise
        raise AssertionError("沒有人取消")

    def model(self) -> StrataLanguageModel:
        return StrataLanguageModel(ADDRESS, "", transport=httpx.MockTransport(self))
