"""語言模型接縫：整理會議紀錄與回答提問只透過這裡的介面使用語言模型（ADR 0016）。

語言模型是使用者電腦上的另一個程式，由使用者打開和關掉。介面只做三件事：問一次、現在有沒有開、請它讓出
顯示卡。每個程式的做法不同（讓出顯示卡不在 OpenAI 相容的介面裡），收在轉接器裡：目前只有
:class:`app.language_model.strata.StrataLanguageModel`，測試換成假的（tests/support/fake_language_model.py）。

會議的內容只到語言模型與資料庫，不進日誌：:class:`Message` 與 :class:`Reply` 印出來看不到內容，例外的訊息都是
固定的句子。
"""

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
"""要語言模型照著寫的格式。"""


@dataclass(frozen=True)
class Message:
    """送給語言模型的一則訊息。"""

    role: Literal["system", "user", "assistant"]
    content: str = field(repr=False)


@dataclass(frozen=True)
class Reply(Generic[Format]):
    """語言模型的回覆。"""

    value: Format = field(repr=False)
    """檢查過格式的內容。"""
    raw: str = field(repr=False)
    """語言模型寫的原文。"""
    model: str
    """語言模型的名稱，它的程式回報的。"""


class LanguageModelNotOpen(AppError):
    """語言模型沒有開（連不上）。是等待的狀態，不是失敗：開了再問一次就好，所以沒有錯誤碼。"""

    def __init__(self) -> None:
        super().__init__("語言模型沒有開")


class LanguageModelNotReleased(AppError):
    """請語言模型讓出顯示卡，它沒有讓出。訊息是固定的句子，可以寫進日誌。"""


class LanguageModelCancelled(AppError):
    """使用者取消了，語言模型的請求已經斷掉。"""

    def __init__(self) -> None:
        super().__init__("使用者已取消")


class LanguageModel(Protocol):
    """三件事都會等到做完才返回，在一般的執行緒呼叫，不在 event loop 裡。

    ``cancelled`` 在等待時一直被問：使用者取消了沒有。取消時馬上停下，連線跟著關掉；它自己拋的例外照樣往外拋。
    """

    def ask(self, messages: Sequence[Message], reply_format: type[Format], *,
            cancelled: Callable[[], bool]) -> Reply[Format]:
        """問一次，回覆照 ``reply_format`` 的格式；格式不對時重問一次。它還沒載入時會先載入，可能要一兩分鐘。

        Raises:
            LanguageModelNotOpen: 沒有開。
            LanguageModelCancelled: 使用者取消了。
            TaskFailedError: 失敗，帶著語言模型自己的錯誤碼（``ErrorCode.LANGUAGE_MODEL_…``）。這裡不再試。
        """
        ...

    def is_open(self) -> bool:
        """現在有沒有開；問了不會讓它載入。"""
        ...

    def release(self, *, cancelled: Callable[[], bool]) -> None:
        """請它讓出顯示卡，等到它真的放掉。沒有開、本來就沒有載入，或使用者取消時，直接返回。

        Raises:
            LanguageModelNotReleased: 它沒有讓出。
        """
        ...


_replacement: Optional[LanguageModel] = None


def current() -> Optional[LanguageModel]:
    """目前的語言模型；會議的功能沒有開時是 None。

    三個條件都成立才開（#421 決定 1）：免安裝模式、``.env`` 填了位址（``LANGUAGE_MODEL_URL``）、位址是這台電腦。
    """
    settings = get_settings()
    address = settings.language_model_url.strip()
    if not (settings.is_standalone and address and _on_this_computer(address)):
        return None
    if _replacement is not None:
        return _replacement
    from app.language_model.strata import StrataLanguageModel
    return StrataLanguageModel(address, settings.language_model_name)


def use(model: Optional[LanguageModel]) -> Optional[LanguageModel]:
    """換上別的轉接器（測試用），None 是換回原本的；回傳先前換上的。功能有沒有開照樣看設定。"""
    global _replacement
    previous, _replacement = _replacement, model
    return previous


@lru_cache
def _on_this_computer(address: str) -> bool:
    """``address`` 是這台電腦上的位址；用 httpx 解析，和之後連線時的看法一致。

    不是的時候在日誌寫一行（同一個位址只寫一次），不寫出位址。
    """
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
