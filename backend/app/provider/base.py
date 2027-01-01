from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Optional, Protocol, Sequence, Tuple

from app.core import speaker_count as speakers
from app.core.speaker_count import SpeakerCount
from app.exceptions import TranscriptionCancelledError
from app.services.transcription.models import TranscriptionTaskResult

LOCAL_QUEUE = "local_asr"
DEFAULT_QUEUE = "celery"

CANCEL_CHECK_SECONDS = 0.2


@dataclass(frozen=True)
class ModelCapabilities:
    single_pass_seconds: float
    """0 = 不分段。"""
    queue: str
    can_terminate: bool
    split_retry_on_failure: bool
    continuation: bool
    align_speakers_across_chunks: bool
    converge_to_speaker_count: bool
    """本機的 MOSS：把人數寫進提示詞會讓輸出不帶時間戳，#353"""
    accepts_prompt: bool
    accepts_user_text: bool
    supports_batch: bool
    supports_flex: bool
    pricing: Literal["per_token", "free"]
    remove_silence: bool


@dataclass(frozen=True)
class UploadNotice:
    text: str
    terms_url: str


@dataclass(frozen=True)
class ProviderInfo:
    label: str
    requires_api_key: bool
    model_labels: Mapping[str, str] = field(default_factory=dict)
    checks_transcribing_machine: bool = False
    upload_notice: Optional[UploadNotice] = None
    hidden_models: frozenset[str] = frozenset()


@dataclass
class TranscribeRequest:
    model: str
    prompt: str = ""
    source_lang: Optional[str] = None
    service_tier: Optional[str] = None
    speaker_count: SpeakerCount = speakers.DEFAULT
    single_pass_only: bool = False


class ProgressAndCancel:
    def __init__(self, report: Callable[[str], None], cancel_requested: Callable[[], bool],
                 set_notice: Optional[Callable[[Optional[str]], None]] = None,
                 transcribed_to: Optional[Callable[[float], None]] = None):
        self._report = report
        self._cancel_requested = cancel_requested
        self._set_notice = set_notice
        self._transcribed_to = transcribed_to

    def report(self, text: str) -> None:
        self._report(text)

    def set_notice(self, text: Optional[str]) -> None:
        if self._set_notice is not None:
            self._set_notice(text)

    def transcribed_to(self, seconds: float) -> None:
        if self._transcribed_to is not None:
            self._transcribed_to(seconds)

    def cancel_requested(self) -> bool:
        return bool(self._cancel_requested())

    def raise_if_cancelled(self) -> None:
        if self.cancel_requested():
            raise TranscriptionCancelledError("使用者已取消任務")

    def wait(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while True:
            self.raise_if_cancelled()
            left = deadline - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, CANCEL_CHECK_SECONDS))


class Provider(Protocol):
    def capabilities(self) -> Mapping[str, ModelCapabilities]:
        ...

    def transcribe(
        self, audio_path: Path, request: TranscribeRequest, progress: ProgressAndCancel,
    ) -> TranscriptionTaskResult:
        ...

    def release(self) -> None:
        ...


@dataclass(frozen=True)
class BatchStatus:
    state: str
    done: bool
    succeeded: bool = False
    results: Tuple[TranscriptionTaskResult, ...] = ()


class BatchProvider(Provider, Protocol):
    def upload(self, audio_path: Path) -> Any:
        ...

    def submit_batch(self, requests: Sequence[Tuple[Any, str]], display_name: str) -> str:
        ...

    def poll_batch(self, name: str) -> BatchStatus:
        ...
