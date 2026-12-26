from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import environment, lrc
from .cli import UsageError

PASS = "通過"
REGRESSION = "回歸"
UNDECIDED = "無法判定"

LANGUAGE_NAMES = {"zh": "中文", "ja": "日文"}

_ROUNDING = 0.00005


@dataclass
class _System:
    transcript: Path
    score: dict[str, Any]
    manifest: dict[str, Any] | None
    last_line: float | None


@dataclass
class _Eval:
    result: dict[str, Any]
    systems: list[_System]

    @property
    def manifests(self) -> list[dict[str, Any]]:
        return [s.manifest for s in self.systems if s.manifest]

    @property
    def title(self) -> str:
        manifests = self.manifests
        audio = manifests[0].get("audio", {}) if manifests else {}
        return audio.get("file") or self.systems[0].transcript.name

    @property
    def references(self) -> list[str]:
        return [Path(p).name.removesuffix(".txt") for p in self.result.get("reference", [])]

    @property
    def audio_hashes(self) -> set[Any]:
        return {_get(m, "audio", "sha256") for m in self.manifests}

    @property
    def private(self) -> bool:
        return any(_private(e) for s in self.systems for e in s.score.get("per_excerpt") or [])

    @property
    def excerpts(self) -> int:
        return len(self.references)

    @property
    def languages(self) -> set[str]:
        codes = (_get(m, "request", "language") for m in self.manifests)
        return {str(code).split("-")[0].lower() for code in codes if code}


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    minutes, rest = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{rest:02d}" if hours else f"{minutes}:{rest:02d}"


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.2f}%"


def _cp_scored(excerpt: dict[str, Any]) -> bool:
    return excerpt.get("cp_mer_scored", True) is not False


def _private(excerpt: dict[str, Any]) -> bool:
    return excerpt.get("private") is True


def _cp_cell(system: _System) -> str:
    excerpts = system.score.get("per_excerpt") or []
    if excerpts and not any(_cp_scored(e) for e in excerpts):
        return "不計"
    return _percent(system.score.get("cp_mer_global"))


def _load(path: Path, what: str) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise UsageError(f"找不到 {what}：{path}") from None
    except json.JSONDecodeError as e:
        raise UsageError(f"{what} 不是 JSON：{path}（{e}）") from None


def _system(score: dict[str, Any], eval_dir: Path) -> _System:
    transcript = Path(score["transcript"])
    if not transcript.is_file() and not transcript.is_absolute():
        transcript = eval_dir / transcript
    manifest_path = transcript.with_name(f"{transcript.stem}.manifest.json")
    manifest = _load(manifest_path, "manifest") if manifest_path.is_file() else None
    last_line = None
    if transcript.is_file():
        lines = lrc.read(transcript).lines
        last_line = max((line.seconds for line in lines), default=None)
    return _System(transcript, score, manifest, last_line)


def _read(path: Path) -> _Eval:
    result = _load(path, "eval 的 JSON")
    if result.get("command") != "eval" or not result.get("systems"):
        raise UsageError(f"{path} 不是 eval --json 寫的檔案")
    return _Eval(result, [_system(score, path.parent) for score in result["systems"]])


def _get(manifest: dict[str, Any] | None, *keys: str) -> Any:
    value: Any = manifest
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _commit(system: _System) -> str:
    commit = _get(system.manifest, "code", "commit")
    if not commit:
        return "—"
    dirty = "（有沒 commit 的改動）" if _get(system.manifest, "code", "dirty") else ""
    return f"`{commit[:12]}`{dirty}"


def _request(system: _System) -> str:
    request = _get(system.manifest, "request") or {}
    parts = [request.get(k) for k in ("provider", "model", "language")]
    speakers = _speakers(request)
    if speakers:
        parts.append(f"說話者 {speakers} 人")
    return "／".join(p for p in parts if p) or "—"


def _speakers(request: dict[str, Any]) -> int | None:
    count = request.get("speaker_count")
    return count if isinstance(count, int) else None


def _rtf(system: _System) -> str:
    rtf = _get(system.manifest, "run", "rtf")
    return "—" if rtf is None else f"{rtf:.3f}"


