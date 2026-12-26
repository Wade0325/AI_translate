from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable, Generic, Literal, Optional, Protocol, Sequence, TypeVar

import httpx
from pydantic import BaseModel

from app.core.config import get_settings
from app.exceptions import AppError
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

Format = TypeVar("Format", bound=BaseModel)


@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str = field(repr=False)


@dataclass(frozen=True)
class Reply(Generic[Format]):
    value: Format = field(repr=False)
    raw: str = field(repr=False)
    model: str


class LanguageModelNotOpen(AppError):
    def __init__(self) -> None:
        super().__init__("語言模型沒有開")


class LanguageModelNotReleased(AppError):
    pass


class LanguageModelCancelled(AppError):
    def __init__(self) -> None:
        super().__init__("使用者已取消")


class LanguageModel(Protocol):
    def ask(self, messages: Sequence[Message], reply_format: type[Format], *,
            cancelled: Callable[[], bool]) -> Reply[Format]:
        ...

    def is_open(self) -> bool:
        ...

    def release(self, *, cancelled: Callable[[], bool]) -> None:
        ...


_replacement: Optional[LanguageModel] = None


def current() -> Optional[LanguageModel]:
    settings = get_settings()
    address = settings.language_model_url.strip()
    if not (settings.is_standalone and address and _on_this_computer(address)):
        return None
    if _replacement is not None:
        return _replacement
    from app.language_model.strata import StrataLanguageModel
    return StrataLanguageModel(address, settings.language_model_name)


def use(model: Optional[LanguageModel]) -> Optional[LanguageModel]:
    global _replacement
    previous, _replacement = _replacement, model
    return previous


@lru_cache
def _on_this_computer(address: str) -> bool:
    try:
        url = httpx.URL(address)
        if _is_loopback(url.host):
            if url.scheme == "http":
                return True
            if url.scheme == "https":
                logger.warning("LANGUAGE_MODEL_URL 只收 http:// 開頭的位址（例如 http://127.0.0.1:8080），會議的功能沒有開")
                return False
    except (httpx.InvalidURL, ValueError):
        # 解不開的國際化網域名稱（例如 xn--a）拋的是 ValueError
        pass
    logger.warning("LANGUAGE_MODEL_URL 不是這台電腦上的位址（例如 http://127.0.0.1:8080），會議的功能沒有開")
    return False


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
