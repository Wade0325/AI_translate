"""標準答案的格式（一個檔案是評測集裡的一段連續音訊）：

    # demo_A  01:00.00-02:30.50
    # A=主持人 B=來賓
    [01:02.10] A: 我們下週二去爬山。
    ~B: 嗯
    [01:15.40] B: 要帶 [聽不清] 嗎？

  * 第一個符合「# 名稱 起-訖」的註解行是表頭，計分只看這段時間內的轉錄結果
  * 行首的時間戳可有可無，計分不使用
  * ``~`` 開頭＝對方講話時插進來的附和，可單獨排除計分
  * ``[聽不清]`` 是聽不出來的地方，那個位置怎麼轉錄都不計分
  * ``A?:`` 與 ``(?)`` 是草稿標記，沒有允許草稿時拒絕讀取
  * ``# cpMER 不計：理由`` 的註解行：這一段只算錯字率，理由一定要寫
  * ``# 不公開`` 的註解行（後面可以接「：理由」）：這一段的名稱與數字不能出現在 GitHub 上
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import lrc

HEADER_RE = re.compile(
    r"^#\s*(?P<name>[\w.-]+)\s+(?P<start>\d+:\d+(?:\.\d+)?)\s*-\s*(?P<end>\d+:\d+(?:\.\d+)?)")
UTT_RE = re.compile(
    r"^(?:\[(?P<ts>[\d:.]+)\]\s*)?(?P<ov>~)?\s*(?P<spk>[A-Za-z][\w-]*)(?P<doubt>\?)?\s*[:：]\s*(?P<text>.*)$")

UNCLEAR = "[聽不清]"
CP_SKIP_RE = re.compile(r"^#\s*cpMER\s*不計\s*(?:[:：]\s*(?P<reason>.*))?$")
PRIVATE_RE = re.compile(r"^#\s*不公開\s*(?:[:：].*)?$")
DOUBT_RE = re.compile(r"\(\?[^)]*\)")

UNLABELED_SPEAKER = "S?"


class ReferenceSetError(ValueError):
    pass


@dataclass
class Utterance:
    speaker: str
    text: str
    overlap: bool = False


@dataclass
class Excerpt:
    name: str
    start: float
    end: float
    utterances: list[Utterance] = field(default_factory=list)
    draft_marks: int = 0
    cp_mer_skip: str | None = None
    private: bool = False


def _ts_to_sec(s: str) -> float:
    minutes, seconds = s.split(":")
    return int(minutes) * 60 + float(seconds)


def read_reference(path: str | Path, allow_draft: bool = False) -> Excerpt:
    p = Path(path)
    raw = p.read_text(encoding="utf-8").splitlines()

    name, start, end = p.stem, None, None
    for line in raw:
        m = HEADER_RE.match(line.strip())
        if m:
            name = m.group("name")
            start = _ts_to_sec(m.group("start"))
            end = _ts_to_sec(m.group("end"))
            break
    if start is None or end is None:
        raise ReferenceSetError(f"{p.name} 缺少表頭時間範圍（# 名稱 mm:ss.xx-mm:ss.xx）")

    utts: list[Utterance] = []
    marks = 0
    cp_skip: str | None = None
    private = False
    for line in raw:
        s = line.strip()
        if PRIVATE_RE.match(s):
            private = True
        if s.startswith("#") and (m := CP_SKIP_RE.match(s)):
            cp_skip = (m.group("reason") or "").strip()
            if not cp_skip:
                raise ReferenceSetError(
                    f"{p.name} 寫了「cpMER 不計」但沒有理由：寫成「# cpMER 不計：理由」，"
                    f"例如「四位說話者唸同一份台本、依序接成區塊，量不到說話者分離」。")
        if not s or s.startswith("#"):
            continue
        m = UTT_RE.match(s)
        if not m:
            raise ReferenceSetError(f"{p.name} 無法解析此行（缺少「代號:」？）：{s[:60]}")
        text = m.group("text").strip()
        if m.group("doubt"):
            marks += 1
        marks += len(DOUBT_RE.findall(text))
        if not text:
            continue
        utts.append(Utterance(speaker=m.group("spk"), text=text,
                              overlap=bool(m.group("ov"))))

    if marks and not allow_draft:
        raise ReferenceSetError(
            f"{p.name} 還有 {marks} 處草稿標記（(?) 或 代號?:）未確認。\n"
            f"確認完請刪掉標記；若只是想先試跑工具，加 --allow-draft。")

    return Excerpt(name=name, start=start, end=end, utterances=utts, draft_marks=marks,
                   cp_mer_skip=cp_skip, private=private)


def clip_transcript(lrc_path: str | Path, start: float, end: float) -> list[Utterance]:
    return [
        Utterance(speaker=line.speaker or UNLABELED_SPEAKER, text=line.text)
        for line in lrc.read(lrc_path).lines
        if start <= line.seconds < end
    ]


def transcript_warnings(lrc_path: str | Path) -> list[str]:
    text = lrc.read(lrc_path)
    out = []
    unlabeled = sum(1 for line in text.lines if line.speaker is None)
    if unlabeled:
        out.append(f"{unlabeled} 行沒有說話者標記，全部算同一位說話者（{UNLABELED_SPEAKER}）")
    if text.skipped:
        out.append(f"{len(text.skipped)} 行沒有時間戳，不計分（第一行：{text.skipped[0][:40]}）")
    return out
