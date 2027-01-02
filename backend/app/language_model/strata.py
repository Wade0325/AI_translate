"""`Strata <https://github.com/Niko1221/Strata>`_（v0.2.30，terminal/serve/）：

- 問它會讓它載入語言模型（81～86 秒），問有沒有開不會。一次收完的回覆，寫完之前沒有任何回應。
- 固定的格式只寫進提示詞，寫完才檢查；不合格時回 502，不會自己重問。
- 正在回覆、有請求排隊或正在載入時，請它讓出會收到 409，不會打斷它們。
- 它預設留著每一次的對話，給下一次接著用；記憶體放不下的寫到硬碟。會議的內容不該留在那裡，
  所以每次都寫明 ``strata_checkpoint: false``。
- 剛打開時，預設先載入完才開始聽埠：那段時間和沒有開一樣，連不上。

它的回應，以及 httpx 與 pydantic 的例外，都可能帶著會議的內容。
"""

from __future__ import annotations

import asyncio
import random
import ssl
import time
from contextlib import suppress
from typing import Any, Callable, Coroutine, Optional, Sequence, TypeVar

import httpx

from app.core.error_codes import ErrorCode, TaskFailedError
from app.language_model import (
    Format, LanguageModelCancelled, LanguageModelNotOpen, LanguageModelNotReleased, Message, Reply)
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

T = TypeVar("T")

SAMPLING = {
    "temperature": 0.7,
    "top_p": 0.8,
    "top_k": 20,
    "min_p": 0,
    "presence_penalty": 0,
    "frequency_penalty": 0,
    "repetition_penalty": 1,
}
"""沒寫的，Strata 會用它自己的，使用者在 Strata 的聊天頁改的也算。

前四項是 Qwen4 關掉思考時的建議值；它另外建議 ``presence_penalty`` 1.5，這裡不扣重複：
JSON 的欄位名與片段編號本來就會重複。
"""

REPLY_LIMITS = (8192, 32768)
"""問一次與重問時最多寫幾個 token。平常一塊寫 4,200～6,500 個，內容密的超過 14,000 個；沒寫完時 Strata 也回 502。"""

SEEDS = range(1, 2**31)
"""每次都換：種子相同時，壞掉的回覆會原樣再來一次。沒給種子時 Strata 固定用 0。"""

CONNECT_SECONDS = 0.5
"""Windows 連一個沒有人聽的埠時，約兩秒才拒絕。

位址寫 ``localhost`` 時先試 ``::1``、0.25 秒後加試 ``127.0.0.1``；要比 0.25 秒長。
"""

REPLY_SECONDS = 600

IS_OPEN_SECONDS = 5

UNLOAD_SECONDS = 90
"""它收下之後最久要 67 秒：結束引擎 45 秒，再結束圖片的部分 20 秒，加上收尾 2 秒。"""

RELEASE_WAIT_SECONDS = 300

RELEASE_RETRY_SECONDS = 1

CANCEL_CHECK_SECONDS = 0.2


