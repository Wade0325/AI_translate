"""正規化兩邊同時做，照這個順序：
  NFKC（全形→半形）→ [聽不清] 轉 wildcard → 去草稿標記 → 刪括號標註的非語言聲 → 繁簡統一（t2s，再把「着」
  併成「著」）→ 小寫 → 只保留漢字、假名與英數 token → 去語助詞 → 逐字母縮寫合併（S Q L → sql）
  → 個位數字轉中文（9 ↔ 九）

非語言聲只看括號，不看裡面寫什麼，所以真的說出口、卻被寫在括號裡的話也會被刪。

繁簡統一用 ``t2s`` 而非 ``tw2sp``：前者只合併字形（檔/档、裡/里），後者會做詞彙替換（程式→程序），
那會把真正的辨識錯誤洗掉。

``t2s`` 之後要另外把「着」併成「著」（#243）：「著」在簡體裡也是合法的字（著作、显著），
``t2s`` 不會把繁體的「看著」換成「看着」。其他 ``t2s`` 換不回去的字（揹/背、簷/檐、暱/昵）沒有處理。

**[聽不清] 的處理有近似**：該位置的替換／刪除不計分，緊鄰的插入也不計分，
但若不清楚的區間對應到轉錄結果的多個 token，較遠的那幾個仍會被算成插入。
"""

from __future__ import annotations

import random
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

import opencc
from rapidfuzz.distance import Levenshtein

from . import phon
from .custom_vocabulary import CustomVocabulary
from .reference_set import DOUBT_RE, UNCLEAR, Excerpt, Utterance

_T2S = opencc.OpenCC("t2s")

UNK = ""
# 片假名區塊裡的中黑「・」（U+30FB）與單獨的濁點「゛゜」是標點，
# 不收
_HAN = "一-鿿々"
_HIRAGANA = "ぁ-ゖゝ-ゟ"
_KATAKANA = "ァ-ヺー-ヿㇰ-ㇿ"
TOKEN_RE = re.compile(rf"{UNK}|[{_HAN}{_HIRAGANA}{_KATAKANA}]|[A-Za-z0-9]+")
NON_SPEECH_RE = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|【[^【】]*】")
FILLERS = set("嗯呃啊喔哦欸誒唉呀哎唔")
DIGIT_ZH = {"0": "零", "1": "一", "2": "二", "3": "三", "4": "四",
            "5": "五", "6": "六", "7": "七", "8": "八", "9": "九"}

BUCKETS = ("跨語言術語", "術語拼寫", "中文術語", "口音同音", "漏字", "插入", "其他")

Span = tuple[int, int, int, int]


def tokenize(text: str, drop_fillers: bool = True) -> list[str]:
    s = unicodedata.normalize("NFKC", text)
    s = s.replace(UNCLEAR, UNK)
    s = DOUBT_RE.sub("", s).replace("(?)", "")
    s = NON_SPEECH_RE.sub("", s)
    s = _T2S.convert(s).replace("着", "著").lower()
    toks = TOKEN_RE.findall(s)
    if drop_fillers:
        toks = [t for t in toks if t not in FILLERS]
    toks = _collapse_spelled_letters(toks)
    return [DIGIT_ZH.get(t, t) for t in toks]


def _collapse_spelled_letters(tokens: Sequence[str]) -> list[str]:
    out: list[str] = []
    run: list[str] = []

    def flush():
        if len(run) >= 2:
            out.append("".join(run))
        elif run:
            out.append(run[0])
        run.clear()

    for t in tokens:
        if len(t) == 1 and t.isascii() and t.isalpha():
            run.append(t)
        else:
            flush()
            out.append(t)
    flush()
    return out


def _vocabulary_tokens(terms: Iterable[str]) -> set[str]:
    return {t for term in terms for t in tokenize(term, drop_fillers=False)
            if not t.isascii()}


