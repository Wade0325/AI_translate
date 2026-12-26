from __future__ import annotations

import html
import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, cast

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.speaker_count import SpeakerCount, from_column, is_single
from app.core.word_timings import aligner_words, words_match
from app.database.models import TranscriptionLog
from app.repositories.correction_repository import CorrectionRepository
from app.repositories.history_repository import HistoryRepository
from app.repositories.transcript_segment_repository import TranscriptSegmentRepository
from app.services.transcription.models import TranscriptionTaskResult
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


class OutputFormat(StrEnum):
    SRT = "srt"
    VTT = "vtt"
    LRC = "lrc"
    TXT = "txt"


class Version(StrEnum):
    """下載哪一個版本（#346）。字串是下載端點的 ``version`` 參數，前端照它送，不要改既有的值。"""

    CORRECTED = "corrected"
    ORIGINAL = "original"


class SpeakerLabels(StrEnum):
    NONE = "none"
    IF_SEVERAL = "if_several"
    ALWAYS = "always"


class OutputFiles(BaseModel):
    lrc: str
    srt: str
    vtt: str
    txt: str


def for_task(
    db: Session,
    task: TranscriptionLog,
    fmt: OutputFormat,
    version: Version,
) -> Optional[str]:
    segments = _segments(db, task, version)
    if segments:
        names = CorrectionRepository.speaker_names(db, task.task_uuid) if version == Version.CORRECTED else {}
        return for_segments(segments, fmt, speaker_labels=task_speaker_labels(task), speaker_names=names)
    stored_lrc = HistoryRepository().resolve_lrc_content(db, task, backfill=True)
    if not stored_lrc:
        return None
    return getattr(convert_from_lrc(stored_lrc), fmt.value)


def _segments(db: Session, task: TranscriptionLog, version: Version) -> List[Dict[str, Any]]:
    if version == Version.CORRECTED:
        return CorrectionRepository.corrected_version(db, task.task_uuid)
    return TranscriptSegmentRepository.segments_for_task(db, task.task_uuid)


def for_segments(
    segments: Sequence[Mapping[str, Any]],
    fmt: OutputFormat,
    *,
    speaker_labels: SpeakerLabels,
    speaker_names: Mapping[str, str],
) -> str:
    lines = _labelled_lines(segments, speaker_labels)
    return _render(lines, fmt, speaker_names) if lines else ""


def for_result(result: TranscriptionTaskResult, *,
               speaker_labels: SpeakerLabels = SpeakerLabels.ALWAYS) -> OutputFiles:
    lines = _labelled_lines(result.segments, speaker_labels)
    if not lines:
        return OutputFiles(lrc="", srt="", vtt="", txt="")
    return OutputFiles(**{fmt.value: _render(lines, fmt, {}) for fmt in OutputFormat})


def frozen_copy(result: TranscriptionTaskResult) -> str:
    return _render(_lines(result.segments, labels=True), OutputFormat.LRC, {})


def speaker_labels_for(speaker_count: Optional[SpeakerCount],
                       multi_speaker: Optional[bool]) -> SpeakerLabels:
    if speaker_count is None:
        return SpeakerLabels.NONE if multi_speaker is False else SpeakerLabels.ALWAYS
    return SpeakerLabels.NONE if is_single(speaker_count) else SpeakerLabels.IF_SEVERAL


def task_speaker_labels(task: TranscriptionLog) -> SpeakerLabels:
    return speaker_labels_for(from_column(cast(Optional[str], task.speaker_count)),
                              cast(Optional[bool], task.multi_speaker))


def speakers_in_task(db: Session, task: TranscriptionLog, version: Version) -> int:
    return speakers_in_output(_segments(db, task, version), task_speaker_labels(task))


def speakers_in_output(segments: Sequence[Mapping[str, Any]], rule: SpeakerLabels) -> int:
    if not any(_one_line(s.get("text") or "") for s in segments):
        return 0
    if rule is SpeakerLabels.NONE:
        return 1
    return max(len(_speaker_ids(segments)), 1)


