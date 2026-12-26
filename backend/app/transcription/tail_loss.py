from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from app.core.config import get_settings
from app.transcription.silence_removal import Span


def tail_loss_from(segments: Sequence[Mapping[str, Any]], *, start: float, end: float,
                   silences: Sequence[Span],
                   covered_until: Optional[float] = None,
                   truncated: bool = False) -> Optional[float]:
    stopped = max(stopped_at(segments, covered_until=covered_until, default=start), start)
    if _sounding(stopped, end, silences) < _minimum_sounding_seconds(truncated):
        return None
    return stopped


def _minimum_sounding_seconds(truncated: bool) -> float:
    settings = get_settings()
    if truncated:
        return settings.tail_loss_truncated_min_seconds
    return settings.tail_loss_min_seconds


def stopped_at(segments: Sequence[Mapping[str, Any]], *, covered_until: Optional[float],
               default: float) -> float:
    if covered_until is not None:
        return covered_until
    return max((_last_time(segment) for segment in segments), default=default)


def _last_time(segment: Mapping[str, Any]) -> float:
    end = segment.get("end")
    return end if end is not None else segment.get("start", 0.0)


def _sounding(start: float, end: float, silences: Sequence[Span]) -> float:
    silent = sum(max(0.0, min(end, stop) - max(start, begin)) for begin, stop in silences)
    return max(0.0, end - start - silent)