@dataclass
class Block:
    ref: list[str]
    hyp: list[str]
    src_start: int
    n_errors: int
    bucket: str = "其他"

    def as_example(self) -> str:
        return f"{_join(self.ref)} → {_join(self.hyp)}"


def _join(tokens: Sequence[str]) -> str:
    if not tokens:
        return "∅"
    out = ""
    for t in tokens:
        if out and (t[0].isascii() or out[-1].isascii()):
            out += " "
        out += t
    return out


def _op_spans(ops) -> list[Span]:
    spans = []
    for op in ops:
        if op.tag == "replace":
            spans.append((op.src_pos, op.src_pos + 1, op.dest_pos, op.dest_pos + 1))
        elif op.tag == "delete":
            spans.append((op.src_pos, op.src_pos + 1, op.dest_pos, op.dest_pos))
        else:
            spans.append((op.src_pos, op.src_pos, op.dest_pos, op.dest_pos + 1))
    return spans


def _scored_spans(spans: Sequence[Span], ref: Sequence[str]) -> list[Span]:
    unk_pos = {i for i, t in enumerate(ref) if t == UNK}

    def ignored(s0: int, s1: int) -> bool:
        if s1 > s0:
            return any(p in unk_pos for p in range(s0, s1))
        return (s0 in unk_pos) or (s0 - 1 in unk_pos)

    return [sp for sp in spans if not ignored(sp[0], sp[1])]


def group_blocks(ref: Sequence[str], hyp: Sequence[str], spans) -> list[Block]:
    blocks = []
    cur = None
    for s0, s1, d0, d1 in spans:
        if cur and s0 <= cur[1] and d0 <= cur[3]:
            cur = (cur[0], max(cur[1], s1), cur[2], max(cur[3], d1), cur[4] + 1)
        else:
            if cur:
                blocks.append(cur)
            cur = (s0, s1, d0, d1, 1)
    if cur:
        blocks.append(cur)
    return [Block(ref=list(ref[a:b]), hyp=list(hyp[c:d]), src_start=a, n_errors=n)
            for a, b, c, d, n in blocks]


def _has_ascii(tokens: Sequence[str]) -> bool:
    return any(t.isascii() and t[0].isalpha() for t in tokens)


def classify(block: Block, zh_terms: set[str]) -> str:
    r, h = block.ref, block.hyp
    r_txt, h_txt = "".join(r), "".join(h)
    r_ascii, h_ascii = _has_ascii(r), _has_ascii(h)

    if r and h and (r_ascii != h_ascii):
        return "跨語言術語"
    if r_ascii and h_ascii:
        return "術語拼寫"
    if r and h and phon.homophone(r_txt, h_txt):
        return "口音同音"
    if any(t in zh_terms for t in r):
        return "中文術語"
    if not h:
        return "漏字"
    if not r:
        return "插入"
    return "其他"


@dataclass
class SentenceScore:
    errors: int
    buckets: list[str]


def score_text(reference: str, transcript: str, zh_terms: Iterable[str] = ()) -> SentenceScore:
    ref, hyp_tokens = tokenize(reference), tokenize(transcript)
    kept = _scored_spans(_op_spans(Levenshtein.editops(ref, hyp_tokens)), ref)
    blocks = group_blocks(ref, hyp_tokens, kept)
    terms = _vocabulary_tokens(zh_terms)
    for b in blocks:
        b.bucket = classify(b, terms)
    return SentenceScore(errors=sum(b.n_errors for b in blocks),
                         buckets=[b.bucket for b in blocks])


def _by_speaker(utts: Sequence[Utterance], keep_unclear: bool = False) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for u in utts:
        out.setdefault(u.speaker, []).extend(t for t in tokenize(u.text) if keep_unclear or t != UNK)
    return out


def _scored_len(tokens: Sequence[str]) -> int:
    return sum(1 for t in tokens if t != UNK)


def _scored_distance(ref: Sequence[str], hyp: Sequence[str]) -> int:
    if UNK not in ref:
        return Levenshtein.distance(ref, hyp)
    return len(_scored_spans(_op_spans(Levenshtein.editops(ref, hyp)), ref))