def _vram(system: _System) -> str:
    if system.manifest is None:
        return "—"
    vram = _get(system.manifest, "run", "peak_vram_gb")
    return "沒有用到顯卡" if vram is None else f"{vram} GB"


def _tail(system: _System) -> str:
    duration = _get(system.manifest, "audio", "duration_seconds")
    if system.last_line is None:
        return "—"
    if duration is None:
        return f"最後一行 {_clock(system.last_line)}"
    gap = duration - system.last_line
    return f"最後一行 {_clock(system.last_line)}，音檔 {_clock(duration)}，之後 {gap:.0f} 秒沒有字"


def _transcribe_command(manifest: dict[str, Any]) -> str:
    request = manifest.get("request") or {}
    audio = _get(manifest, "audio", "file") or "<音檔>"
    speakers = _speakers(request)
    device = request.get("device")
    return (f"python -m tools.eval transcribe --audio {audio} --provider {request.get('provider')} "
            f"--model {request.get('model')} --language {request.get('language')}"
            + (f" --speakers {speakers}" if speakers else "") + (f" --device {device}" if device else ""))


def render(run: _Eval) -> str:
    result, systems, manifests = run.result, run.systems, run.manifests
    labels = ["轉錄結果"] if len(systems) == 1 else ["基準（--transcript）", "這個 PR（--vs）"]
    audio = manifests[0].get("audio", {}) if manifests else {}

    rows = [
        ("commit", _commit),
        ("模型與語言", _request),
        ("錯字率（MER）", lambda s: _percent(s.score.get("total_mer"))),
        ("cpMER（全域對應）", _cp_cell),
        ("RTF", _rtf),
        ("峰值顯存", _vram),
        ("結尾核對", _tail),
    ]
    out = [f"### 評測摘要：{run.title}", "",
           "| | " + " | ".join(labels) + " |",
           "|---|" + "---|" * len(labels)]
    out += [f"| {name} | " + " | ".join(cell(s) for s in systems) + " |" for name, cell in rows]
    out.append("")

    paired = result.get("paired")
    if paired:
        low, high = paired["ci"]
        sig = "顯著" if paired["significant"] else "不顯著（區間跨 0）"
        out.append(f"- ΔMER（這個 PR − 基準）：{paired['delta_mer'] * 100:+.2f} pp，"
                   f"95% CI [{low * 100:+.2f}, {high * 100:+.2f}]，{sig}")
    if audio:
        out.append(f"- 音檔：`{audio.get('file')}`（SHA-256 `{str(audio.get('sha256'))[:16]}…`，"
                   f"長度 {_clock(audio.get('duration_seconds'))}）")
    if len(run.audio_hashes) > 1:
        out.append("- ⚠ 兩邊轉錄的音檔不同（SHA-256 不一樣），比較不成立")
    references = run.references
    drafts = result.get("reference_draft_marks") or 0
    draft_note = f"，草稿標記 {drafts} 處：數字只能當工具驗證，不能當結論" if drafts else ""
    out.append(f"- 標準答案：{'、'.join(references) or '—'}{draft_note}")
    skipped = _cp_skipped(run)
    if skipped:
        out.append(f"- cpMER 不計（只算錯字率，ADR 0009）：{'；'.join(skipped)}")
    commands = sorted({_transcribe_command(m) for m in manifests})
    vs = " --vs <這個 PR 的 LRC>" if len(systems) == 2 else ""
    commands.append(f"python -m tools.eval eval --reference {' '.join(references)} "
                    f"--transcript <基準的 LRC>{vs} --bootstrap {result.get('bootstrap')}")
    out.append("- 指令：" + "；".join(f"`{c}`" for c in commands))
    if result.get("tool_version"):
        out.append(f"- 計分工具：tools/eval @ `{result['tool_version'][:12]}`"
                   + ("（有沒 commit 的改動）" if result["tool_version"].endswith("+dirty") else ""))
    missing = [s.transcript.name for s in systems if s.manifest is None]
    if missing:
        out.append(f"- 找不到 manifest（轉錄結果旁邊的 <音檔名稱>.manifest.json）：{'、'.join(missing)}")
    return "\n".join(out) + "\n"