def convert_from_lrc(lrc_text: str) -> OutputFiles:
    if not lrc_text or not lrc_text.strip():
        logger.warning("LRC 是空的，四種輸出格式都是空的")
        return OutputFiles(lrc="", srt="", vtt="", txt="")
    cues = parse_lrc(lrc_text)
    if not cues:
        logger.warning("LRC 解析不出任何有時間戳的行，只能下載 LRC")
        return OutputFiles(lrc=lrc_text, srt="", vtt="", txt="")
    return OutputFiles(lrc=lrc_text, srt=_srt(cues), vtt=_vtt(cues), txt=_txt(cues))


@dataclass(frozen=True)
class Cue:
    time: float
    text: str
    end: Optional[float] = None
    speaker: Optional[str] = None


_LRC_LINE_RE = re.compile(r"\[(\d{2,3}):(\d{2})\.(\d{2,3})\](.*)")
_GEMINI_SPEAKER_RE = re.compile(r"^\s*Speaker\s+[A-Z]:\s*")


def parse_lrc(lrc_text: str) -> List[Cue]:
    cues: List[Cue] = []
    for line in (lrc_text or "").strip().split("\n"):
        match = _LRC_LINE_RE.match(line)
        if match:
            cues.append(Cue(_stamp_seconds(match),
                            _GEMINI_SPEAKER_RE.sub("", match.group(4).strip())))
    return cues


MAX_LINE_SECONDS = 12.0
_SENTENCE_END_RE = re.compile(r"(?<=[。．！？!?…])")
_CLAUSE_END_RE = re.compile(r"(?<=[、，,])")


@dataclass(frozen=True)
class _Line:
    start: float
    text: str
    end: Optional[float]
    speaker: Optional[str] = None
    words: Optional[Tuple[Mapping[str, Any], ...]] = None


def _labelled_lines(segments: Sequence[Mapping[str, Any]], rule: SpeakerLabels) -> List[_Line]:
    labels = (rule is SpeakerLabels.ALWAYS
              or (rule is SpeakerLabels.IF_SEVERAL and len(_speaker_ids(segments)) >= 2))
    return _lines(segments, labels=labels)


def _speaker_ids(segments: Sequence[Mapping[str, Any]]) -> set:
    return {s["speaker"] for s in segments if s.get("speaker") and _one_line(s.get("text") or "")}


def _lines(segments: Sequence[Mapping[str, Any]], *, labels: bool) -> List[_Line]:
    lines: List[_Line] = []
    unmatched: List[float] = []
    for segment in sorted(segments, key=lambda s: s["start"]):
        text = _one_line(segment.get("text") or "")
        if not text:
            continue
        words = segment.get("words") or None
        if words and not words_match(text, words):
            unmatched.append(segment["start"])
            words = None
        speaker = segment.get("speaker") if labels else None
        lines.extend(_segment_lines(segment["start"], segment.get("end"), speaker, text, words))
    if unmatched:
        logger.warning(f"{len(unmatched)} 個片段的逐字時間對不上文字，這些片段整段一行"
                       f"（第一個從 {unmatched[0]:.2f} 秒開始）")
    return lines


_LINE_BREAK_RE = re.compile(r"\s*[\n\r\v\f\x1c-\x1e\x85  ]\s*")


def _one_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text).strip()


def _label(speaker: Optional[str], names: Mapping[str, str]) -> str:
    if not speaker:
        return ""
    return f"[{names.get(speaker) or speaker}] "