def speaker_distances(ref_spk: dict[str, list[str]],
                      hyp_spk: dict[str, list[str]]) -> dict[tuple[str, str], int]:
    d: dict[tuple[str, str], int] = {}
    for rk, rv in ref_spk.items():
        d[(rk, "")] = _scored_len(rv)
        for hk, hv in hyp_spk.items():
            d[(rk, hk)] = _scored_distance(rv, hv)
    for hk, hv in hyp_spk.items():
        d[("", hk)] = len(hv)
    return d


def _cheapest_assignment(cost: Sequence[Sequence[int]]) -> list[int]:
    n = len(cost)
    inf = float("inf")
    u = [0.0] * (n + 1)
    v = [0.0] * (n + 1)
    row_of = [0] * (n + 1)
    way = [0] * (n + 1)
    for i in range(1, n + 1):
        row_of[0] = i
        j0 = 0
        min_v = [inf] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = row_of[j0], inf, 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < min_v[j]:
                        min_v[j], way[j] = cur, j0
                    if min_v[j] < delta:
                        delta, j1 = min_v[j], j
            for j in range(n + 1):
                if used[j]:
                    u[row_of[j]] += delta
                    v[j] -= delta
                else:
                    min_v[j] -= delta
            j0 = j1
            if row_of[j0] == 0:
                break
        while j0:
            j1 = way[j0]
            row_of[j0] = row_of[j1]
            j0 = j1
    col_of = [0] * n
    for j in range(1, n + 1):
        col_of[row_of[j] - 1] = j - 1
    return col_of


def best_mapping(ref_spk, hyp_spk, dist=None) -> tuple[int, dict[str, str]]:
    dist = dist or speaker_distances(ref_spk, hyp_spk)
    rk = sorted(ref_spk)
    hk = sorted(hyp_spk)
    n = max(len(rk), len(hk))
    rk_p = rk + [""] * (n - len(rk))
    hk_p = hk + [""] * (n - len(hk))
    cost = [[dist.get((r, h), 0) if r or h else 0 for h in hk_p] for r in rk_p]
    cols = _cheapest_assignment(cost)
    total = sum(cost[i][j] for i, j in enumerate(cols))
    return total, {hk_p[j]: rk_p[i] for i, j in enumerate(cols) if hk_p[j]}


def mapping_cost(ref_spk, hyp_spk, mapping: dict[str, str], dist=None) -> int:
    dist = dist or speaker_distances(ref_spk, hyp_spk)
    total = 0
    used = set()
    for hk in hyp_spk:
        rk = mapping.get(hk, "")
        total += dist.get((rk, hk), len(hyp_spk[hk]))
        if rk:
            used.add(rk)
    for rk in ref_spk:
        if rk not in used:
            total += dist[(rk, "")]
    return total


@dataclass
class Result:
    name: str
    window: tuple[float, float]
    n_utts: int
    ref_len: int
    transcript_len: int
    subs: int = 0
    dels: int = 0
    ins: int = 0
    unk: int = 0
    mer: float = 0.0
    ci: tuple[float, float] = (0.0, 0.0)
    mer_no_overlap: float = 0.0
    cp_mer_local: float = 0.0
    mapping_local: dict[str, str] = field(default_factory=dict)
    cp_mer_global: float = 0.0
    cp_mer_skip: str | None = None
    private: bool = False
    budget: dict[str, int] = field(default_factory=dict)
    examples: dict[str, list[str]] = field(default_factory=dict)
    term_total: int = 0
    term_hit: int = 0
    term_false_ins: int = 0
    line_errors: list[int] = field(default_factory=list)
    line_ref_len: list[int] = field(default_factory=list)
    ref_spk: dict[str, list[str]] = field(default_factory=dict)
    transcript_spk: dict[str, list[str]] = field(default_factory=dict)

    @property
    def errors(self) -> int:
        return self.subs + self.dels + self.ins

    @property
    def term_recall(self) -> float:
        return self.term_hit / self.term_total if self.term_total else 0.0

    def to_dict(self) -> dict:
        return {
            "name": self.name, "window": self.window, "utts": self.n_utts,
            "ref_len": self.ref_len, "transcript_len": self.transcript_len, "unk": self.unk,
            "subs": self.subs, "dels": self.dels, "ins": self.ins,
            "mer": round(self.mer, 4), "ci": [round(c, 4) for c in self.ci],
            "mer_no_overlap": round(self.mer_no_overlap, 4),
            "cp_mer_local": round(self.cp_mer_local, 4),
            "cp_mer_global": round(self.cp_mer_global, 4),
            "cp_mer_scored": self.cp_mer_skip is None,
            "cp_mer_skip": self.cp_mer_skip,
            "private": self.private,
            "mapping_local": self.mapping_local,
            "term_recall": round(self.term_recall, 4),
            "term_hit": self.term_hit, "term_total": self.term_total,
            "term_false_ins": self.term_false_ins,
            "budget": self.budget, "examples": self.examples,
        }