@dataclass
class _Errors:
    mer: int = 0
    cp_low: int = 0
    cp_high: int = 0

    def add(self, excerpt: dict[str, Any], *, cp: bool = True) -> None:
        self.mer += excerpt["subs"] + excerpt["dels"] + excerpt["ins"]
        if not cp:
            return
        tokens = max(excerpt["ref_len"], 1)
        cp = excerpt["cp_mer_global"]
        self.cp_low += max(0, math.ceil((cp - _ROUNDING) * tokens - 1e-9))
        self.cp_high += math.floor((cp + _ROUNDING) * tokens + 1e-9)


def _rate(low: int, high: int, tokens: int) -> str:
    count = f"{low}" if low == high else f"{low}～{high}"
    return f"{_percent((low + high) / 2 / max(tokens, 1))}（{count} 個錯）"


@dataclass
class _Language:
    code: str
    references: list[str] = field(default_factory=list)
    tokens: int = 0
    cp_tokens: int = 0
    base: _Errors = field(default_factory=_Errors)
    head: _Errors = field(default_factory=_Errors)

    @property
    def name(self) -> str:
        return LANGUAGE_NAMES.get(self.code, self.code)

    @property
    def verdict(self) -> str:
        if self.head.mer > self.base.mer or self.head.cp_low > self.base.cp_high:
            return REGRESSION
        if self.head.cp_high <= self.base.cp_low:
            return PASS
        return UNDECIDED

    def add(self, run: _Eval) -> None:
        self.references += run.references
        base, head = (s.score["per_excerpt"] for s in run.systems)
        for b, h in zip(base, head, strict=True):
            cp = _cp_scored(b) and _cp_scored(h)
            self.tokens += b["ref_len"]
            self.cp_tokens += b["ref_len"] if cp else 0
            self.base.add(b, cp=cp)
            self.head.add(h, cp=cp)

    def row(self, *, judged: bool = True, verdict: str | None = None, hidden: int = 0) -> str:
        base, head, tokens, cp_tokens = self.base, self.head, self.tokens, self.cp_tokens
        names = self.references + ([f"不公開 {hidden} 段"] if hidden else [])
        if tokens:
            mer = f"{_rate(base.mer, base.mer, tokens)} → {_rate(head.mer, head.mer, tokens)}"
            cp = (f"{_rate(base.cp_low, base.cp_high, cp_tokens)} → {_rate(head.cp_low, head.cp_high, cp_tokens)}"
                  if cp_tokens else "不計")
        else:
            mer = cp = "—"
        shown = (verdict or self.verdict) if judged else "不判定"
        return f"| {self.name} | {'、'.join(names)} | {tokens or '—'} | {mer} | {cp} | {shown} |"


def _cp_skipped(run: _Eval) -> list[str]:
    skipped: dict[str, str] = {}
    for system in run.systems:
        for excerpt in system.score.get("per_excerpt") or []:
            if not _cp_scored(excerpt):
                skipped.setdefault(excerpt.get("name", "?"), excerpt.get("cp_mer_skip") or "")
    return [f"{name}（{reason}）" if reason else name for name, reason in skipped.items()]


def _excluded(run: _Eval) -> str | None:
    if len(run.systems) != 2:
        return "只有一份轉錄結果，沒有基準可比"
    drafts = run.result.get("reference_draft_marks") or 0
    if drafts:
        return f"標準答案還有 {drafts} 處草稿標記"
    if len(run.audio_hashes) > 1:
        return "兩邊轉錄的音檔不同"
    if not run.languages:
        return "找不到 manifest，不知道是哪種語言"
    if any(s.manifest is None for s in run.systems):
        return "找不到其中一邊的 manifest，比不了環境"
    if len(run.languages) > 1:
        return "兩邊的語言不同"
    return None


