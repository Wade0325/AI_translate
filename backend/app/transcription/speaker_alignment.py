from __future__ import annotations

import bisect
import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import (Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Protocol,
                    Sequence, Tuple)

import numpy as np

from app.utils.logger import setup_logger

logger = setup_logger(__name__)

Span = Tuple[float, float]
Segment = Mapping[str, Any]

THRESHOLD = 0.65
"""AliMeeting Eval 7 場（600 秒切段）上 0.30～0.70 的結果相同，
0.75 起開始漏併；兩邊都取到 30 秒以上的單位，同一人最低 0.85、不同人最高 0.61。
"""
MIN_SPAN_SECONDS = 1.0
WINDOW_SECONDS = 10.0
MAX_SECONDS_PER_UNIT = 60.0

MIN_TALK_SECONDS = 10.0
"""#353：5 秒不夠，ja5 有 8.2、8.4 秒的零碎編號留下來，整個音檔的 cpMER 26.82%，比不收斂（24.53%）還差；
10 秒與 30 秒在 12 件的結果相同。
"""
OVERLAP_APART_SECONDS = 1.0
CONVERGE_THRESHOLD = 0.5
"""#353：不設與設 0.5 的結果相同；設 0.65（分段對齊的 :data:`THRESHOLD`）有 1 件停在比正確人數多一位。"""

_SPEAKER_RE = re.compile(r"S(\d+)")
_PASS_RE = re.compile(r"(c\d+)\.")


class SpeakerEmbedder(Protocol):
    def embed(self, audio: Path, spans: Sequence[Span]) -> Sequence[Optional[np.ndarray]]:
        ...


Report = Callable[[str], None]
EmbedderFactory = Callable[[Report], SpeakerEmbedder]


def _campplus(report: Report) -> SpeakerEmbedder:
    from app.transcription.local.campplus import CamPlusPlus
    return CamPlusPlus(report)


_factory: EmbedderFactory = _campplus


def open_embedder(report: Report) -> SpeakerEmbedder:
    return _factory(report)


def use_embedder(factory: EmbedderFactory) -> EmbedderFactory:
    global _factory
    previous, _factory = _factory, factory
    return previous


@dataclass(frozen=True)
class Piece:
    audio: Path
    start: float
    segments: Sequence[Segment]
    duration: Optional[float] = None


@dataclass
class _Unit:
    piece: int
    label: str
    passes: FrozenSet[str]
    first: float
    spans: List[Span] = field(default_factory=list)
    centroid: Optional[np.ndarray] = None


@dataclass
class _Speaker:
    label: str
    first: float
    talk: List[Span]
    centroid: Optional[np.ndarray] = None

    @property
    def seconds(self) -> float:
        return sum(end - start for start, end in self.talk)


def needs_alignment(pieces: Sequence[Piece]) -> bool:
    units = _units(pieces)
    return any(not _cannot_link(a, b) for i, a in enumerate(units) for b in units[i + 1:])


def align(pieces: Sequence[Piece], open_embedder: EmbedderFactory = open_embedder, *,
          threshold: float = THRESHOLD, check: Callable[[], None] = lambda: None,
          report: Report = lambda text: None) -> List[Dict[str, str]]:
    units = _units(pieces)
    if not any(not _cannot_link(a, b) for i, a in enumerate(units) for b in units[i + 1:]):
        return _identity(units, len(pieces))
    embedder = open_embedder(report)
    for unit in units:
        piece = pieces[unit.piece]
        unit.spans = _spans(piece.segments, unit.label, piece.duration)
        if unit.spans:
            check()
            unit.centroid = _centroid(unit.spans, embedder.embed(piece.audio, unit.spans))
    clusters = _cluster(units, threshold)
    mappings = _numbered(clusters, units, len(pieces))
    _log(units, clusters, mappings)
    return mappings


def separate(pieces: Sequence[Piece]) -> List[Dict[str, str]]:
    units = _units(pieces)
    return _numbered([[i] for i in range(len(units))], units, len(pieces))


