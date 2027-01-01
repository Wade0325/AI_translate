from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import soundfile as sf

from app.core.error_codes import ErrorCode
from app.provider.base import (
    LOCAL_QUEUE,
    BatchStatus,
    ModelCapabilities,
    ProgressAndCancel,
    ProviderInfo,
    TranscribeRequest,
)
from app.services.transcription.models import TranscriptionTaskResult
from app.utils.audio import get_audio_duration

FAKE_MODEL = "fake-model"

CAPABILITIES = ModelCapabilities(
    single_pass_seconds=600,
    queue=LOCAL_QUEUE,
    can_terminate=False,
    split_retry_on_failure=False,
    continuation=False,
    align_speakers_across_chunks=False,
    converge_to_speaker_count=False,
    accepts_prompt=True,
    accepts_user_text=True,
    supports_batch=False,
    supports_flex=False,
    pricing="free",
    remove_silence=True,
)

Word = Tuple[str, float, float]

Line = Union[Tuple[float, Optional[float], Optional[int], str],
             Tuple[float, Optional[float], Optional[int], str, Sequence[Word]]]


@dataclass
class Fail:
    message: str = "假供應商：轉錄失敗"


@dataclass
class ServedAs:
    service_tier: str
    lines: Sequence[Line]


@dataclass
class Listen:
    stops_after: Optional[float] = None
    reports: bool = True


@dataclass
class Empty:
    text: str = "假供應商：沒有轉錄出任何內容"
    covered_until: Optional[float] = None


Step = Union[Sequence[Line], Fail, ServedAs, Listen, Empty, Exception]

class Restart(BaseException):
    pass


BatchPoll = Union[str, BaseException]

BATCH_DONE = frozenset({"SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"})


def _segment(i: int, line: Line) -> dict:
    start, end, speaker, text, *timings = line
    segment = {"seg_key": f"{i:04d}", "seq": i, "start": start, "end": end,
               "speaker": None if speaker is None else f"S{speaker}", "text": text,
               "source": "fake"}
    if timings:
        segment["words"] = [{"text": word, "start": word_start, "end": word_end}
                            for word, word_start, word_end in timings[0]]
    return segment


