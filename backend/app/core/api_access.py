"""DNS rebinding 的請求，Host 是攻擊者的網域，瀏覽器卻當成同源，CORS 與 Origin 檢查都擋不住。
``/docs`` 與 ``/redoc``：開啟時會向 cdn.jsdelivr.net、fonts.googleapis.com 等第三方要資源（ADR-0005）。
"""

from __future__ import annotations

from typing import Optional, TypedDict

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import Settings
from app.utils.logger import setup_logger
from app.websocket.origin import WebSocketOriginMiddleware, is_origin_allowed

logger = setup_logger(__name__)

STANDALONE_HOSTS = ("127.0.0.1", "localhost")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

OWN_PAGE_FETCH_SITES = frozenset({"same-origin", "none"})

FOREIGN_WRITE_REFUSED = "只接受 Mimiji 自己的頁面送出的請求"


def write_refusal(headers: Headers, scheme: str) -> Optional[str]:
    """兩個標頭都沒有：不是瀏覽器送的（例如測試與指令），照常處理。瀏覽器送寫入請求一定帶 ``Origin``。"""
    site = headers.get("sec-fetch-site")
    if site is not None and site.strip().lower() not in OWN_PAGE_FETCH_SITES:
        return f"Sec-Fetch-Site={site.strip().lower()[:20]!r}"
    if not is_origin_allowed(headers.get("origin"), headers.get("host"), scheme, ()):
        return "Origin 和 Host 不同源"
    return None


class SameOriginWriteMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"].upper() not in SAFE_METHODS:
            reason = write_refusal(Headers(scope=scope), scope.get("scheme", "http"))
            if reason is not None:
                logger.warning(f"拒絕不是 app 自己的頁面送出的寫入請求: {scope['method']} "
                               f"{scope.get('path')!r}（{reason}）")
                await JSONResponse({"detail": FOREIGN_WRITE_REFUSED}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class ApiDocsUrls(TypedDict):
    docs_url: str | None
    redoc_url: str | None


def api_docs_urls(settings: Settings) -> ApiDocsUrls:
    if settings.is_standalone:
        return {"docs_url": None, "redoc_url": None}
    return {"docs_url": "/docs", "redoc_url": "/redoc"}


def restrict_access(app: FastAPI, settings: Settings) -> None:
    """後加的在外層，所以 Host 不對的請求最先被擋掉。"""
    if settings.is_standalone:
        app.add_middleware(SameOriginWriteMiddleware)
        app.add_middleware(WebSocketOriginMiddleware, allowed_origins=())
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(STANDALONE_HOSTS))
        return
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["DELETE", "GET", "POST", "PUT"],
        allow_headers=["*"],
    )
    app.add_middleware(WebSocketOriginMiddleware, allowed_origins=settings.cors_origins)