def converge(pieces: Sequence[Piece], speaker_count: int, open_embedder: EmbedderFactory = open_embedder, *,
             check: Callable[[], None] = lambda: None,
             report: Report = lambda text: None) -> Dict[str, str]:
    people = _people(pieces)
    if len(people) <= speaker_count:
        return {person.label: person.label for person in people}
    started = time.monotonic()
    embedder = open_embedder(report)
    for person in people:
        spans: List[Span] = []
        vectors: List[Optional[np.ndarray]] = []
        for index, windows in _windows_across(pieces, person.label).items():
            check()
            spans.extend(windows)
            vectors.extend(embedder.embed(pieces[index].audio, windows))
        person.centroid = _centroid(spans, vectors)
    groups, steps, stopped = _converge_groups(people, speaker_count)
    mapping: Dict[str, str] = {}
    for group in groups:
        name = people[min(group)].label
        for i in group:
            mapping[people[i].label] = name
    _log_convergence(people, speaker_count, mapping, steps, stopped, time.monotonic() - started)
    return mapping


def _units(pieces: Sequence[Piece]) -> List[_Unit]:
    units: List[_Unit] = []
    for index, piece in enumerate(pieces):
        passes: Dict[str, set] = {}
        first: Dict[str, float] = {}
        for segment in piece.segments:
            label = segment.get("speaker")
            if label is None:
                continue
            passes.setdefault(label, set()).add(_pass_of(segment))
            first[label] = min(first.get(label, math.inf), piece.start + float(segment["start"]))
        for label in sorted(first, key=lambda name: (first[name], name)):
            units.append(_Unit(index, label, frozenset(passes[label]), first[label]))
    return units


def _pass_of(segment: Segment) -> str:
    match = _PASS_RE.match(str(segment.get("seg_key", "")))
    return match.group(1) if match else ""


def _cannot_link(a: _Unit, b: _Unit) -> bool:
    return a.piece == b.piece and bool(a.passes & b.passes)


def _spans(segments: Sequence[Segment], label: str, duration: Optional[float] = None) -> List[Span]:
    windows = _windows(segments, label, duration)
    return sorted(windows[i] for i in _longest([(start, (start, end)) for start, end in windows]))


def _windows_across(pieces: Sequence[Piece], label: str) -> Dict[int, List[Span]]:
    windows = [(index, span) for index, piece in enumerate(pieces)
               for span in _windows(piece.segments, label, piece.duration)]
    chosen: Dict[int, List[Span]] = {}
    for i in _longest([(pieces[index].start + span[0], span) for index, span in windows]):
        index, span = windows[i]
        chosen.setdefault(index, []).append(span)
    return {index: sorted(chosen[index]) for index in sorted(chosen)}


def _windows(segments: Sequence[Segment], label: str, duration: Optional[float] = None) -> List[Span]:
    ended = _with_ends(segments, duration)
    others = sorted((start, end) for start, end, speaker in ended if speaker not in (None, label))
    windows: List[Span] = []
    for segment_start, segment_end, speaker in ended:
        if speaker != label:
            continue
        for start, end in _minus(segment_start, segment_end, others):
            if end - start >= MIN_SPAN_SECONDS:
                count = math.ceil((end - start) / WINDOW_SECONDS)
                step = (end - start) / count
                windows.extend((start + k * step, start + (k + 1) * step) for k in range(count))
    return windows


def _longest(windows: Sequence[Tuple[float, Span]]) -> List[int]:
    chosen: List[int] = []
    total = 0.0
    for i in sorted(range(len(windows)), key=lambda i: (-(windows[i][1][1] - windows[i][1][0]), windows[i][0])):
        if total >= MAX_SECONDS_PER_UNIT:
            break
        chosen.append(i)
        total += windows[i][1][1] - windows[i][1][0]
    return chosen


def _with_ends(segments: Sequence[Segment], duration: Optional[float]) -> List[Tuple[float, float, Any]]:
    starts = sorted({float(s["start"]) for s in segments})
    ended: List[Tuple[float, float, Any]] = []
    for segment in segments:
        start = float(segment["start"])
        if segment.get("end") is not None:
            ended.append((start, float(segment["end"]), segment.get("speaker")))
            continue
        following = bisect.bisect_right(starts, start)
        next_start = starts[following] if following < len(starts) else None
        if next_start is None and duration is None:
            continue
        end = min(t for t in (next_start, duration, start + WINDOW_SECONDS) if t is not None)
        ended.append((start, end, segment.get("speaker")))
    return ended


