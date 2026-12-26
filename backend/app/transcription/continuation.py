"""本機的 MOSS 轉長音檔時可能約輸出 16k token 就自己停下（實測日文 ASMR 約 50 分鐘、中文對話約 45 分鐘；
朗讀的 61 分鐘音檔則一次轉完），片段照樣回來，只是少了後面。
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.core.config import get_settings
from app.transcription import speaker_confidence
from app.transcription.silence_removal import Span
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

Segment = Mapping[str, Any]

_SPEAKER_RE = re.compile(r"S(\d+)")

# 門檻的依據是研究區 research_notes/322-continuation-speakers 的離線實驗
SAME_PERSON_MIN_SECONDS = 2.0
SAME_PERSON_MIN_SHARE = 0.8
SAME_PERSON_MAX_SIMULTANEOUS_SECONDS = 0.1


def resume_point(stopped: float, silences: Optional[Sequence[float]]) -> float:
    overlap = get_settings().continuation_overlap_seconds
    target = max(stopped - overlap, stopped / 2)
    earliest = max(target - overlap / 2, stopped / 2)
    candidates = [b for b in silences or () if earliest <= b <= target]
    return round(max(candidates, default=target), 3)


def splice(earlier: Sequence[Segment], later: Sequence[Segment], *,
           overlap: Span) -> List[Dict[str, Any]]:
    begin, stopped = overlap
    cut = _junction(earlier, later, begin, stopped)
    speakers = match_speakers(earlier, later, overlap=overlap)
    kept = [dict(segment) for segment in earlier if _middle(segment) < cut]
    for segment in later:
        if _middle(segment) >= cut:
            speaker = segment.get("speaker")
            spliced = {**segment, "speaker": None if speaker is None else speakers.get(speaker, speaker)}
            probs = speaker_confidence.renamed(segment, speakers)
            if probs is not None:
                spliced[speaker_confidence.PROBS] = probs
            kept.append(spliced)
    return kept


def match_speakers(earlier: Sequence[Segment], later: Sequence[Segment], *,
                   overlap: Span) -> Dict[str, str]:
    begin, end = overlap
    heard = [s for s in later if _named(s) and _overlaps(s, begin, end)]
    windowed = [s for s in earlier if _named(s) and _overlaps(s, begin, end)]
    together: Dict[Tuple[str, str], float] = {}
    speaking: Dict[str, float] = {}
    for b in heard:
        speaking[b["speaker"]] = speaking.get(b["speaker"], 0.0) + _shared(b, b, begin, end)
        for a in windowed:
            seconds = _shared(a, b, begin, end)
            if seconds > 0:
                key = (b["speaker"], a["speaker"])
                together[key] = together.get(key, 0.0) + seconds
    named = sorted({s["speaker"] for s in later if _named(s)})
    if not together:
        return {speaker: speaker for speaker in named}

    mapping: Dict[str, str] = {}
    evidence: Dict[str, str] = {}
    for (mine, theirs), seconds in sorted(together.items(), key=lambda item: (-item[1], item[0])):
        if mine in mapping:
            continue
        sharing = [other for other, to in mapping.items() if to == theirs]
        if not sharing:
            mapping[mine] = theirs
            evidence[mine] = f"同時說話 {seconds:.1f} 秒"
        elif _same_person(mine, sharing, later, seconds=seconds, speaking=speaking[mine]):
            mapping[mine] = theirs
            evidence[mine] = (f"同時說話 {seconds:.1f} 秒，佔重疊區的 {seconds / speaking[mine]:.0%}，"
                              f"和 {'、'.join(sharing)} 是同一個人")
    next_number = 1 + max(_numbers(s.get("speaker") for s in earlier), default=-1)
    for speaker in named:
        if speaker not in mapping:
            mapping[speaker] = f"S{next_number}"
            evidence[speaker] = "新編號"
            next_number += 1
    logger.info("接續的說話者配對（接續段→前段）："
                + "；".join(f"{mine}→{mapping[mine]}（{evidence[mine]}）" for mine in named))
    return mapping


def _same_person(mine: str, sharing: Sequence[str], later: Sequence[Segment], *,
                 seconds: float, speaking: float) -> bool:
    if seconds < SAME_PERSON_MIN_SECONDS or seconds < SAME_PERSON_MIN_SHARE * speaking:
        return False
    theirs = [s for s in later if s.get("speaker") in sharing]
    simultaneous = sum(_shared(a, b, -math.inf, math.inf)
                       for a in later if a.get("speaker") == mine for b in theirs)
    return simultaneous <= SAME_PERSON_MAX_SIMULTANEOUS_SECONDS


def _junction(earlier: Sequence[Segment], later: Sequence[Segment],
              begin: float, stopped: float) -> float:
    both = [s for s in (*earlier, *later) if _overlaps(s, begin, stopped)]
    candidates = {stopped} | {t for s in both for t in (s["start"], _end(s)) if begin <= t <= stopped}
    for t in sorted(candidates, reverse=True):
        if not any(s["start"] < t < _end(s) for s in both):
            return t
    logger.info(f"接續：{begin:.2f}–{stopped:.2f} 秒之間兩邊都有片段跨過，接在 {stopped:.2f} 秒")
    return stopped


def _overlaps(segment: Segment, begin: float, end: float) -> bool:
    return segment["start"] <= end and _end(segment) >= begin


def _named(segment: Segment) -> bool:
    return segment.get("speaker") is not None


def _shared(a: Segment, b: Segment, begin: float, end: float) -> float:
    return max(0.0, min(_end(a), _end(b), end) - max(a["start"], b["start"], begin))


def _end(segment: Segment) -> float:
    end = segment.get("end")
    return end if end is not None else segment["start"]


def _middle(segment: Segment) -> float:
    return (segment["start"] + _end(segment)) / 2


def _numbers(speakers: Iterable[Optional[str]]) -> List[int]:
    return [int(m[1]) for speaker in speakers if speaker and (m := _SPEAKER_RE.fullmatch(speaker))]
