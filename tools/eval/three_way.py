from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import opencc
from rapidfuzz.distance import Levenshtein

from . import lrc, mer, reference_set
from .cli import UsageError, _refuse_writing_references, _tool_version, default_lab_dir
from .reference_set import DOUBT_RE, UNCLEAR, UTT_RE

Category = Literal["models_agree", "all_differ", "source_with_one"]
CATEGORIES: tuple[Category, ...] = ("models_agree", "all_differ", "source_with_one")
CATEGORY_LABELS: dict[Category, str] = {
    "models_agree": "兩個模型一致、底稿不同",
    "all_differ": "三方都不同",
    "source_with_one": "底稿和其中一個模型一致",
}
Choice = Literal["source", "first", "second", "custom", "unclear"]
CHOICES: tuple[Choice, ...] = ("source", "first", "second", "custom", "unclear")

SECONDS_PER_CHAR_CAP = 0.4

PAGE_TEMPLATE = Path(__file__).with_name("three_way_page.html")

_T2S = opencc.OpenCC("t2s")


@dataclass(frozen=True)
class Token:
    text: str
    line: int
    start: int
    end: int


@dataclass
class _Char:
    ch: str
    start: int
    end: int


def _regex_drop(chars: list[_Char], pattern: re.Pattern[str],
                replacement: str | None = None) -> list[_Char]:
    text = "".join(c.ch for c in chars)
    out: list[_Char] = []
    pos = 0
    for m in pattern.finditer(text):
        out.extend(chars[pos:m.start()])
        if replacement is not None and m.end() > m.start():
            out.append(_Char(replacement, chars[m.start()].start, chars[m.end() - 1].end))
        pos = m.end()
    out.extend(chars[pos:])
    return out


def _map_each(chars: list[_Char], convert) -> list[_Char]:
    out: list[_Char] = []
    for c in chars:
        out.extend(_Char(ch, c.start, c.end) for ch in convert(c.ch))
    return out


def tokenize_with_offsets(text: str, line: int) -> list[Token]:
    chars = [_Char(ch, i, i + 1) for i, c in enumerate(text)
             for ch in unicodedata.normalize("NFKC", c)]
    chars = _regex_drop(chars, re.compile(re.escape(unicodedata.normalize("NFKC", UNCLEAR))),
                        replacement=mer.UNK)
    chars = _regex_drop(chars, DOUBT_RE)
    chars = _regex_drop(chars, re.compile(re.escape("(?)")))
    chars = _regex_drop(chars, mer.NON_SPEECH_RE)

    joined = "".join(c.ch for c in chars)
    converted = _T2S.convert(joined)
    if len(converted) == len(joined):
        chars = [_Char(ch, c.start, c.end) for ch, c in zip(converted, chars, strict=True)]
    else:
        chars = _map_each(chars, _T2S.convert)
    chars = _map_each(chars, lambda ch: ch.replace("着", "著").lower())

    joined = "".join(c.ch for c in chars)
    tokens = [Token(m.group(), line, chars[m.start()].start, chars[m.end() - 1].end)
              for m in mer.TOKEN_RE.finditer(joined)]
    tokens = [t for t in tokens if t.text not in mer.FILLERS]
    return [Token(mer.DIGIT_ZH.get(t.text, t.text), t.line, t.start, t.end)
            for t in _collapse_spelled_letters(tokens)]


def _collapse_spelled_letters(tokens: Sequence[Token]) -> list[Token]:
    out: list[Token] = []
    run: list[Token] = []

    def flush() -> None:
        if len(run) >= 2:
            out.append(Token("".join(t.text for t in run), run[0].line, run[0].start, run[-1].end))
        else:
            out.extend(run)
        run.clear()

    for t in tokens:
        if len(t.text) == 1 and t.text.isascii() and t.text.isalpha():
            run.append(t)
        else:
            flush()
            out.append(t)
    flush()
    return out


def check_tokenization(text: str) -> bool:
    return [t.text for t in tokenize_with_offsets(text, 0)] == mer.tokenize(text)


@dataclass
class SourceLine:
    raw_index: int
    prefix: str
    text: str
    speaker: str
    seconds: float | None


@dataclass
class SourceText:
    path: Path
    name: str
    start: float
    end: float
    raw_lines: list[str]
    lines: list[SourceLine]


