from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

LINE_RE = re.compile(
    r"^\[(\d+):(\d+(?:\.\d+)?)\]\s*"
    r"(?:\[(?P<label>S\d+)\]|(?P<gemini>Speaker\s*(?:[0-9]+|[A-Z])\s*[:：]))?"
    r"\s*(?P<text>.*)$")
META_RE = re.compile(r"^\[[A-Za-z]+:.*\]$")


@dataclass
class Line:
    seconds: float
    speaker: str | None
    text: str


@dataclass
class LrcText:
    lines: list[Line] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def read(path: str | Path) -> LrcText:
    out = LrcText()
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or META_RE.match(s):
            continue
        m = LINE_RE.match(s)
        if not m:
            out.skipped.append(s)
            continue
        if m.group("label"):
            speaker = m.group("label")
        elif m.group("gemini"):
            speaker = re.sub(r"[\s:：]", "", m.group("gemini"))
        else:
            speaker = None
        out.lines.append(Line(seconds=int(m.group(1)) * 60 + float(m.group(2)),
                              speaker=speaker, text=m.group("text")))
    return out