def _term_token_lists(vocabulary: CustomVocabulary) -> list[list[str]]:
    out = []
    for term in vocabulary.all_terms:
        toks = tokenize(term, drop_fillers=False)
        if toks:
            out.append(toks)
    return out


def _find(seq: Sequence[str], pat: Sequence[str]) -> list[int]:
    n, m = len(seq), len(pat)
    return [i for i in range(n - m + 1) if list(seq[i:i + m]) == list(pat)]


def evaluate(excerpt: Excerpt, transcript: Sequence[Utterance], vocabulary: CustomVocabulary,
             bootstrap: int = 1000, seed: int = 20260920) -> Result:
    ref_lines = [tokenize(u.text) for u in excerpt.utterances]
    ref: list[str] = []
    line_of: list[int] = []
    for i, toks in enumerate(ref_lines):
        ref.extend(toks)
        line_of.extend([i] * len(toks))
    hyp_tokens: list[str] = []
    for u in transcript:
        hyp_tokens.extend(tokenize(u.text))

    unk = sum(1 for t in ref if t == UNK)
    spans = _op_spans(Levenshtein.editops(ref, hyp_tokens))
    kept = _scored_spans(spans, ref)

    res = Result(name=excerpt.name, window=(excerpt.start, excerpt.end),
                 n_utts=len(excerpt.utterances), ref_len=len(ref) - unk,
                 transcript_len=len(hyp_tokens), unk=unk, cp_mer_skip=excerpt.cp_mer_skip,
                 private=excerpt.private)

    n_lines = len(ref_lines)
    res.line_errors = [0] * n_lines
    res.line_ref_len = [sum(1 for t in toks if t != UNK) for toks in ref_lines]

    for s0, s1, d0, d1 in kept:
        if s1 > s0 and d1 > d0:
            res.subs += 1
        elif s1 > s0:
            res.dels += 1
        else:
            res.ins += 1
        idx = line_of[min(s0, len(line_of) - 1)] if line_of else 0
        res.line_errors[idx] += 1

    res.mer = res.errors / res.ref_len if res.ref_len else (1.0 if hyp_tokens else 0.0)

    ov = {i for i, u in enumerate(excerpt.utterances) if u.overlap}
    if ov:
        e = res.errors - sum(res.line_errors[i] for i in ov)
        n = res.ref_len - sum(res.line_ref_len[i] for i in ov)
        res.mer_no_overlap = e / n if n else 0.0
    else:
        res.mer_no_overlap = res.mer

    zh_terms = _vocabulary_tokens(vocabulary.all_terms)
    blocks = group_blocks(ref, hyp_tokens, kept)
    res.budget = {b: 0 for b in BUCKETS}
    res.examples = {b: [] for b in BUCKETS}
    for b in blocks:
        b.bucket = classify(b, zh_terms)
        res.budget[b.bucket] += b.n_errors
        if len(res.examples[b.bucket]) < 4:
            res.examples[b.bucket].append(b.as_example())

    matched_ref = set(range(len(ref)))
    matched_hyp = set(range(len(hyp_tokens)))
    for s0, s1, d0, d1 in spans:
        matched_ref -= set(range(s0, s1))
        matched_hyp -= set(range(d0, d1))
    for pat in _term_token_lists(vocabulary):
        for i in _find(ref, pat):
            res.term_total += 1
            if all(p in matched_ref for p in range(i, i + len(pat))):
                res.term_hit += 1
        for j in _find(hyp_tokens, pat):
            if not any(p in matched_hyp for p in range(j, j + len(pat))):
                res.term_false_ins += 1

    res.ref_spk = _by_speaker(excerpt.utterances, keep_unclear=True)
    res.transcript_spk = _by_speaker(transcript)
    cost, mapping = best_mapping(res.ref_spk, res.transcript_spk)
    denom = sum(_scored_len(v) for v in res.ref_spk.values()) or 1
    res.cp_mer_local = cost / denom
    res.mapping_local = mapping

    res.ci = bootstrap_ci(res.line_errors, res.line_ref_len, bootstrap, seed)
    return res