def _ts_seconds(ts: str | None) -> float | None:
    if not ts:
        return None
    parts = ts.split(":")
    try:
        seconds = 0.0
        for part in parts:
            seconds = seconds * 60 + float(part)
    except ValueError:
        return None
    return seconds


def read_source(path: Path) -> SourceText:
    excerpt = reference_set.read_reference(path, allow_draft=True)
    raw = path.read_text(encoding="utf-8").splitlines()
    lines: list[SourceLine] = []
    for i, line in enumerate(raw):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = UTT_RE.match(s)
        if m is None:
            continue
        text = m.group("text").strip()
        if not text:
            continue
        lead = line[:len(line) - len(line.lstrip())]
        lines.append(SourceLine(raw_index=i, prefix=lead + s[:m.start("text")], text=text,
                                speaker=m.group("spk"), seconds=_ts_seconds(m.group("ts"))))
    if not lines:
        raise UsageError(f"{path.name} 沒有任何一句：底稿至少要有一行「代號: 文字」。")
    return SourceText(path=path, name=excerpt.name, start=excerpt.start, end=excerpt.end,
                      raw_lines=raw, lines=lines)


@dataclass
class Transcript:
    path: Path
    label: str
    lines: list[lrc.Line]


def _label(path: Path) -> str:
    manifest = path.with_name(f"{path.stem}.manifest.json")
    if manifest.is_file():
        try:
            model = json.loads(manifest.read_text(encoding="utf-8"))["request"]["model"]
        except (ValueError, KeyError, TypeError):
            model = None
        if isinstance(model, str) and model:
            return model
    return path.parent.name or path.stem


def read_transcript(path: Path, start: float, end: float) -> Transcript:
    if not path.is_file():
        raise UsageError(f"找不到轉錄結果：{path}")
    lines = [line for line in lrc.read(path).lines if start <= line.seconds < end]
    return Transcript(path=path, label=_label(path), lines=lines)


@dataclass
class _Alignment:
    ranges: list[tuple[int, int]]
    bad: list[bool]


def _align(source: Sequence[str], hyp: Sequence[str]) -> _Alignment:
    n = len(source)
    token_range: dict[int, tuple[int, int]] = {}
    token_bad: dict[int, bool] = {}
    inserted: dict[int, tuple[int, int]] = {}
    for op in Levenshtein.opcodes(list(source), list(hyp)):
        i1, i2, j1, j2 = op.src_start, op.src_end, op.dest_start, op.dest_end
        if op.tag == "insert":
            inserted[i1] = (j1, j2)
            continue
        width = i2 - i1
        for k in range(width):
            if op.tag == "delete":
                token_range[i1 + k] = (j1, j1)
            else:
                token_range[i1 + k] = (j1 + k * (j2 - j1) // width,
                                       j1 + (k + 1) * (j2 - j1) // width)
            token_bad[i1 + k] = op.tag != "equal"

    ranges: list[tuple[int, int]] = []
    bad: list[bool] = []
    cursor = 0
    for g in range(n + 1):
        j1, j2 = inserted.get(g, (cursor, cursor))
        ranges.append((j1, j2))
        bad.append(j2 > j1)
        cursor = j2
        if g < n:
            ranges.append(token_range[g])
            bad.append(token_bad[g])
            cursor = token_range[g][1]
    for i, t in enumerate(source):
        if t == mer.UNK:
            bad[2 * i] = bad[2 * i + 1] = bad[2 * i + 2] = False
    return _Alignment(ranges, bad)


@dataclass
class Variant:
    text: str
    tokens: list[str]
    context: str
    start: int
    end: int

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "context": self.context, "start": self.start, "end": self.end}


@dataclass
class Spot:
    id: int
    line: int
    category: Category
    seconds: float | None
    end_seconds: float | None
    source: Variant
    first: Variant
    second: Variant

    def to_dict(self) -> dict[str, Any]:
        s, a, b = self.source.tokens, self.first.tokens, self.second.tokens
        return {"id": self.id, "line": self.line, "category": self.category,
                "seconds": _round(self.seconds), "end_seconds": _round(self.end_seconds),
                "source": self.source.to_dict(), "first": self.first.to_dict(),
                "second": self.second.to_dict(),
                "same": {"first_second": a == b, "source_first": s == a, "source_second": s == b}}


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 2)


