from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath

RULE = "=" * 80
THIN_RULE = "-" * 80
LISTING_START = "元件清單（名稱、版本、來源、授權檔與全文的編號）"
TEXTS_START = "授權全文"

_LICENSE_NAME = re.compile(
    r"^(licen[cs]e|copying|copyright|notice|unlicense|patents)([-._ ].*)?$", re.IGNORECASE)
_NOT_TEXT = {
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".inc", ".rs", ".py", ".pyc", ".js", ".mjs",
    ".ts", ".go", ".java", ".kt", ".swift", ".m", ".mm", ".cs", ".sh", ".bat", ".ps1", ".pl", ".pm",
    ".rb", ".php", ".lua", ".m4", ".in", ".am", ".ac", ".cmake", ".mk", ".json", ".yml", ".yaml",
    ".toml", ".xml", ".html", ".htm", ".css", ".svg", ".png", ".jpg", ".gif", ".ico", ".pdf", ".gz",
    ".xz", ".zip", ".tar", ".bz2", ".o", ".a", ".so", ".dll", ".exe", ".tmpl", ".template", ".spdx",
}


SKIP_DIRS = {
    "test", "tests", "testing", "testdata", "test-data", "test_data", "unittest", "unittests",
    "fuzz", "fuzzing", "fuzzer", "example", "examples", "sample", "samples", "bench", "benches",
    "benchmark", "benchmarks", "perf", "googletest", "gtest", "gmock",
}


def is_license_file(path: str) -> bool:
    p = PurePosixPath(path)
    if p.suffix.lower() in _NOT_TEXT:
        return False
    if _LICENSE_NAME.match(p.name):
        return True
    # REUSE 的慣例：最上層的 LICENSES/<SPDX 識別碼>.txt
    return len(p.parts) == 2 and p.parts[0].lower() == "licenses"


def skipped(path: str, removed: Iterable[str] = ()) -> bool:
    parts = PurePosixPath(path).parts[:-1]
    return any(p.lower() in SKIP_DIRS for p in parts) or any(
        path == r or path.startswith(f"{r}/") for r in removed)


def decode(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip("\n")


@dataclass(frozen=True)
class LicenseFile:
    path: str
    text: str


@dataclass
class Component:
    name: str
    version: str
    files: list[LicenseFile]
    source: str = ""
    license: str = ""
    notes: list[str] = field(default_factory=list)


class TextPool:
    def __init__(self) -> None:
        self.numbers: dict[str, int] = {}
        self.first_seen: dict[int, str] = {}
        self.uses: dict[int, int] = {}

    def add(self, text: str, where: str) -> int:
        number = self.numbers.get(text)
        if number is None:
            number = self.numbers[text] = len(self.numbers) + 1
            self.first_seen[number] = where
            self.uses[number] = 0
        self.uses[number] += 1
        return number

    def texts(self) -> list[tuple[int, str]]:
        return sorted(((n, t) for t, n in self.numbers.items()))


def render(title: Sequence[str], components: Iterable[Component], unit: str = "個元件") -> str:
    pool = TextPool()
    listing: list[str] = []
    count = 0
    for c in components:
        count += 1
        head = f"{c.name} {c.version}" + (f" {c.license}" if c.license else "")
        refs = "、".join(f"{f.path} [{pool.add(f.text, f'{c.name} {c.version} 的 {f.path}')}]"
                        for f in c.files)
        listing += [head]
        if c.source:
            listing += [f"    來源：{c.source}"]
        listing += [f"    {note}" for note in c.notes]
        listing += [f"    授權檔：{refs}", ""]
    out = [*title, "", LISTING_START, "", *listing,
           f"共 {count} {unit}，{len(pool.numbers)} 份不同的授權全文。", "", TEXTS_START]
    for number, text in pool.texts():
        uses = pool.uses[number]
        also = f"（另有 {uses - 1} 處相同）" if uses > 1 else ""
        out += ["", RULE, f"[{number}] {pool.first_seen[number]}{also}", THIN_RULE, "", text]
    return "\n".join(out) + "\n"


def header_value(text: str, key: str) -> str | None:
    for line in text.split("\n"):
        if line == LISTING_START:
            break
        if line.startswith(f"{key}："):
            return line.split("：", 1)[1]
    return None
