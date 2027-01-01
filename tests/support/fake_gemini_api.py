"""真的 google-genai 送請求，只有 Google 那一端是假的：看得到實際送出什麼。"""

from __future__ import annotations

import itertools
import json
from typing import Any, Dict, List, Optional

import httpx
from google import genai
from google.genai import types

_ANSWER = {
    "candidates": [{"content": {"role": "model", "parts": [{"text": "[00:01.00]こんにちは"}]},
                    "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200, "totalTokenCount": 1200},
}


def _line(request: httpx.Request) -> str:
    return f"{request.method} {request.url.path}"


def _file(path: str, state: str) -> Dict[str, Any]:
    name = f"files/{path.rsplit('/', 1)[1]}"
    return {"name": name, "mimeType": "audio/wav", "state": state,
            "uri": f"https://generativelanguage.googleapis.com/v1beta/{name}"}


class FakeGeminiApi:
    def __init__(self) -> None:
        self.requests: List[httpx.Request] = []
        self.silent: Optional[str] = None
        self._ids = itertools.count(1)

    def client(self) -> genai.Client:
        return genai.Client(api_key="not-a-key", http_options=types.HttpOptions(
            httpx_client=httpx.Client(transport=httpx.MockTransport(self))))

    def sent_to(self, ending: str) -> List[Dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests
                if request.url.path.endswith(ending)]

    def limits(self, what: str) -> List[float]:
        return [request.extensions["timeout"]["read"] for request in self.requests if what in _line(request)]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if self.silent and self.silent in _line(request):
            assert request.extensions["timeout"]["read"], "沒有時限的請求會一直等下去"
            raise httpx.ReadTimeout("The read operation timed out", request=request)
        if request.method == "DELETE":
            return httpx.Response(200, json={})
        if path == "/upload/v1beta/files":
            return httpx.Response(200, json={}, headers={
                "X-Goog-Upload-Status": "active",
                "X-Goog-Upload-URL": f"{request.url.copy_with(query=None)}/{next(self._ids)}"})
        if path.startswith("/upload/"):
            if "finalize" not in request.headers["X-Goog-Upload-Command"]:
                return httpx.Response(200, headers={"X-Goog-Upload-Status": "active"})
            return httpx.Response(200, headers={"X-Goog-Upload-Status": "final"},
                                  json={"file": _file(path, "PROCESSING")})
        if path.startswith("/v1beta/files/"):
            return httpx.Response(200, json=_file(path, "ACTIVE"))
        if path.endswith(":generateContent"):
            return httpx.Response(200, json=_ANSWER)
        if path.endswith(":batchGenerateContent") or path.startswith("/v1beta/batches/"):
            return httpx.Response(200, json={"name": "batches/1", "metadata": {"state": "BATCH_STATE_PENDING"}})
        raise AssertionError(f"假的 Gemini 不認得這個請求：{request.method} {path}")