def _overall(languages: list[_Language], comparison: environment.Comparison | None) -> str:
    if comparison is not None and not comparison.ok:
        names = "、".join(item.name for item in comparison.problems)
        return (f"{UNDECIDED}：基準與這個 PR 不能直接比（{names}），這次不下判定。先照「環境比對」的說明"
                f"重建基準或重跑，再評測一次；代理不合併")
    if not languages:
        return f"{UNDECIDED}：沒有已確認的標準答案可以和基準比（有草稿標記的不算）"
    by_verdict: dict[str, list[str]] = {}
    for language in languages:
        by_verdict.setdefault(language.verdict, []).append(language.name)
    if REGRESSION in by_verdict:
        return (f"{REGRESSION}（{'、'.join(by_verdict[REGRESSION])}）：代理不合併，"
                f"等使用者明確接受並在 PR 上記下理由")
    if UNDECIDED in by_verdict:
        return (f"{UNDECIDED}（{'、'.join(by_verdict[UNDECIDED])}）：JSON 裡的 cpMER 只到小數第四位，"
                f"分不出有沒有比基準高；代理不合併，交給使用者")
    return f"{PASS}（{'、'.join(by_verdict[PASS])}）"


def compare_environments(runs: list[_Eval]) -> environment.Comparison | None:
    pairs = [run.systems for run in runs
             if len(run.systems) == 2 and all(s.manifest for s in run.systems)]
    if not pairs:
        return None
    return environment.compare([base.manifest for base, _ in pairs if base.manifest],
                               [head.manifest for _, head in pairs if head.manifest])


def render_verdict(runs: list[_Eval], comparison: environment.Comparison | None,
                   *, show_private: bool = False) -> str:
    totals: dict[str, _Language] = {}
    shown: dict[str, _Language] = {}
    hidden: dict[str, int] = {}
    excluded: list[str] = []
    hidden_excluded = 0
    for run in runs:
        hide = run.private and not show_private
        reason = _excluded(run)
        if reason:
            if hide:
                hidden_excluded += run.excerpts
            else:
                excluded.append(f"{run.title}（{reason}）")
            continue
        (code,) = run.languages
        totals.setdefault(code, _Language(code)).add(run)
        language = shown.setdefault(code, _Language(code))
        if hide:
            hidden[code] = hidden.get(code, 0) + run.excerpts
        else:
            language.add(run)
    if hidden_excluded:
        excluded.append(f"不公開的片段 {hidden_excluded} 段（原因用 --show-private 看）")

    out = ["### 回歸判定", "",
           "只算沒有草稿標記的標準答案。同一種語言的片段合起來，錯字率或 cpMER 比基準高就是回歸"
           "（docs/adr/0009）；註明「cpMER 不計」的片段只算錯字率；95% CI 只列出，不參與判定。", ""]
    if totals:
        out += ["| 語言 | 標準答案 | token | 錯字率：基準 → 這個 PR | cpMER：基準 → 這個 PR | 判定 |",
                "|---|---|---|---|---|---|"]
        judged = comparison is None or comparison.ok
        out += [shown[code].row(judged=judged, verdict=total.verdict, hidden=hidden.get(code, 0))
                for code, total in totals.items()]
        out.append("")
    if hidden:
        out.append(f"- 不公開的片段 {sum(hidden.values())} 段（標準答案註明「不公開」）：名稱、數字與所在音檔的"
                   "摘要只留在本機，要看加 --show-private。判定欄照 docs/adr/0009 把它們和同一種語言的片段合起來算，"
                   "表裡的標準答案、token、錯字率與 cpMER 只算公開的片段")
    if excluded:
        out.append(f"- 沒算進判定：{'；'.join(excluded)}")
    out.append(f"- 判定：{_overall(list(totals.values()), comparison)}")
    return "\n".join(out) + "\n"


def cmd_summary(args) -> int:
    runs = [_read(Path(p)) for p in args.eval_json]
    show_private = getattr(args, "show_private", False)
    comparison = compare_environments(runs)
    sections = [render(run) for run in runs if show_private or not run.private]
    if comparison is not None:
        sections.append(environment.render(comparison))
    sections.append(render_verdict(runs, comparison, show_private=show_private))
    print("\n".join(sections), end="")
    return 0