def bootstrap_ci(errors: Sequence[int], lens: Sequence[int],
                 n: int = 1000, seed: int = 20260920) -> tuple[float, float]:
    if not errors or n <= 0:
        return (0.0, 0.0)
    rng = random.Random(seed)
    k = len(errors)
    vals = []
    for _ in range(n):
        idx = [rng.randrange(k) for _ in range(k)]
        e = sum(errors[i] for i in idx)
        total = sum(lens[i] for i in idx)
        vals.append(e / total if total else 0.0)
    vals.sort()
    return (vals[int(0.025 * n)], vals[min(n - 1, int(0.975 * n))])


def paired_delta_ci(a: Sequence[int], b: Sequence[int], lens: Sequence[int],
                    n: int = 1000, seed: int = 20260920) -> tuple[float, float, float]:
    rng = random.Random(seed)
    k = len(lens)
    vals = []
    for _ in range(n):
        idx = [rng.randrange(k) for _ in range(k)]
        total = sum(lens[i] for i in idx) or 1
        vals.append((sum(b[i] for i in idx) - sum(a[i] for i in idx)) / total)
    vals.sort()
    mean = sum(vals) / len(vals)
    return (mean, vals[int(0.025 * n)], vals[min(n - 1, int(0.975 * n))])


def global_mapping(results: Sequence[Result]) -> tuple[dict[str, str], float | None]:
    """只能給同一份轉錄結果的結果（#298）：不同音檔裡同名的標記（S0、S1）不是同一個人，一起配對會把 cpMER 灌高。"""
    for r in results:
        if r.cp_mer_skip is not None:
            r.cp_mer_global = r.cp_mer_local
    results = [r for r in results if r.cp_mer_skip is None]
    if not results:
        return {}, None
    labels_hyp = sorted({k for r in results for k in r.transcript_spk})
    labels_ref = sorted({k for r in results for k in r.ref_spk})
    n = max(len(labels_hyp), len(labels_ref))
    hyp_p = labels_hyp + [""] * (n - len(labels_hyp))
    ref_p = labels_ref + [""] * (n - len(labels_ref))
    dists = [speaker_distances(r.ref_spk, r.transcript_spk) for r in results]
    denom = sum(sum(_scored_len(v) for v in r.ref_spk.values()) for r in results) or 1

    def pair_cost(rk: str, hk: str) -> int:
        total = 0
        for r, d in zip(results, dists, strict=True):
            in_ref, in_hyp = rk in r.ref_spk, hk in r.transcript_spk
            if in_ref and in_hyp:
                total += d[(rk, hk)]
            elif in_hyp:
                total += len(r.transcript_spk[hk])
            elif in_ref:
                total += _scored_len(r.ref_spk[rk])
        return total

    cost = [[pair_cost(r, h) for h in hyp_p] for r in ref_p]
    mapping = {hyp_p[j]: r for r, j in zip(ref_p, _cheapest_assignment(cost), strict=True) if hyp_p[j]}
    best = (sum(mapping_cost(r.ref_spk, r.transcript_spk, mapping, d)
                for r, d in zip(results, dists, strict=True)), mapping)
    for r, d in zip(results, dists, strict=True):
        r.cp_mer_global = mapping_cost(r.ref_spk, r.transcript_spk, best[1], d) / (
            sum(_scored_len(v) for v in r.ref_spk.values()) or 1)
    return best[1], best[0] / denom


