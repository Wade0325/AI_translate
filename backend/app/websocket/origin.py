"""瀏覽器的 WebSocket 不受同源政策限制，也沒有 CORS 預檢：任何網站的頁面都能連。

- 在 CORS 允許清單（``CORS_ALLOWED_ORIGINS``）內 → 放行。Docker 模式開發時，Vite proxy 會把 Host 改成後端位址、
  Origin 原封不動，靠這條放行
- 沒有 Origin 標頭：非瀏覽器客戶端（瀏覽器一定會帶），放行
"""

from __future__ import annotations

from typing import Iterable, Optional
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from app.utils.logger import setup_logger

logger = setup_logger(__name__)

_DEFAULT_PORTS = {"http": 80, "https": 443}
_WS_TO_HTTP = {"ws": "http", "wss": "https", "http": "http", "https": "https"}


def _normalize(origin: str) -> str:
    return origin.strip().rstrip("/").lower()


def _origin_tuple(origin: str) -> Optional[tuple[str, str, int]]:
    try:
        parts = urlsplit(origin.strip())
        scheme = parts.scheme.lower()
        if scheme not in _DEFAULT_PORTS or not parts.hostname:
            return None
        return scheme, parts.hostname.lower(), parts.port or _DEFAULT_PORTS[scheme]
    except ValueError:  # port 不是數字或超出範圍
        return None


def _server_tuple(host: str, ws_scheme: str) -> Optional[tuple[str, str, int]]:
    scheme = _WS_TO_HTTP.get(ws_scheme.lower())
    if scheme is None:
        return None
    try:
        parts = urlsplit(f"//{host.strip()}")
        if not parts.hostname:
            return None
        return scheme, parts.hostname.lower(), parts.port or _DEFAULT_PORTS[scheme]
    except ValueError:
        return None


def is_origin_allowed(
    origin: Optional[str],
    host: Optional[str],
    scheme: str,
    allowed_origins: Iterable[str],
) -> bool:
    if origin is None:
        return True
    if _normalize(origin) in {_normalize(o) for o in allowed_origins}:
        return True
    origin_tuple = _origin_tuple(origin)
    if origin_tuple is None or not host:
        return False
    return origin_tuple == _server_tuple(host, scheme)


class WebSocketOriginMiddleware:
    def __init__(self, app: ASGIApp, allowed_origins: Iterable[str] = ()):
        self.app = app
        self.allowed_origins = [_normalize(o) for o in allowed_origins]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if not is_origin_allowed(origin, headers.get("host"),
                                     scope.get("scheme", "ws"), self.allowed_origins):
                logger.warning(
                    f"拒絕來源不符的 WebSocket 連線: origin={origin!r} "
                    f"host={headers.get('host')!r} path={scope.get('path')}")
                await WebSocketClose(code=1008)(scope, receive, send)
                return
        await self.app(scope, receive, send)