class StrataLanguageModel:
    def __init__(self, address: str, model: str,
                 *, transport: Optional[httpx.AsyncBaseTransport] = None):
        self._address = address.rstrip("/").removesuffix("/v1")
        self._model = model
        self._transport = transport

    def ask(self, messages: Sequence[Message], reply_format: type[Format], *,
            cancelled: Callable[[], bool]) -> Reply[Format]:
        request = self._chat_request(messages, reply_format)
        for limit in REPLY_LIMITS:
            response = _run(self._post(
                "/v1/chat/completions", {**request, "max_tokens": limit, "seed": random.choice(SEEDS)},
                REPLY_SECONDS), cancelled)
            reply = _checked(response, reply_format)
            if reply is not None:
                return reply
            if limit != REPLY_LIMITS[-1]:
                logger.warning("語言模型回覆的格式不對，重問一次")
        raise TaskFailedError(ErrorCode.LANGUAGE_MODEL_BAD_ANSWER, "重問一次，格式還是不對")

    def is_open(self) -> bool:
        return asyncio.run(self._responds())

    def release(self, *, cancelled: Callable[[], bool]) -> None:
        with suppress(LanguageModelCancelled):
            _run(self._until_released(), cancelled)

    def _chat_request(self, messages: Sequence[Message], reply_format: type[Format]) -> dict[str, Any]:
        return {
            **({"model": self._model} if self._model else {}),
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "reply", "schema": reply_format.model_json_schema()},
            },
            "reasoning_effort": "none",
            **SAMPLING,
            "stream": False,
            "strata_checkpoint": False,
        }

    async def _responds(self) -> bool:
        async with self._client(IS_OPEN_SECONDS) as client:
            try:
                await client.get("/v1/models")
            except httpx.HTTPError:
                return False
        return True

    async def _until_released(self) -> None:
        started = time.monotonic()
        waiting = False
        while True:
            try:
                response = await self._post("/unload", {}, UNLOAD_SECONDS)
            except LanguageModelNotOpen:
                return
            except TaskFailedError as e:
                raise LanguageModelNotReleased(e.failure.detail) from None
            if response.status_code != httpx.codes.CONFLICT:
                break
            waited = time.monotonic() - started
            if waited >= RELEASE_WAIT_SECONDS:
                raise LanguageModelNotReleased(f"正在使用中，等了 {waited:.0f} 秒")
            if not waiting:
                waiting = True
                logger.info(f"語言模型正在使用中，等它讓出顯示卡，最多 {RELEASE_WAIT_SECONDS} 秒")
            await asyncio.sleep(RELEASE_RETRY_SECONDS)
        kept = _why_kept(response)
        if kept is not None:
            raise LanguageModelNotReleased(kept)

    async def _post(self, path: str, body: dict[str, Any], seconds: float) -> httpx.Response:
        failure: Exception
        async with self._client(seconds) as client:
            try:
                return await client.post(path, json=body)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                failure = LanguageModelNotOpen()
            except httpx.TimeoutException:
                failure = _failed(f"{seconds:g} 秒沒有回應")
            except httpx.HTTPError:
                failure = _failed("連線中斷")
            except Exception as e:
                failure = _failed(f"送不出去（{type(e).__name__}）")
        raise failure

    def _client(self, seconds: float) -> httpx.AsyncClient:
        """``verify`` 給空的設定（誰的憑證都不信任）：只連 http，用不到憑證，而預設每次都載入整份 CA 憑證，
        要 0.2 秒。
        """
        return httpx.AsyncClient(
            base_url=self._address, trust_env=False, follow_redirects=False,
            verify=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
            timeout=httpx.Timeout(seconds, connect=CONNECT_SECONDS), transport=self._transport)


def _run(work: Coroutine[Any, Any, T], cancelled: Callable[[], bool]) -> T:
    return asyncio.run(_until_cancelled(work, cancelled))


async def _until_cancelled(work: Coroutine[Any, Any, T], cancelled: Callable[[], bool]) -> T:
    task = asyncio.create_task(work)
    try:
        while not cancelled():
            done, _ = await asyncio.wait({task}, timeout=CANCEL_CHECK_SECONDS)
            if done:
                return task.result()
    finally:
        # 它的例外也在這裡收走，不然 asyncio 會自己把例外原文寫出來
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    raise LanguageModelCancelled()


_SETTINGS_REFUSED = (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN, httpx.codes.NOT_FOUND)


def _checked(response: httpx.Response, reply_format: type[Format]) -> Optional[Reply[Format]]:
    status = response.status_code
    if status == httpx.codes.BAD_GATEWAY:
        return None
    if status in _SETTINGS_REFUSED:
        raise TaskFailedError(ErrorCode.LANGUAGE_MODEL_SETTINGS, f"HTTP {status}")
    if status != httpx.codes.OK:
        raise _failed(f"HTTP {status}")
    written = _read(response)
    if written is None:
        raise _failed(_UNREADABLE)
    raw, model = written
    try:
        value = reply_format.model_validate_json(raw)
    except Exception:
        return None
    return Reply(value, raw, model)


_UNREADABLE = "看不懂它的回應"


def _read(response: httpx.Response) -> Optional[tuple[str, str]]:
    try:
        body = response.json()
        return body["choices"][0]["message"]["content"] or "", str(body["model"])
    except (ValueError, LookupError, TypeError):
        return None


def _why_kept(response: httpx.Response) -> Optional[str]:
    if response.status_code != httpx.codes.OK:
        return f"HTTP {response.status_code}"
    try:
        status = response.json()["status"]
    except (ValueError, LookupError, TypeError):
        return _UNREADABLE
    if status in ("unloaded", "not loaded"):
        return None
    return "它不支援讓出" if status == "unsupported" else _UNREADABLE


def _failed(detail: str) -> TaskFailedError:
    return TaskFailedError(ErrorCode.LANGUAGE_MODEL_FAILED, detail)
