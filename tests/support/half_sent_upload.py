"""TestClient 先收完整個內容才交給 app，做不出只傳到一半的上傳，所以直接呼叫 app。"""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from tests.support.synthetic_audio import synthetic_audio
from tests.support.waiting import TIMEOUT

_BOUNDARY = b"half-sent"


class HalfSentUpload:
    def __init__(self) -> None:
        content = synthetic_audio()
        self._body = (b"--" + _BOUNDARY + b'\r\nContent-Disposition: form-data; name="file"; filename="voice.wav"\r\n\r\n'
                      + content + b"\r\n--" + _BOUNDARY + b"--\r\n")
        self._half = len(content) // 2
        self._next: dict[str, Any] = {"type": "http.disconnect"}
        self._go_on = threading.Event()
        self._answer: list[dict[str, Any]] = []
        self.half_received = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._send_it()))
        self._thread.start()

    def finish(self) -> str:
        self._next = {"type": "http.request", "body": self._body[self._half:], "more_body": False}
        self.stop()
        start, body = self._answer
        assert start["status"] == 200, body
        return json.loads(body["body"])["filename"]

    def stop(self) -> None:
        self._go_on.set()
        self._thread.join(TIMEOUT)

    async def _send_it(self) -> None:
        from main import app

        first = [{"type": "http.request", "body": self._body[:self._half], "more_body": True}]

        async def receive() -> dict[str, Any]:
            if first:
                return first.pop()
            self.half_received.set()
            await asyncio.to_thread(self._go_on.wait, TIMEOUT)
            return self._next

        async def send(message: Any) -> None:
            self._answer.append(message)

        await app({
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": "/api/v1/upload", "raw_path": b"/api/v1/upload", "query_string": b"", "root_path": "",
            "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
            "headers": [(b"content-type", b"multipart/form-data; boundary=" + _BOUNDARY)],
        }, receive, send)


@contextmanager
def half_sent_upload() -> Iterator[HalfSentUpload]:
    """離開時還沒傳完的，就是中途斷線。"""
    upload = HalfSentUpload()
    try:
        assert upload.half_received.wait(TIMEOUT)
        yield upload
    finally:
        upload.stop()