def _minus(start: float, end: float, others: Iterable[Span]) -> List[Span]:
    left: List[Span] = []
    cursor = start
    for other_start, other_end in others:
        if other_end <= cursor:
            continue
        if other_start >= end:
            break
        if other_start > cursor:
            left.append((cursor, other_start))
        cursor = max(cursor, other_end)
        if cursor >= end:
            break
    if cursor < end:
        left.append((cursor, end))
    return left


def _centroid(spans: Sequence[Span], vectors: Sequence[Optional[np.ndarray]]) -> Optional[np.ndarray]:
    total: Optional[np.ndarray] = None
    for (start, end), vector in zip(spans, vectors, strict=True):
        if vector is None:
            continue
        weighted = np.asarray(vector, dtype=np.float64) * (end - start)
        total = weighted if total is None else total + weighted
    if total is None:
        return None
    norm = float(np.linalg.norm(total))
    return total / norm if norm > 0 else None


def _cluster(units: Sequence[_Unit], threshold: float) -> List[List[int]]:
    clusters = [[i] for i in range(len(units))]
    similarity = _similarities([unit.centroid for unit in units])
    while (best := _best_pair(clusters, similarity,
                              lambda i, j: _cannot_link(units[i], units[j]))) is not None:
        if best[0] < threshold:
            break
        _join(clusters, best)
    return clusters


def _best_pair(clusters: Sequence[Sequence[int]], similarity: Mapping[Tuple[int, int], float],
               apart: Callable[[int, int], bool]) -> Optional[Tuple[float, int, int]]:
    def linkage(a: Sequence[int], b: Sequence[int]) -> Optional[float]:
        pairs = [similarity.get((min(i, j), max(i, j))) for i in a for j in b]
        if any(p is None for p in pairs) or any(apart(i, j) for i in a for j in b):
            return None
        return sum(p for p in pairs if p is not None) / len(pairs)

    best: Optional[Tuple[float, int, int]] = None
    for x in range(len(clusters)):
        for y in range(x + 1, len(clusters)):
            score = linkage(clusters[x], clusters[y])
            if score is not None and (best is None or score > best[0]):
                best = (score, x, y)
    return best


def _join(clusters: List[List[int]], pair: Tuple[float, int, int]) -> None:
    _, x, y = pair
    clusters[x] = sorted(clusters[x] + clusters[y])
    del clusters[y]


def _similarities(centroids: Sequence[Optional[np.ndarray]]) -> Dict[Tuple[int, int], float]:
    return {(i, j): float(a @ b)
            for i, a in enumerate(centroids) if a is not None
            for j, b in enumerate(centroids) if j > i and b is not None}


def _numbered(clusters: Sequence[Sequence[int]], units: Sequence[_Unit],
              count: int) -> List[Dict[str, str]]:
    first_piece = min((u.piece for u in units), default=0)
    kept = [u.label for u in units if u.piece == first_piece]
    next_number = 1 + max((int(m[1]) for label in kept if (m := _SPEAKER_RE.fullmatch(label))),
                          default=-1)
    mappings: List[Dict[str, str]] = [{} for _ in range(count)]
    for cluster in sorted(clusters, key=lambda c: min(units[i].first for i in c)):
        own = sorted((units[i] for i in cluster if units[i].piece == first_piece),
                     key=lambda u: u.first)
        if own:
            name = own[0].label
        else:
            name = f"S{next_number}"
            next_number += 1
        for i in cluster:
            mappings[units[i].piece][units[i].label] = name
    return mappings


def _identity(units: Sequence[_Unit], count: int) -> List[Dict[str, str]]:
    mappings: List[Dict[str, str]] = [{} for _ in range(count)]
    for unit in units:
        mappings[unit.piece][unit.label] = unit.label
    return mappings


def _log(units: Sequence[_Unit], clusters: Sequence[Sequence[int]],
         mappings: Sequence[Mapping[str, str]]) -> None:
    similarity = _similarities([unit.centroid for unit in units])
    parts = []
    for cluster in clusters:
        members = "、".join(f"第 {units[i].piece + 1} 段的 {units[i].label}" for i in cluster)
        name = mappings[units[cluster[0]].piece][units[cluster[0]].label]
        sims = [similarity[(i, j)] for i in cluster for j in cluster if i < j]
        evidence = (f"最低相似度 {min(sims):.2f}" if sims
                    else "沒有足夠長的發言取嵌入" if units[cluster[0]].centroid is None else "沒有配到別人")
        parts.append(f"{name}：{members}（{evidence}）")
    logger.info("跨段的說話者對齊：" + "；".join(parts))


