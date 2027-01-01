import math

import httpx
from google import genai
from google.genai import types

from app.schemas.schemas import ServiceStatus
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

QUERY_SECONDS = 30
ADDRESSES = 8
"""Google 的主機有 8 個 IPv4 位址（電腦有 IPv6 時再多 8 個），連不上時一個一個試，每個都等滿時限。"""


def time_limit(seconds: float) -> types.HttpOptions:
    return types.HttpOptions(timeout=math.ceil(seconds * 1000))


def _share_between_addresses(request: httpx.Request) -> None:
    limits = request.extensions["timeout"]
    if limits["read"]:
        limits["connect"] = limits["read"] / ADDRESSES


class GeminiClient:
    def __init__(self, api_key: str):
        if not api_key:
            self.client = None
            logger.warning("GeminiClient: 未提供 API 金鑰，客戶端未初始化。")
            return

        try:
            self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(
                client_args={"event_hooks": {"request": [_share_between_addresses]}}))
            logger.info("GeminiClient 初始化成功")
        except Exception as e:
            self.client = None
            logger.error(f"初始化 GeminiClient 失敗: {e}")

    def test_connection(self) -> ServiceStatus:
        if not self.client:
            error_message = "GeminiClient: 客戶端未初始化，無法測試連接。"
            logger.error(error_message)
            return ServiceStatus(success=False, message=error_message)

        try:
            list(self.client.models.list(config=types.ListModelsConfig(http_options=time_limit(QUERY_SECONDS))))
            return ServiceStatus(success=True, message="Gemini API 測試成功。")

        except Exception as e:
            message = str(e)
            logger.error(f"Gemini 連接測試失敗: {message}")
            return ServiceStatus(success=False, message=message)