def _segment_lines(
    segment_start: float,
    segment_end: Optional[float],
    speaker: Optional[str],
    text: str,
    words: Optional[Sequence[Mapping[str, Any]]],
) -> List[_Line]:
    whole = [_Line(segment_start, text, segment_end, speaker)]
    if not words:
        return whole

    starts = [round(w["start"] - segment_start, 3) for w in words]
    ends = [round(w["end"] - segment_start, 3) for w in words]

    lines: List[_Line] = []
    offset = 0
    pending = ""
    for sentence in _split_keep(text, _SENTENCE_END_RE):
        count = _count_words(sentence)
        if count == 0:
            pending += sentence
            continue
        pieces = [(pending + sentence, offset)]
        pending = ""
        if ends[offset + count - 1] - starts[offset] > MAX_LINE_SECONDS:
            pieces = _split_at_clauses(pieces[0][0], offset, starts, ends)
        lasts = [first - 1 for _, first in pieces[1:]] + [offset + count - 1]
        for (piece, first), last in zip(pieces, lasts, strict=True):
            lines.append(_Line(words[first]["start"], piece.strip(),
                               words[last]["end"], speaker, tuple(words[first:last + 1])))
        offset += count
    if pending and lines:
        lines[-1] = replace(lines[-1], text=lines[-1].text + pending)
    return lines or whole


def _split_at_clauses(
    sentence: str, offset: int, starts: List[float], ends: List[float],
) -> List[Tuple[str, int]]:
    clauses = _split_keep(sentence, _CLAUSE_END_RE)
    if len(clauses) < 2:
        return [(sentence, offset)]
    pieces: List[Tuple[str, int]] = []
    piece, first = "", None
    position = offset
    for clause in clauses:
        count = _count_words(clause)
        if count == 0:
            piece += clause
            continue
        if first is not None and ends[position + count - 1] - starts[first] > MAX_LINE_SECONDS:
            pieces.append((piece, first))
            piece, first = "", None
        if first is None:
            first = position
        piece += clause
        position += count
    if piece:
        pieces.append((piece, first if first is not None else offset))
    return pieces


def _split_keep(text: str, pattern: re.Pattern) -> List[str]:
    return [part for part in pattern.split(text) if part.strip()]


def _count_words(text: str) -> int:
    return len(aligner_words(text))


MAX_SUBTITLE_WIDTH = 32.0
MAX_SUBTITLE_WIDTH_JAPANESE = 26.0
"""Netflix Timed Text Style Guide 的每行上限（繁中 16、日文 13）乘上最多兩行。"""

_READING_MARKS = "、，,"


def _subtitle_pieces(line: _Line, label: str) -> List[_Line]:
    limit = MAX_SUBTITLE_WIDTH_JAPANESE if _has_kana(line.text) else MAX_SUBTITLE_WIDTH
    if line.words is None or _width(label + line.text) <= limit:
        return [line]
    pieces = _split_to_width(line.text, max(limit - _width(label), limit / 2))
    counts = [_count_words(piece) for piece in pieces]
    if len(pieces) == 1 or sum(counts) != len(line.words):
        return [line]
    subtitles: List[_Line] = []
    first = 0
    for piece, count in zip(pieces, counts, strict=True):
        words = line.words[first:first + count]
        subtitles.append(_Line(words[0]["start"], piece, words[-1]["end"], line.speaker, words))
        first += count
    return subtitles


def _split_to_width(text: str, limit: float) -> List[str]:
    if _width(text) <= limit:
        return [text]
    cut = _cut(text)
    if cut is None:
        return [text]
    return _split_to_width(text[:cut].strip(), limit) + _split_to_width(text[cut:].strip(), limit)


