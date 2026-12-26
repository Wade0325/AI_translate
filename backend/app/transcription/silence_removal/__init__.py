from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.core.config import get_settings
from app.services.inspection_artifacts import persist_speech_extraction
from app.utils.logger import setup_logger

from . import preprocess

logger = setup_logger(__name__)

JUNCTION_TOLERANCE = 1e-6

Span = Tuple[float, float]


@dataclass(frozen=True)
class SpeechTimeline:
    voiced: Tuple[Span, ...] = ()

    @cached_property
    def _offsets(self) -> List[float]:
        offsets = [0.0]
        for start, end in self.voiced:
            offsets.append(offsets[-1] + (end - start))
        return offsets

    @property
    def junctions(self) -> Tuple[float, ...]:
        return tuple(self._offsets[1:-1])

    def to_original(self, seconds: float, *, end: bool = False) -> float:
        if not self.voiced:
            return seconds
        offsets = self._offsets
        last = len(self.voiced)
        if end:
            index = bisect_left(offsets, seconds - JUNCTION_TOLERANCE, 1, last) - 1
        else:
            index = bisect_right(offsets, seconds + JUNCTION_TOLERANCE, 1, last) - 1
        start, stop = self.voiced[index]
        if seconds >= offsets[index + 1]:
            return stop
        if seconds < offsets[index]:
            return start
        return start + (seconds - offsets[index])

    def restore(self, segments: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        restored: List[Dict[str, Any]] = []
        for segment in segments:
            new = dict(segment)
            start, end = self._restored_interval(segment.get("start", 0.0), segment.get("end"))
            new["start"] = start
            if segment.get("end") is not None:
                new["end"] = end
            if segment.get("words"):
                new["words"] = [self._restored_word(word) for word in segment["words"]]
            restored.append(new)
        return restored

    def in_original_order(self, segments: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        placed = self.restore(segments) if self.voiced else [dict(s) for s in segments]
        placed.sort(key=lambda segment: segment.get("start", 0.0))
        for seq, segment in enumerate(placed):
            segment["seq"] = seq
        return placed

    def _restored_word(self, word: Mapping[str, Any]) -> Dict[str, Any]:
        start, end = self._restored_interval(word.get("start"), word.get("end"))
        return {**word, "start": start, "end": end}

    def _restored_interval(self, start: Optional[float],
                           end: Optional[float]) -> Tuple[Optional[float], Optional[float]]:
        if start is None or end is None:
            return (None if start is None else self.to_original(start),
                    None if end is None else self.to_original(end, end=True))
        restored_start = self.to_original(start)
        restored_end = self.to_original(end, end=True)
        if start <= end and restored_end < restored_start:
            restored_end = restored_start
        return restored_start, restored_end

    def cut_silences(self, duration: float) -> Tuple[Span, ...]:
        return _silences_around(self.voiced, duration) if self.voiced else ()

    def serialized(self) -> List[Dict[str, float]]:
        return [{"start": start, "end": end} for start, end in self.voiced]

    @classmethod
    def from_serialized(cls, stored: Optional[Sequence[Mapping[str, float]]]) -> SpeechTimeline:
        return cls(tuple((float(span["start"]), float(span["end"])) for span in stored or ()))


@dataclass(frozen=True)
class SpeechView:
    audio: Path
    duration: float
    timeline: SpeechTimeline = SpeechTimeline()
    silence_boundaries: Tuple[float, ...] = ()
    silences: Tuple[Span, ...] = ()
    temp_files: Tuple[Path, ...] = ()

    @property
    def removed_silence(self) -> bool:
        return bool(self.timeline.voiced)

    def restore(self, segments: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        return self.timeline.restore(segments)

    def serialized(self) -> List[Dict[str, float]]:
        return self.timeline.serialized()

    def serialized_silences(self) -> List[Dict[str, float]]:
        return [{"start": start, "end": end} for start, end in self.silences]


def silences_from_serialized(stored: Sequence[Mapping[str, float]]) -> Tuple[Span, ...]:
    return tuple((float(span["start"]), float(span["end"])) for span in stored)


def _silences_around(voiced: Sequence[Span], duration: float) -> Tuple[Span, ...]:
    edges = [0.0] + [t for span in voiced for t in span] + [duration]
    gaps = zip(edges[0::2], edges[1::2], strict=True)
    return tuple((start, end) for start, end in gaps if end > start)


def worth_removing(speech_ratio: float) -> bool:
    return speech_ratio < get_settings().vad_speech_ratio_skip_threshold


def speech_view(
    audio: Path,
    duration: float,
    *,
    remove_silence: bool,
    temp_dir: Path,
    task_id: str,
    original_filename: str,
) -> SpeechView:
    found = preprocess.remove_silence(audio, temp_dir, write_speech_only=remove_silence)
    unchanged = SpeechView(audio=audio, duration=duration, temp_files=tuple(found.cleanup_files))
    if not found.success:
        return unchanged
    voiced = tuple((segment["start"], segment["end"]) for segment in found.segments)
    use_speech_only = worth_removing(found.speech_ratio)
    unchanged = replace(unchanged, silences=_silences_around(voiced, duration))

    if not remove_silence:
        if not use_speech_only:
            logger.info(f"不剪靜音的模型：語音佔比 {found.speech_ratio:.1%}，不低於門檻，"
                        f"送原音檔，切點交給 Silero")
            return unchanged
        midpoints = tuple((end + start) / 2
                          for (_, end), (start, _) in zip(voiced, voiced[1:], strict=False))
        logger.info(f"不剪靜音的模型：語音佔比 {found.speech_ratio:.1%}，送原音檔，"
                    f"{len(midpoints)} 段靜音的正中間當切點")
        return replace(unchanged, silence_boundaries=midpoints)

    if found.speech_only_path is not None:
        persist_speech_extraction(
            task_id=task_id,
            original_filename=original_filename,
            speech_only_path=found.speech_only_path,
            segments=found.segments,
            speech_ratio=found.speech_ratio,
            speech_duration=found.speech_duration,
            total_duration=duration,
            used_for_transcription=use_speech_only,
        )
    if not use_speech_only or found.speech_only_path is None:
        logger.info(f"去靜音：語音佔比 {found.speech_ratio:.1%}，不低於門檻，送原音檔")
        return unchanged

    timeline = SpeechTimeline(voiced)
    logger.info(f"去靜音：語音佔比 {found.speech_ratio:.1%}，送只剩語音的音檔"
                f"（{found.speech_duration:.1f} 秒／{duration:.1f} 秒）")
    return replace(unchanged, audio=found.speech_only_path, duration=found.speech_duration,
                   timeline=timeline, silence_boundaries=timeline.junctions)