def _people(pieces: Sequence[Piece]) -> List[_Speaker]:
    first: Dict[str, float] = {}
    talk: Dict[str, List[Span]] = {}
    for piece in pieces:
        for segment in piece.segments:
            label = segment.get("speaker")
            if label is not None:
                first[label] = min(first.get(label, math.inf), piece.start + float(segment["start"]))
                talk.setdefault(label, [])
        for start, end, label in _with_ends(piece.segments, piece.duration):
            if label is not None and end > start:
                talk[label].append((piece.start + start, piece.start + end))
    return [_Speaker(label, first[label], _union(talk[label]))
            for label in sorted(first, key=lambda name: (first[name], name))]


def _union(spans: Iterable[Span]) -> List[Span]:
    merged: List[Span] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _overlap(a: Sequence[Span], b: Sequence[Span]) -> float:
    total, i, j = 0.0, 0, 0
    while i < len(a) and j < len(b):
        total += max(0.0, min(a[i][1], b[j][1]) - max(a[i][0], b[j][0]))
        if a[i][1] <= b[j][1]:
            i += 1
        else:
            j += 1
    return total


def _converge_groups(people: Sequence[_Speaker],
                     speaker_count: int) -> Tuple[List[List[int]], List[str], Optional[str]]:
    biggest = max(range(len(people)), key=lambda i: people[i].seconds)
    steps: List[str] = []
    absorbed: List[int] = []
    minor = sorted((i for i in range(len(people))
                    if i != biggest and (people[i].seconds < MIN_TALK_SECONDS or people[i].centroid is None)),
                   key=lambda i: (people[i].seconds, i))
    for i in minor:
        if len(people) - len(absorbed) <= speaker_count:
            break
        absorbed.append(i)
        why = ("取不到嵌入" if people[i].centroid is None
               else f"說話合計 {people[i].seconds:.1f} 秒")
        steps.append(f"{people[i].label}（{why}）併進說最多話的 {people[biggest].label}")

    similarity = _similarities([person.centroid for person in people])
    overlaps = {(i, j): _overlap(people[i].talk, people[j].talk)
                for i in range(len(people)) for j in range(i + 1, len(people))}
    clusters = [[i] for i in range(len(people)) if i not in absorbed]
    stopped: Optional[str] = None
    while len(clusters) > speaker_count:
        best = _best_pair(clusters, similarity,
                          lambda i, j: overlaps[(min(i, j), max(i, j))] >= OVERLAP_APART_SECONDS)
        if best is None:
            stopped = "其餘的任兩群之間都有人同時說話，或有一群取不到嵌入"
            break
        if best[0] < CONVERGE_THRESHOLD:
            stopped = f"最像的兩群平均相似度 {best[0]:.2f}，不到 {CONVERGE_THRESHOLD}"
            break
        _, x, y = best
        steps.append(f"{_names(people, clusters[y])} 併進 {_names(people, clusters[x])}"
                     f"（平均相似度 {best[0]:.2f}）")
        _join(clusters, best)
    for cluster in clusters:
        if biggest in cluster:
            cluster[:] = sorted(cluster + absorbed)
    return clusters, steps, stopped


def _names(people: Sequence[_Speaker], cluster: Sequence[int]) -> str:
    return "、".join(people[i].label for i in cluster)


def _log_convergence(people: Sequence[_Speaker], speaker_count: int, mapping: Mapping[str, str],
                     steps: Sequence[str], stopped: Optional[str], seconds: float) -> None:
    left = len(set(mapping.values()))
    renamed = "、".join(f"{label}→{name}" for label, name in mapping.items() if label != name)
    parts = [f"照所選人數收斂說話者：模型分出 {len(people)} 位，所選 {speaker_count} 位，收斂後 {left} 位"
             f"（取嵌入與分群 {seconds:.1f} 秒）", "；".join(steps),
             f"停下：{stopped}，結果比所選多" if stopped else "", f"對應：{renamed}" if renamed else ""]
    logger.info("。".join(part for part in parts if part))