def _cut(text: str) -> Optional[int]:
    total_words = _count_words(text)
    cuts = [cut for cut in range(1, len(text))
            if _may_start(text[cut]) and not _is_opening(text[cut - 1])
            and _count_words(text[:cut]) and _count_words(text[cut:])
            and _count_words(text[:cut]) + _count_words(text[cut:]) == total_words]
    if not cuts:
        return None
    total = _width(text)

    def off_middle(cut: int) -> float:
        return abs(_width(text[:cut]) - total / 2)

    def balanced(cut: int) -> bool:
        return min(_width(text[:cut]), total - _width(text[:cut])) >= total / 3

    preferences = (
        lambda cut: text[cut - 1] in _READING_MARKS or _is_opening(text[cut]),
        lambda cut: text[cut - 1].isspace() or text[cut].isspace(),
        lambda cut: _is_hiragana(text[cut - 1]) and not _is_hiragana(text[cut])
        and _count_words(text[cut]) == 1,
    )
    for preferred in preferences:
        candidates = [cut for cut in cuts if preferred(cut) and balanced(cut)]
        if candidates:
            return min(candidates, key=off_middle)
    return min(cuts, key=off_middle)


def _width(text: str) -> float:
    return sum(1.0 if unicodedata.east_asian_width(char) in "FW" else 0.5 for char in text)


def _may_start(char: str) -> bool:
    return _count_words(char) == 1 or char.isspace() or _is_opening(char)


def _is_opening(char: str) -> bool:
    return unicodedata.category(char) in ("Ps", "Pi")


def _has_kana(text: str) -> bool:
    return any(_is_hiragana(char) or "゠" <= char <= "ヿ" or "ｦ" <= char <= "ﾟ"
               for char in text)


def _is_hiragana(char: str) -> bool:
    return "ぁ" <= char <= "ゟ"


def _render(lines: Sequence[_Line], fmt: OutputFormat, names: Mapping[str, str]) -> str:
    if fmt == OutputFormat.LRC:
        return "\n".join(_lrc_timestamp(line.start) + _label(line.speaker, names) + line.text for line in lines)
    if fmt == OutputFormat.TXT:
        return _txt(_cues(lines, names))
    pieces = [piece for line in lines for piece in _subtitle_pieces(line, _label(line.speaker, names))]
    subtitles = _cues(pieces, names)
    return _srt(subtitles) if fmt == OutputFormat.SRT else _vtt(subtitles)


def _cues(lines: Sequence[_Line], names: Mapping[str, str]) -> List[Cue]:
    return [Cue(_lrc_seconds(line.start), (_label(line.speaker, names) + line.text).strip(), line.end, line.speaker)
            for line in lines]


def _lrc_timestamp(seconds: float) -> str:
    hundredths = int(Decimal(seconds).quantize(Decimal("0.01"), ROUND_HALF_EVEN) * 100)
    minutes, rest = divmod(hundredths, 6_000)
    whole_seconds, fraction = divmod(rest, 100)
    return f"[{minutes:02d}:{whole_seconds:02d}.{fraction:02d}]"


def _lrc_seconds(seconds: float) -> float:
    match = _LRC_LINE_RE.match(_lrc_timestamp(seconds))
    return _stamp_seconds(match) if match else seconds


def _stamp_seconds(match: re.Match) -> float:
    minutes, seconds, fraction = match.group(1, 2, 3)
    return int(minutes) * 60 + int(seconds) + float(f"0.{fraction}")


def _milliseconds(seconds: float) -> int:
    return round(max(seconds, 0.0) * 1000)