class FakeProvider:
    info = ProviderInfo(label="假供應商", requires_api_key=False)

    def __init__(self, script: Sequence[Step] = ()):
        self.script: List[Step] = list(script)
        self.model = FAKE_MODEL
        self.model_capabilities = CAPABILITIES
        self.withdrawn = False
        self.opened = 0
        self.devices: List[Optional[str]] = []
        self.open_error: Optional[Exception] = None
        self.calls: List[Path] = []
        self.durations: List[Optional[float]] = []
        self.examine: Optional[Callable[[Path], Any]] = None
        self.examined: List[Any] = []
        self.released = 0
        self.cancelled = 0
        self.reports: List[Union[str, float]] = []
        self.notice: Optional[str] = None
        self.usage: Tuple[int, int] = (0, 0)
        self.service_tier: Optional[str] = None
        self.model_version: Optional[str] = None
        self.speaker_probs: Dict[str, Dict[str, float]] = {}
        self.hold: Optional[threading.Event] = None
        self.holds: List[threading.Event] = []
        self.started = threading.Event()
        self.ignores_cancel = False
        self.raises_when_cancelled: Optional[BaseException] = None
        self.ready_message = "假供應商可以轉錄"
        self.not_ready: Optional[ValueError] = None
        self.checked_keys: List[str] = []
        self.prompts: List[str] = []
        self.upload_errors: List[Optional[BaseException]] = []
        self.submit_errors: List[BaseException] = []
        self.batch_polls: List[BatchPoll] = []
        self.batch_outcome = "SUCCEEDED"
        self.polls = 0
        self.poll_holds: List[threading.Event] = []
        self.polling = threading.Event()
        self.missing_results = 0
        self.submitted: Dict[str, Tuple[TranscriptionTaskResult, ...]] = {}

    def release_holds(self) -> None:
        for hold in (self.hold, *self.holds, *self.poll_holds):
            if hold is not None:
                hold.set()

    def capabilities(self):
        return {} if self.withdrawn else {self.model: self.model_capabilities}

    def __call__(self, model: str, api_key: str, *, device: Optional[str] = None) -> "FakeProvider":
        self.opened += 1
        self.devices.append(device)
        if self.open_error is not None:
            raise self.open_error
        return self

    def check_ready(self, model: str, api_key: str, *, device: Optional[str] = None) -> str:
        self.checked_keys.append(api_key)
        if self.not_ready is not None:
            raise self.not_ready
        return self.ready_message

    def transcribe(
        self, audio_path: Path, request: TranscribeRequest, progress: ProgressAndCancel,
    ) -> TranscriptionTaskResult:
        self._received(audio_path)
        self.prompts.append(request.prompt)
        if self.notice is None:
            return self._transcribed(audio_path, progress)
        progress.set_notice(self.notice)
        try:
            return self._transcribed(audio_path, progress)
        finally:
            progress.set_notice(None)

    def _transcribed(self, audio_path: Path, progress: ProgressAndCancel) -> TranscriptionTaskResult:
        self.started.set()
        for reported in self.reports:
            if isinstance(reported, str):
                progress.report(reported)
            else:
                progress.transcribed_to(reported)
        hold = self._hold_for_this_one()
        if hold is not None:
            while not hold.wait(0.02):
                if not self.ignores_cancel and progress.cancel_requested():
                    break
        if not self.ignores_cancel and progress.cancel_requested():
            self.cancelled += 1
            if self.raises_when_cancelled is not None:
                raise self.raises_when_cancelled
            progress.raise_if_cancelled()

        step = self.script.pop(0) if self.script else []
        if isinstance(step, Exception):
            raise step
        if isinstance(step, Listen):
            return self._listened(audio_path, step)
        if isinstance(step, Empty):
            return self._result([], self.service_tier).model_copy(update={
                "success": True, "text": step.text, "error_code": ErrorCode.NO_TRANSCRIPT,
                "covered_until": step.covered_until})
        service_tier = self.service_tier
        if isinstance(step, ServedAs):
            service_tier, step = step.service_tier, step.lines
        return self._result(step, service_tier)

    def release(self) -> None:
        self.released += 1

    def upload(self, audio_path: Path) -> Any:
        self._received(audio_path)
        self.started.set()
        hold = self._hold_for_this_one()
        if hold is not None:
            hold.wait(30)
        error = self.upload_errors.pop(0) if self.upload_errors else None
        if error is not None:
            raise error
        return audio_path

    def submit_batch(self, requests: Sequence[Tuple[Any, str]], display_name: str) -> str:
        self.prompts.extend(prompt for _, prompt in requests)
        if self.submit_errors:
            raise self.submit_errors.pop(0)
        name = f"fake-batches/{len(self.submitted) + 1}"
        steps = [self.script.pop(0) if self.script else [] for _ in requests]
        assert all(isinstance(step, (Fail, list, tuple)) for step in steps), (
            "批次的請求只能照劇本轉錄成功或回報失敗")
        self.submitted[name] = tuple(self._result(step, "batch") for step in steps)
        return name

    def poll_batch(self, name: str) -> BatchStatus:
        poll = self.polls
        self.polls += 1
        self.polling.set()
        if poll < len(self.poll_holds):
            self.poll_holds[poll].wait(30)
        step = self.batch_polls.pop(0) if self.batch_polls else self.batch_outcome
        if isinstance(step, BaseException):
            raise step
        if step == "SUCCEEDED":
            results = self.submitted[name]
            return BatchStatus(state=f"JOB_STATE_{step}", done=True, succeeded=True,
                               results=results[:len(results) - self.missing_results])
        return BatchStatus(state=f"JOB_STATE_{step}", done=step in BATCH_DONE)

    def _received(self, audio_path: Path) -> None:
        self.calls.append(audio_path)
        self.durations.append(get_audio_duration(audio_path))
        if self.examine is not None:
            self.examined.append(self.examine(audio_path))

    def _hold_for_this_one(self) -> Optional[threading.Event]:
        position = len(self.calls) - 1
        return self.holds[position] if position < len(self.holds) else self.hold

    def _listened(self, audio_path: Path, listen: Listen) -> TranscriptionTaskResult:
        heard = _heard(audio_path)
        said = [span for span in heard
                if listen.stops_after is None or span[1] <= listen.stops_after]
        speakers: Dict[int, int] = {}
        lines: List[Line] = [(start, end, speakers.setdefault(tone, len(speakers)), f"{tone}Hz")
                             for start, end, tone in said]
        result = self._result(lines, self.service_tier)
        if len(said) < len(heard) and listen.reports:
            covered = max((end for _, end, _ in said), default=0.0)
            result = result.model_copy(update={"covered_until": covered, "truncated": True})
        return result

    def _result(self, step: Union[Sequence[Line], Fail],
                service_tier: Optional[str]) -> TranscriptionTaskResult:
        input_tokens, output_tokens = self.usage
        usage = {"input_tokens": input_tokens, "output_tokens": output_tokens,
                 "total_tokens": input_tokens + output_tokens, "service_tier_used": service_tier}
        if isinstance(step, Fail):
            return TranscriptionTaskResult(success=False, text=f"[[{step.message}]]", **usage)
        segments = [_segment(i, line) for i, line in enumerate(step)]
        for segment in segments:
            if segment["speaker"] in self.speaker_probs:
                segment["speaker_probs"] = dict(self.speaker_probs[segment["speaker"]])
        versions = [self.model_version] if self.model_version and step else []
        return TranscriptionTaskResult(success=bool(step), segments=segments, model_versions=versions,
                                       **usage)


HEARING_FRAME_SECONDS = 0.01


def _heard(audio_path: Path) -> List[Tuple[float, float, int]]:
    samples, rate = sf.read(str(audio_path), dtype="float32")
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    frame = int(rate * HEARING_FRAME_SECONDS)
    count = len(samples) // frame
    loud = np.sqrt((samples[:count * frame].reshape(count, frame) ** 2).mean(axis=1)) > 0.01
    spans: List[Tuple[float, float, int]] = []
    i = 0
    while i < count:
        if not loud[i]:
            i += 1
            continue
        j = i
        while j < count and loud[j]:
            j += 1
        piece = samples[i * frame:j * frame]
        crossings = int(np.count_nonzero(np.signbit(piece[1:]) != np.signbit(piece[:-1])))
        frequency = crossings / 2 / ((j - i) * HEARING_FRAME_SECONDS)
        spans.append((round(i * HEARING_FRAME_SECONDS, 2), round(j * HEARING_FRAME_SECONDS, 2),
                      int(round(frequency / 100)) * 100))
        i = j
    return spans