def format_report(results: Sequence[Result], transcript_label: str,
                  global_map: dict[str, str], cp_global: float | None) -> str:
    out: list[str] = [f"轉錄結果：{transcript_label}", ""]
    tot_err = sum(r.errors for r in results)
    tot_ref = sum(r.ref_len for r in results)
    for r in results:
        out += [
            f"── {r.name}  {_window(r.window)}  標準答案 {r.n_utts} 句 / {r.ref_len} token"
            + (f"（unk {r.unk}）" if r.unk else ""),
            f"   MER            {r.mer*100:6.2f}%   "
            f"(替換 {r.subs} / 漏 {r.dels} / 插 {r.ins})"
            f"   95% CI [{r.ci[0]*100:.2f}, {r.ci[1]*100:.2f}]",
            f"   排除附和後      {r.mer_no_overlap*100:6.2f}%",
            f"   cpMER 局部對應  {r.cp_mer_local*100:6.2f}%   "
            f"對應 {_mapping_text(r.mapping_local)}",
            f"   cpMER 全域對應  {r.cp_mer_global*100:6.2f}%" if r.cp_mer_skip is None else
            f"   cpMER          不計（{r.cp_mer_skip}）：上面的局部對應只列出，不進判定",
            f"   術語召回        {r.term_recall*100:6.1f}%   "
            f"({r.term_hit}/{r.term_total})   誤插入 {r.term_false_ins}",
            "   錯誤預算：" + "  ".join(
                f"{k} {v}（{v/max(1,r.errors)*100:.0f}%）"
                for k, v in sorted(r.budget.items(), key=lambda kv: -kv[1]) if v),
        ]
        for b in BUCKETS:
            if r.examples.get(b):
                out.append(f"     {b}: " + " ｜ ".join(r.examples[b]))
        out.append("")
    out.append(f"總計  MER {tot_err/max(1,tot_ref)*100:.2f}%  "
               f"({tot_err} 錯 / {tot_ref} token)")
    scored = [r for r in results if r.cp_mer_skip is None]
    if cp_global is None or not scored:
        out.append("      cpMER 不計：每一段的標準答案都註明「cpMER 不計」")
        return "\n".join(out)
    out.append(f"      cpMER 全域對應 {cp_global*100:.2f}%   對應 {_mapping_text(global_map)}"
               + (f"（不含註明不計的 {len(results) - len(scored)} 段）" if len(scored) < len(results) else ""))
    local = sum(r.cp_mer_local * max(1, sum(_scored_len(v) for v in r.ref_spk.values()))
                for r in scored) / max(1, sum(
                    sum(_scored_len(v) for v in r.ref_spk.values()) for r in scored))
    gap = cp_global - local
    if len(scored) > 1:
        out.append(f"      cpMER 局部對應 {local*100:.2f}%"
                   f"   差距 {gap*100:+.2f} pp"
                   + ("   ← 說話者標記在這幾段之間不一致" if gap > 0.01 else ""))
    return "\n".join(out)


def _window(win: tuple[float, float]) -> str:
    return f"{int(win[0]//60):02d}:{win[0]%60:05.2f}-{int(win[1]//60):02d}:{win[1]%60:05.2f}"


def _mapping_text(m: dict[str, str]) -> str:
    return ", ".join(f"{h}→{r}" for h, r in sorted(m.items())) or "（無）"
