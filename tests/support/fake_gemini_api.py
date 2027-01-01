"""真的 google-genai 送請求，只有 Google 那一端是假的：看得到實際送出什麼。"""

from __future__ import annotations

import itertools
import json
from typing import Any, Dict, List

import httpx
from google import genai
from google.genai import types

_ANSWER = {
    "candidates": [{"content": {"role": "model", "parts": [{"text": "[00:01.00]こんにちは"}]},
                    "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200, "totalTokenCount": 1200},
}


class FakeGeminiApi:
    def __init__(self) -> None:
        self.requests: List[httpx.Request] = []
        self._ids = itertools.count(1)

    def client(self) -> genai.Client:
        return genai.Client(api_key="not-a-key", http_options=types.HttpOptions(
            httpx_client=httpx.Client(transport=httpx.MockTransport(self))))

    def sent_to(self, ending: str) -> List[Dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests
                if request.url.path.endswith(ending)]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/upload/v1beta/files":
            return httpx.Response(200, json={}, headers={
                "X-Goog-Upload-Status": "active",
                "X-Goog-Upload-URL": f"{request.url.copy_with(query=None)}/{next(self._ids)}"})
        if path.startswith("/upload/"):
            name = f"files/{path.rsplit('/', 1)[1]}"
            return httpx.Response(200, headers={"X-Goog-Upload-Status": "final"}, json={"file": {
                "name": name, "mimeType": "audio/wav", "state": "ACTIVE",
                "uri": f"https://generativelanguage.googleapis.com/v1beta/{name}"}})
        if path.endswith(":generateContent"):
            return httpx.Response(200, json=_ANSWER)
        if path.endswith(":batchGenerateContent"):
            return httpx.Response(200, json={"name": "batches/1", "metadata": {"state": "BATCH_STATE_PENDING"}})
        raise AssertionError(f"假的 Gemini 不認得這個請求：{request.method} {path}")