def categorize(source: Sequence[str], first: Sequence[str], second: Sequence[str]) -> Category | None:
    s, a, b = list(source), list(first), list(second)
    if s == a == b:
        return None
    if s in (a, b):
        return "source_with_one"
    if a == b:
        return "models_agree"
    return "all_differ"


def _joined_text(pieces: Sequence[str]) -> str:
    out = ""
    for p in pieces:
        if out and p and out[-1].isascii() and out[-1].isalnum() and p[0].isascii() and p[0].isalnum():
            out += " "
        out += p
    return out


@dataclass
class _Side:
    transcript: Transcript
    tokens: list[Token] = field(default_factory=list)

    def __post_init__(self) -> None:
        for k, line in enumerate(self.transcript.lines):
            self.tokens.extend(tokenize_with_offsets(line.text, k))

    def variant(self, j1: int, j2: int) -> Variant:
        toks = self.tokens[j1:j2]
        lines = self.transcript.lines
        anchor_char = 0
        if toks:
            first_line, last_line = toks[0].line, toks[-1].line
        else:
            anchor = self._anchor(j1)
            if anchor is None:
                return Variant("", [], "", 0, 0)
            first_line = last_line = anchor[0]
            anchor_char = anchor[1]
        context_parts: list[str] = []
        offsets: dict[int, int] = {}
        for k in range(first_line, last_line + 1):
            offsets[k] = len(" ".join(context_parts)) + (1 if context_parts else 0)
            context_parts.append(lines[k].text)
        context = " ".join(context_parts)
        if not toks:
            pos = offsets[first_line] + anchor_char
            return Variant("", [], context, pos, pos)
        pieces: list[str] = []
        for k in range(first_line, last_line + 1):
            in_line = [t for t in toks if t.line == k]
            if in_line:
                pieces.append(lines[k].text[in_line[0].start:in_line[-1].end])
        return Variant(_joined_text(pieces), [t.text for t in toks], context,
                       offsets[first_line] + toks[0].start, offsets[last_line] + toks[-1].end)

    def _anchor(self, j: int) -> tuple[int, int] | None:
        if 0 < j <= len(self.tokens):
            return self.tokens[j - 1].line, self.tokens[j - 1].end
        if self.tokens:
            return self.tokens[0].line, self.tokens[0].start
        return None

    def seconds_at(self, line: int, char: int) -> float:
        lines = self.transcript.lines
        here = lines[line]
        length = max(1, len(here.text))
        span = length * SECONDS_PER_CHAR_CAP
        if line + 1 < len(lines) and lines[line + 1].seconds > here.seconds:
            span = min(span, lines[line + 1].seconds - here.seconds)
        return here.seconds + span * min(1.0, char / length)

    def time_span(self, j1: int, j2: int) -> tuple[float, float] | None:
        if j2 > j1:
            a, b = self.tokens[j1], self.tokens[j2 - 1]
            return self.seconds_at(a.line, a.start), self.seconds_at(b.line, b.end)
        anchor = self._anchor(j1)
        if anchor is None:
            return None
        t = self.seconds_at(*anchor)
        return t, t


def _source_time_span(source: SourceText, line: int, start: int, end: int) -> tuple[float, float] | None:
    here = source.lines[line]
    if here.seconds is None:
        return None
    length = max(1, len(here.text))
    span = length * SECONDS_PER_CHAR_CAP
    following = next((s.seconds for s in source.lines[line + 1:] if s.seconds is not None), source.end)
    if following > here.seconds:
        span = min(span, following - here.seconds)

    def at(char: int) -> float:
        return here.seconds + span * min(1.0, char / length)

    return at(start), at(end)


@dataclass
class Comparison:
    source: SourceText
    first: Transcript
    second: Transcript
    spots: list[Spot]
    source_tokens: int
    unmatched_lines: dict[str, int]

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {"lines": len(self.source.lines), "tokens": self.source_tokens,
                               "spots": len(self.spots)}
        for c in CATEGORIES:
            out[c] = sum(1 for s in self.spots if s.category == c)
        return out


