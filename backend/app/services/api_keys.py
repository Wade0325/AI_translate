from __future__ import annotations

import json
from typing import Optional

from sqlalchemy.orm import Session

from app.repositories.model_manager_repository import find_provider_settings
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

MASK_FILL = "********"
_MIN_LENGTH_TO_SHOW_EDGES = 16

PLAINTEXT_API_KEY_MESSAGE = ("請求不能帶明文的 API 金鑰：請先到 Settings 存好金鑰，"
                             "請求不帶金鑰（或只帶設定頁顯示的遮罩值）即可")


class PlaintextApiKeyError(Exception):
    def __init__(self) -> None:
        super().__init__(PLAINTEXT_API_KEY_MESSAGE)


def mask_api_key(key: str) -> str:
    if len(key) < _MIN_LENGTH_TO_SHOW_EDGES:
        return MASK_FILL
    return f"{key[:4]}{MASK_FILL}{key[-4:]}"


def is_masked_api_key(value) -> bool:
    return isinstance(value, str) and MASK_FILL in value


def refuse_plaintext_api_keys(*values: Optional[str]) -> None:
    for value in values:
        if isinstance(value, str) and value.strip() and not is_masked_api_key(value):
            raise PlaintextApiKeyError()


def parse_stored_api_keys(raw: Optional[str]) -> list[str]:
    if not raw:
        return []
    try:
        keys = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as e:
        logger.warning(f"無法解析資料庫中的 API 金鑰，視為未設定: {e}")
        return []
    if not isinstance(keys, list):
        return []
    return [k for k in keys if isinstance(k, str) and k.strip()]


def load_stored_api_keys(db: Session, provider: str) -> list[str]:
    row = find_provider_settings(db, provider)
    return parse_stored_api_keys(row.api_keys) if row else []


def merge_api_keys(incoming: list[str], stored: list[str]) -> list[str]:
    if not incoming:
        return []
    result = []
    used = set()
    for value in incoming:
        if not isinstance(value, str) or not value.strip():
            continue
        if is_masked_api_key(value):
            for index, key in enumerate(stored):
                if index not in used and mask_api_key(key) == value:
                    used.add(index)
                    result.append(key)
                    break
            continue
        result.append(value)
    return result or list(stored)


def resolve_api_keys(db: Session, provider: str, incoming: list[str]) -> list[str]:
    refuse_plaintext_api_keys(*incoming)
    stored = load_stored_api_keys(db, provider)
    return merge_api_keys(incoming, stored) or stored


def resolve_api_key(db: Session, provider: str, provided: Optional[str]) -> str:
    refuse_plaintext_api_keys(provided)
    stored = load_stored_api_keys(db, provider)
    if is_masked_api_key(provided):
        for key in stored:
            if mask_api_key(key) == provided:
                return key
    return stored[0] if stored else ""