def _timestamp(milliseconds: int, separator: str) -> str:
    hours, rest = divmod(milliseconds, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{millis:03d}"


MIN_CUE_SECONDS = 0.8

_LAST_LINE_SECONDS = 5.0


def _subtitles(cues: Sequence[Cue]) -> List[Tuple[Cue, int, int]]:
    """WebVTT 規定字幕依開始時間排列，SRT 照做。"""
    ordered = sorted(cues, key=lambda cue: cue.time)
    starts = [_milliseconds(cue.time) for cue in ordered]
    speakers = [_speaker(cue) for cue in ordered]
    starts_by_speaker: Dict[Optional[str], List[int]] = {}
    for speaker, start in zip(speakers, starts, strict=True):
        starts_by_speaker.setdefault(speaker, []).append(start)

    subtitles: List[Tuple[Cue, int, int]] = []
    for cue, start, speaker in zip(ordered, starts, speakers, strict=True):
        next_start = _first_after(starts, start)
        if cue.end is not None:
            end = _milliseconds(cue.end)
        elif next_start is not None:
            end = next_start
        else:
            end = _milliseconds(cue.time + _LAST_LINE_SECONDS)
        end = max(end, start + round(MIN_CUE_SECONDS * 1000))
        own_next_start = _first_after(starts_by_speaker[speaker], start)
        if own_next_start is not None:
            end = min(end, own_next_start)
        subtitles.append((cue, start, end))
    return subtitles


def _first_after(sorted_starts: Sequence[int], start: int) -> Optional[int]:
    later = bisect_right(sorted_starts, start)
    return sorted_starts[later] if later < len(sorted_starts) else None


_SPEAKER_LABEL_RE = re.compile(r"\[S\d+\]|Speaker\s*(?:[0-9]+|[A-Z])\s*[:：]")
_SPEAKER_ID_RE = re.compile(r"S(\d+)")


def _speaker(cue: Cue) -> Optional[str]:
    if cue.speaker is not None:
        return cue.speaker if _SPEAKER_ID_RE.fullmatch(cue.speaker) else None
    match = _SPEAKER_LABEL_RE.match(cue.text)
    return re.sub(r"[\s:：\[\]]", "", match.group(0)) if match else None


SPEAKER_COLORS: Tuple[Optional[str], ...] = (None, "#FFDD55", "#66CCFF", "#7FE0A0")
"""照 BBC Subtitle Guidelines §8.3 的順序（白、黃、青、綠）把純色調柔：
純色在紅色弱的眼裡黃和綠只差 4。
"""

VTT_COLOR_CLASSES: Tuple[Optional[str], ...] = (None, "yellow", "cyan", "lime")
"""WebVTT 規格預設的顏色類別（§5.1 Default text colors）。"""

def _color_index(cue: Cue) -> int:
    match = _SPEAKER_ID_RE.fullmatch(_speaker(cue) or "")
    return int(match.group(1)) % len(SPEAKER_COLORS) if match else 0


def _srt(cues: Sequence[Cue]) -> str:
    """SRT 沒有規格，也沒有跳脫的寫法：VLC 3.0 與 ffmpeg 都不解 ``&amp;`` 這類
    字元參照，跳脫了反而照字面顯示「&amp;」。
    """
    blocks: List[str] = []
    for number, (cue, start, end) in enumerate(_subtitles(cues), start=1):
        color = SPEAKER_COLORS[_color_index(cue)]
        colored = f'<font color="{color}">{cue.text}</font>' if color else cue.text
        blocks += [str(number), f"{_timestamp(start, ',')} --> {_timestamp(end, ',')}", colored, ""]
    return "\n".join(blocks)


def _vtt(cues: Sequence[Cue]) -> str:
    """不寫 STYLE 區塊：用 ffmpeg 7.0 之前版本解碼的播放器遇到 STYLE 區塊，
    整份字幕都不顯示，也沒有錯誤訊息（#271）。

    文字依 WebVTT 規格跳脫：字幕文字裡的 & 與 < 要寫成字元參照（§4.2.2），
    字幕內容不能有「-->」（§4.1）。
    """
    blocks = ["WEBVTT", ""]
    for cue, start, end in _subtitles(cues):
        escaped = html.escape(cue.text, quote=False)
        color = VTT_COLOR_CLASSES[_color_index(cue)]
        blocks += [f"{_timestamp(start, '.')} --> {_timestamp(end, '.')}",
                   f"<c.{color}>{escaped}</c>" if color else escaped, ""]
    return "\n".join(blocks)


def _txt(cues: Sequence[Cue]) -> str:
    return "\n".join(cue.text for cue in cues)
