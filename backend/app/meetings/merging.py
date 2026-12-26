"""語言模型寫的換成會議紀錄的項目，由程式做（#421 決定 29、30、34）。

- 片段編號對回片段；不存在的拿掉，一個出處都不剩的項目不要（ADR 0014）。
- 參加的人一律存代號：語言模型寫了名字也換成代號。
- 前後兩塊重疊的地方會抽到同一件事兩次，合成一項。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from difflib import SequenceMatcher
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from app.meetings import prompts
from app.meetings.items import Assignee, AssigneeBasis, Citation, Item, Kind, Supports
from app.meetings.transcript import Segment, Transcript

_CODE = re.compile(r"\[(P\d+)\]")
"""項目的文字裡參加的人，例如 [P1]。"""

_LATIN = "A-Za-z0-9À-ɏ"
"""用空白分詞的文字：名字的前後接著它們時，是別的詞的一部分（Annual 不是 Ann）。"""

_UNKNOWN_PERSON = "？"
"""語言模型寫了不存在的代號：不知道是誰。"""


def with_names(text: str, names: Dict[str, str]) -> str:
    """文字裡的代號換成 ``names`` 裡的名字。"""
    return _CODE.sub(lambda found: names.get(found[1], _UNKNOWN_PERSON), text)


class Reader:
    """把語言模型對這份逐字稿的回覆讀成項目。"""

    def __init__(self, transcript: Transcript):
        self._codes = {person.code for person in transcript.participants}
        said = " ".join(segment.text for segment in transcript.segments).upper()
        self._people: Dict[str, str] = {}
        """名字是哪個代號；同名的兩位算在先開口的那一位。"""
        for person in transcript.participants:
            if person.name:
                self._people.setdefault(person.name, person.code)
        # 沒加方括號的代號也算數；會議裡真的有人說「P1」（例如優先順序）時就分不出來，照原樣留著
        self._written = {code: code for code in self._codes if code not in said}
        # 一個字的名字容易撞到別的詞，不換
        self._written.update((name, code) for name, code in self._people.items() if len(name) > 1)
        # 長的先找，「王小明」才不會先被「小明」換掉一半
        self._mentions = re.compile("|".join([_CODE.pattern, *(
            _mention(written) for written in sorted(self._written, key=len, reverse=True))]))

    def items(self, reply: prompts.Extraction, chunk: Sequence[Segment]) -> List[Item]:
        """一塊的項目；只能引用這一塊的片段，別塊的語言模型沒有看到（ADR 0014）。"""
        shown = {segment.number: segment for segment in chunk}
        kinds: Tuple[Tuple[Kind, Sequence[prompts.ExtractedItem]], ...] = (
            (Kind.DECISION, reply.decisions),
            (Kind.ACTION_ITEM, reply.action_items),
            (Kind.OPEN_ITEM, reply.open_items),
            (Kind.DISCUSSION_POINT, reply.discussion_points),
        )
        found = (self._item(kind, written, shown) for kind, several in kinds for written in several)
        return [item for item in found if item is not None]

    def summary(self, reply: prompts.Summary, items: Sequence[Item]) -> List[Item]:
        """摘要的每一句；出處就是它根據的那些項目的出處。"""
        sentences = []
        for written in reply.sentences:
            based_on = [items[number - 1] for number in written.items if 1 <= number <= len(items)]
            cited = {citation.segment.number: citation.segment for item in based_on for citation in item.citations}
            text = self._text(written.text)
            if cited and text:
                sentences.append(Item(Kind.SUMMARY, text, [
                    Citation(segment, Supports.MATTER) for _, segment in sorted(cited.items())]))
        return sentences[:prompts.SUMMARY_SENTENCES]

    def _item(self, kind: Kind, written: prompts.ExtractedItem, shown: Dict[int, Segment]) -> Optional[Item]:
        text = self._text(written.text)
        citations = _citations((shown.get(cited.segment), cited.supports) for cited in written.citations)
        if not citations or not text:
            return None
        item = Item(kind, text, citations, matter=self._optional(written.matter), aspect=written.aspect,
                    value_text=_filled(written.value_text), value_number=written.value_number,
                    value_unit=_filled(written.value_unit), settled=written.settled)
        if isinstance(written, prompts.ExtractedActionItem):
            item = replace(item, assignee=self._assignee(written.assignee, written.assignee_basis),
                           due_text=self._optional(written.due_text))
        return item

    def _text(self, written: str) -> str:
        """參加的人都換成代號。"""
        def code_of(found: re.Match[str]) -> str:
            if found[1]:
                return found[0] if found[1] in self._codes else _UNKNOWN_PERSON
            name = found[0]
            return f"[{self._written.get(name) or self._written[name[1:-1]]}]"

        return self._mentions.sub(code_of, written.strip())

    def _optional(self, written: Optional[str]) -> Optional[str]:
        return self._text(written or "") or None

    def _assignee(self, written: Optional[str], basis: Optional[AssigneeBasis]) -> Optional[Assignee]:
        """看不出是誰時是 None。"""
        text = (written or "").strip()
        if whole := re.fullmatch(r"\[([^\[\]]*)\]", text):
            text = whole[1].strip()
        if text in self._people:
            return Assignee(code=self._people[text], basis=basis)
        # 這一欄寫的是人，沒加方括號的 P1 一定是代號
        text = self._text(re.sub(rf"(?<![\[{_LATIN}])(P\d+)(?![\]{_LATIN}])", r"[\1]", text))
        codes = set(_CODE.findall(text))
        others = re.search(r"\w", _CODE.sub("", text))
        if len(codes) == 1 and not others:
            return Assignee(code=codes.pop(), basis=basis)
        # 都是不存在的代號：不知道是誰
        return Assignee(name=text, basis=basis) if codes or others else None


def _mention(written: str) -> str:
    """找這個名字或代號的規則；加了方括號的也算。"""
    before = f"(?<![{_LATIN}])" if re.match(f"[{_LATIN}]", written) else ""
    after = f"(?![{_LATIN}])" if re.search(f"[{_LATIN}]$", written) else ""
    return rf"\[{re.escape(written)}\]|{before}{re.escape(written)}{after}"


def _filled(text: Optional[str]) -> Optional[str]:
    return (text or "").strip() or None


def _citations(cited: Iterable[Tuple[Optional[Segment], Supports]]) -> List[Citation]:
    """真的有的片段，照會議裡說的先後；同一個片段撐同一點只留一個。"""
    known: Set[Tuple[int, Supports]] = set()
    citations = []
    for segment, supports in cited:
        if segment is not None and (segment.number, supports) not in known:
            known.add((segment.number, supports))
            citations.append(Citation(segment, supports))
    return sorted(citations, key=lambda citation: citation.segment.number)


# ── 合成一項 ──────────────────────────────────────────────────────────────

_ORDER = (Kind.DECISION, Kind.ACTION_ITEM, Kind.OPEN_ITEM, Kind.DISCUSSION_POINT)


def merged(chunks: Iterable[Sequence[Item]]) -> List[Item]:
    """每一塊的項目合起來：同一件事只留一項。照種類，再照會議裡說的先後。

    同一塊裡的項目，語言模型已經分成兩件，不合；所以一項最多和另一塊的一項合，先合最像的。
    """
    items: List[Item] = []
    for chunk in chunks:
        earlier = len(items)
        pairs = sorted(((_alike(items[i], new), i, j)
                        for i in range(earlier) for j, new in enumerate(chunk) if _same(items[i], new)),
                       key=lambda pair: -pair[0])
        taken: Dict[int, int] = {}
        for _, i, j in pairs:
            if j not in taken and i not in taken.values():
                taken[j] = i
        for j, new in enumerate(chunk):
            if j in taken:
                items[taken[j]] = _together(items[taken[j]], new)
            else:
                items.append(new)
    return sorted(items, key=lambda item: (_ORDER.index(item.kind), item.citations[0].segment.number))


_ALIKE = 0.5
"""兩項的文字至少要多像才算同一件事。還沒有用真的語言模型的回覆調過。"""


def _alike(a: Item, b: Item) -> float:
    """文字有多像，0 到 1；參加的人與標點不算。"""
    one, another = (re.sub(r"\W", "", _CODE.sub("", item.text)) for item in (a, b))
    return SequenceMatcher(None, one, another).ratio()


def _same(a: Item, b: Item) -> bool:
    """同一件事：種類相同、出處重疊，而且數字和否定的字都一樣；兩邊都寫了負責人時也要是同一位。

    文字要夠像：同一句話可以交代兩件事。寧可留兩項：把「預算通過」和「沒有預算」合成一項，比同一件事列兩次嚴重。
    """
    numbers = {citation.segment.number for citation in a.citations}
    assignees = {(item.assignee.code, item.assignee.name) for item in (a, b) if item.assignee}
    return (a.kind == b.kind and any(citation.segment.number in numbers for citation in b.citations)
            and len(assignees) < 2 and _alike(a, b) >= _ALIKE
            and _numbers(a.text) == _numbers(b.text) and _negations(a.text) == _negations(b.text))


def _together(a: Item, b: Item) -> Item:
    """出處合在一起。留聽到比較後面的那一項的寫法，改口才會以最後的說法為準；一樣後面時留先抽到的。
    負責人與期限，那一項沒有寫才用另一項的。"""
    kept, other = (b, a) if b.citations[-1].segment.number > a.citations[-1].segment.number else (a, b)
    return replace(
        kept, citations=_citations((citation.segment, citation.supports) for citation in [*a.citations, *b.citations]),
        assignee=kept.assignee or other.assignee, due_text=kept.due_text or other.due_text)


_NEGATIONS = re.compile(r"取り?消し?|取消|中止|ない|なし|ません|[不沒无無未]")


def _negations(text: str) -> FrozenSet[str]:
    return frozenset(_NEGATIONS.findall(text.replace("没", "沒").replace("无", "無")))


_DIGITS = {**{digit: value for value, digit in enumerate("零一二三四五六七八九")}, "〇": 0, "两": 2, "兩": 2}
_SMALL_UNITS = {"十": 10, "百": 100, "千": 1000}
_LARGE_UNITS = {"万": 10**4, "萬": 10**4, "亿": 10**8, "億": 10**8}
_NUMBER = re.compile(rf"(?:\d[\d,]*(?:\.\d+)?|[{''.join(_DIGITS)}十百千])"
                     rf"[\d,.{''.join(_DIGITS)}{''.join(_SMALL_UNITS)}{''.join(_LARGE_UNITS)}]*")


def _numbers(text: str) -> FrozenSet[float]:
    """文字裡的數字，「八十萬」和「80 萬」是同一個。單獨的「一」多半不是數字（一起、一下），不算。"""
    plain = re.sub(r"(?<=\d)\s+(?=[十百千万萬亿億])", "", _CODE.sub("", unicodedata.normalize("NFKC", text)))
    return frozenset(_value(found) for found in _NUMBER.findall(plain) if found != "一")


def _value(written: str) -> float:
    total = section = 0.0
    digits = ""
    for part in re.findall(r"\d[\d,]*(?:\.\d+)?|\D", written):
        if part[0].isdigit() and part[0].isascii():
            digits = part.replace(",", "")
        elif part in _DIGITS:
            digits += str(_DIGITS[part])
        elif part in _SMALL_UNITS:
            section += (float(digits) if digits else 1) * _SMALL_UNITS[part]
            digits = ""
        elif part in _LARGE_UNITS:
            total += (section + (float(digits) if digits else 0) or 1) * _LARGE_UNITS[part]
            section, digits = 0.0, ""
    return total + section + (float(digits) if digits else 0)