def _gap_line(g: int, src_tokens: Sequence[Token], sides: Sequence[_Side],
              alignments: Sequence[_Alignment]) -> int:
    if not src_tokens:
        return 0
    if g == 0:
        return src_tokens[0].line
    before = src_tokens[g - 1].line
    if g == len(src_tokens) or src_tokens[g].line == before:
        return before
    for side, a in zip(sides, alignments, strict=True):
        j1, j2 = a.ranges[2 * g]
        k1, k2 = a.ranges[2 * g + 1]
        if j2 > j1 and k2 > k1 and side.tokens[j1].line == side.tokens[k1].line:
            return src_tokens[g].line
    return before


def compare(source: SourceText, first: Transcript, second: Transcript) -> Comparison:
    src_tokens: list[Token] = []
    for k, line in enumerate(source.lines):
        src_tokens.extend(tokenize_with_offsets(line.text, k))
    sides = [_Side(first), _Side(second)]
    unmatched = {
        "source": sum(1 for line in source.lines if not check_tokenization(line.text)),
        "first": sum(1 for line in first.lines if not check_tokenization(line.text)),
        "second": sum(1 for line in second.lines if not check_tokenization(line.text)),
    }
    src_texts = [t.text for t in src_tokens]
    alignments = [_align(src_texts, [t.text for t in side.tokens]) for side in sides]

    n = len(src_tokens)
    gap_line = [_gap_line(g, src_tokens, sides, alignments) for g in range(n + 1)]

    def line_of(p: int) -> int:
        return src_tokens[p // 2].line if p % 2 else gap_line[p // 2]

    bad = [p for p in range(2 * n + 1) if any(a.bad[p] for a in alignments)]
    runs: list[tuple[int, int]] = []
    for p in bad:
        if runs:
            p0, last = runs[-1]
            joined = p - last == 1 or (p - last == 2 and (last + 1) % 2 == 0)
            if joined and line_of(p) == line_of(p0):
                runs[-1] = (p0, p)
                continue
        runs.append((p, p))

    spots: list[Spot] = []
    for p0, p1 in runs:
        line = line_of(p0)
        token_positions = [p for p in range(p0, p1 + 1) if p % 2]
        src_span = [src_tokens[p // 2] for p in token_positions]
        text = source.lines[line].text
        if src_span:
            s0, s1 = src_span[0].start, src_span[-1].end
        else:
            g = p0 // 2
            if n == 0:
                s0 = s1 = 0
            elif g > 0 and src_tokens[g - 1].line == line:
                s0 = s1 = src_tokens[g - 1].end
            else:
                s0 = s1 = src_tokens[g].start
        src_variant = Variant(text[s0:s1], [t.text for t in src_span], text, s0, s1)
        variants: list[Variant] = []
        heard: list[tuple[float, float]] = []
        anchors: list[tuple[float, float]] = []
        for side, a in zip(sides, alignments, strict=True):
            j1, j2 = a.ranges[p0][0], a.ranges[p1][1]
            variants.append(side.variant(j1, j2))
            span = side.time_span(j1, j2)
            if span is not None:
                (heard if j2 > j1 else anchors).append(span)
        category = categorize(src_variant.tokens, variants[0].tokens, variants[1].tokens)
        if category is None:
            continue
        from_source = None if heard else _source_time_span(source, line, s0, s1)
        times = heard or ([from_source] if from_source is not None else anchors)
        if times:
            seconds, end_seconds = min(min(t) for t in times), max(max(t) for t in times)
        else:
            seconds = end_seconds = source.lines[line].seconds
        spots.append(Spot(id=len(spots) + 1, line=line, category=category, seconds=seconds,
                          end_seconds=end_seconds, source=src_variant, first=variants[0],
                          second=variants[1]))
    return Comparison(source=source, first=first, second=second, spots=spots, source_tokens=n,
                      unmatched_lines=unmatched)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def audio_src(audio: Path, page_dir: Path) -> str:
    try:
        rel = os.path.relpath(audio.resolve(), page_dir.resolve())
    except ValueError:
        return audio.resolve().as_uri()
    return quote(Path(rel).as_posix())


def _digest(spots: list[dict[str, Any]], source_sha: str, system_shas: list[str]) -> str:
    placed = [{k: v for k, v in spot.items() if k not in ("seconds", "end_seconds")} for spot in spots]
    blob = json.dumps({"spots": placed, "source": source_sha, "systems": system_shas},
                      ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def to_payload(result: Comparison, audio: Path | None, out_dir: Path) -> dict[str, Any]:
    spots = [s.to_dict() for s in result.spots]
    source_sha = _sha256(result.source.path)
    systems = [{"label": t.label, "path": str(t.path), "sha256": _sha256(t.path)}
               for t in (result.first, result.second)]
    return {
        "command": "three-way compare",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "tool_version": _tool_version(),
        "name": result.source.name,
        "window": [result.source.start, result.source.end],
        "digest": _digest(spots, source_sha, [s["sha256"] for s in systems]),
        "source": {"path": str(result.source.path), "sha256": source_sha},
        "systems": systems,
        "audio": None if audio is None else {"path": str(audio), "src": audio_src(audio, out_dir)},
        "category_labels": CATEGORY_LABELS,
        "lines": [{"speaker": line.speaker, "text": line.text, "seconds": line.seconds}
                  for line in result.source.lines],
        "spots": spots,
        "counts": result.counts(),
        "unmatched_lines": result.unmatched_lines,
    }


def render_page(payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    template = PAGE_TEMPLATE.read_text(encoding="utf-8")
    title = (payload["name"].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return template.replace("__TITLE__", title).replace("__DATA__", data)


def format_counts(result: Comparison) -> str:
    c = result.counts()
    labels = [t.label for t in (result.first, result.second)]
    out = [
        f"三方對照：{result.source.name}（底稿 {c['lines']} 句、{c['tokens']} 個 token；"
        f"模型：{labels[0]}、{labels[1]}）",
        f"不一致 {c['spots']} 處：",
    ]
    out.extend(f"  {CATEGORY_LABELS[k]}：{c[k]}" for k in CATEGORIES)
    bad = {k: v for k, v in result.unmatched_lines.items() if v}
    if bad:
        names = {"source": "底稿", "first": labels[0], "second": labels[1]}
        out.append("⚠ 這些行逐字正規化的 token 和計分時不同（合成字之類），列出的位置可能偏一點："
                   + "、".join(f"{names[k]} {v} 行" for k, v in bad.items()))
    return "\n".join(out)


def cmd_compare(args) -> int:
    lab_references = default_lab_dir() / "data" / "eval"
    out_dir = Path(args.out)
    _refuse_writing_references(out_dir, [lab_references], option="--out")
    source = read_source(Path(args.source))
    first = read_transcript(Path(args.transcript), source.start, source.end)
    second = read_transcript(Path(args.second_hypothesis), source.start, source.end)
    audio = Path(args.audio) if args.audio else None
    if audio is not None and not audio.is_file():
        raise UsageError(f"找不到音檔：{audio}")

    json_path = out_dir / f"{source.name}.three-way.json"
    page_path = out_dir / f"{source.name}.three-way.html"
    existing = [p.name for p in (json_path, page_path) if p.exists()]
    if existing:
        raise UsageError(f"{out_dir} 已經有 {'、'.join(existing)}：不覆寫，換一個 --out 或先移走它們。")

    result = compare(source, first, second)
    payload = to_payload(result, audio, out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    page_path.write_text(render_page(payload), encoding="utf-8")
    print(format_counts(result))
    print(f"\n試聽頁：{page_path}\n清單：{json_path}")
    return 0


@dataclass
class Applied:
    text: str
    counts: dict[str, int]


def _decision_text(spot: dict[str, Any], decision: dict[str, Any] | None) -> str | None:
    if not decision:
        return None
    choice = decision.get("choice")
    if choice == "source":
        return spot["source"]["text"]
    if choice in ("first", "second"):
        return spot[choice]["text"]
    if choice == "unclear":
        return UNCLEAR
    if choice == "custom":
        text = decision.get("text")
        if not isinstance(text, str):
            raise UsageError(f"第 {spot['id']} 處選了自己輸入，卻沒有文字。")
        return " ".join(text.split())
    raise UsageError(f"第 {spot['id']} 處的決定看不懂：{choice!r}（可以是 {'、'.join(CHOICES)}）")


def apply_decisions(source: SourceText, payload: dict[str, Any], decisions: dict[str, Any],
                    confirmed_by: str | None = None, on: date | None = None) -> Applied:
    by_id: dict[str, Any] = decisions.get("decisions") or {}
    counts = {c: 0 for c in CHOICES}
    counts["undecided"] = 0
    edits: dict[int, list[tuple[int, int, str]]] = {}
    for spot in payload["spots"]:
        decision = by_id.get(str(spot["id"]))
        replacement = _decision_text(spot, decision)
        s0, s1 = spot["source"]["start"], spot["source"]["end"]
        if decision is None or replacement is None:
            counts["undecided"] += 1
            edits.setdefault(spot["line"], []).append((s1, s1, "(?)"))
        else:
            counts[decision["choice"]] += 1
            edits.setdefault(spot["line"], []).append((s0, s1, replacement))

    if confirmed_by and counts["undecided"]:
        raise UsageError(f"還有 {counts['undecided']} 處沒有決定，不能標成已確認。")

    raw = list(source.raw_lines)
    for k, line_edits in edits.items():
        line = source.lines[k]
        text = line.text
        for s0, s1, replacement in sorted(line_edits, key=lambda e: (e[0], e[1]), reverse=True):
            text = text[:s0] + replacement + text[s1:]
        raw[line.raw_index] = line.prefix + text

    systems = "、".join(f"{s['label']}（SHA-256 {s['sha256'][:12]}）" for s in payload["systems"])
    decided = len(payload["spots"]) - counts["undecided"]
    notes = [
        f"# 三方對照：底稿 {source.path.name}（SHA-256 {payload['source']['sha256'][:12]}）、{systems}；"
        f"不一致 {len(payload['spots'])} 處，已決定 {decided} 處（採用底稿 {counts['source']}、"
        f"採用模型 {counts['first'] + counts['second']}、自己輸入 {counts['custom']}、"
        f"聽不清 {counts['unclear']}）",
    ]
    if confirmed_by:
        notes.append(f"# 確認：{confirmed_by}，{(on or date.today()).isoformat()}")
    first_line = source.lines[0].raw_index
    insert_at = first_line
    while insert_at > 0 and not raw[insert_at - 1].strip():
        insert_at -= 1
    raw[insert_at:insert_at] = notes
    return Applied(text="\n".join(raw) + "\n", counts=counts)


def cmd_apply(args) -> int:
    lab_references = default_lab_dir() / "data" / "eval"
    out_dir = Path(args.out)
    _refuse_writing_references(out_dir, [lab_references], option="--out")
    spots_path, decisions_path = Path(args.spots), Path(args.decisions)
    for p in (spots_path, decisions_path):
        if not p.is_file():
            raise UsageError(f"找不到 {p}")
    payload = json.loads(spots_path.read_text(encoding="utf-8"))
    decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
    source_path = Path(payload["source"]["path"])
    if not source_path.is_file():
        raise UsageError(f"找不到底稿 {source_path}（清單記的路徑）。")
    if _sha256(source_path) != payload["source"]["sha256"]:
        raise UsageError(f"底稿 {source_path.name} 在 compare 之後改過了：清單上的位置對不上，"
                         f"重跑 compare。")
    if decisions.get("digest") != payload["digest"]:
        raise UsageError(f"{decisions_path.name} 不是對這份清單做的決定（digest 不同）：重跑過 compare 時，"
                         f"編號會對到別處。用這份清單的試聽頁重新決定，或改給當時的清單。")

    source = read_source(source_path)
    applied = apply_decisions(source, payload, decisions, confirmed_by=args.confirmed_by)
    target = out_dir / f"{source.name}.txt"
    if target.exists():
        raise UsageError(f"{target} 已經存在：不覆寫，換一個 --out 或先移走它。")
    out_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(applied.text, encoding="utf-8", newline="")

    c = applied.counts
    print(f"已決定 {len(payload['spots']) - c['undecided']}／{len(payload['spots'])} 處："
          f"採用底稿 {c['source']}、採用 {payload['systems'][0]['label']} {c['first']}、"
          f"採用 {payload['systems'][1]['label']} {c['second']}、自己輸入 {c['custom']}、"
          f"聽不清 {c['unclear']}；沒決定 {c['undecided']}（加了草稿標記）")
    print(f"標準答案：{target}")
    if c["undecided"] == 0 and args.confirmed_by:
        print("沒有草稿標記了；複製到研究區的 data/eval 之後，評測就會拿它判定。")
    return 0
