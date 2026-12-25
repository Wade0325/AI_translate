"""假的 Strata：給 Strata 轉接器（app/language_model/strata.py）當傳輸用，不開埠、不連線（#442）。

回應的樣子照 Strata 的原始碼（v0.2.30，terminal/serve/）。只測轉接器時用它；其他測試用假的語言模型
（tests/support/fake_language_model.py）。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Union

import httpx

from app.language_model.strata import StrataLanguageModel

ADDRESS = "http://127.0.0.1:8080"

HttpReply = Union[tuple[int, Any], tuple[int, Any, dict[str, str]]]
"""一個回應：HTTP 狀態碼、內容（字串照原樣，其他寫成 JSON），以及要加的標頭。"""

RELEASED: HttpReply = (200, {"status": "unloaded"})
BUSY: HttpReply = (409, {"status": "busy"})
"""正在回覆、有請求在排隊，或正在載入：不會打斷它們（server.py 的 unload）。"""


def chat_reply(content: str) -> HttpReply:
    """回覆了一次請求（server_parts/openai_api.py 的 openai_collect）。"""
    return 200, {
        "id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": "qwen4-35b-a3b",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}}


def error_reply(status: int, message: str) -> HttpReply:
    """回報錯誤。"""
    return status, {"error": {"type": "invalid_request_error", "message": message}}


def refused_format(message: str) -> HttpReply:
    """自己檢查格式不過；訊息可能帶著語言模型寫的內容（structured.py 的 validated_json）。"""
    return 502, {"error": {"type": "structured_output_failed", "code": "structured_output_failed",
                           "message": message}}


class FakeStrata:
    """照順序給回應（或拋出 httpx 的例外），記下收到的請求；最後一個一直重複。"""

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
"""取消沒有作用時，等這麼多秒就算失敗；有作用時馬上就結束，不會等到這裡。"""


class SilentStrata:
    """收下請求就不再回應，例如正在載入；記下收到幾個請求、其中幾個的連線被關掉了。"""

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
