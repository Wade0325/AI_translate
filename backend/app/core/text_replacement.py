"""一般文字比對，不支援正規表示式；從左到右找，找到的不重疊。
英文不分大小寫，全形的 Ａ–Ｚ 也是；全形與半形當成不同的字。

前端照同一套規則算（``frontend/src/utils/segmentSearch.js``），兩邊用同一份案例測試
（``tests/fixtures/replace_all/cases.json``）。
"""

from __future__ import annotations

from typing import List, Tuple

_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_UPPER_TO_LOWER = str.maketrans(
    _LETTERS + "".join(chr(ord(c) + 0xFEE0) for c in _LETTERS),
    _LETTERS.lower() + "".join(chr(ord(c) + 0xFEE0) for c in _LETTERS.lower()),
)


def _folded(text: str) -> str:
    """英文字母換成小寫（半形換成半形、全形換成全形），其他字不動（字數不變）。"""
    return text.translate(_UPPER_TO_LOWER)


def find_occurrences(text: str, query: str) -> List[Tuple[int, int]]:
    if not query:
        return []
    haystack, needle = _folded(text), _folded(query)
    found: List[Tuple[int, int]] = []
    at = haystack.find(needle)
    while at >= 0:
        found.append((at, at + len(needle)))
        at = haystack.find(needle, at + len(needle))
    return found


def replace_occurrences(text: str, query: str, replacement: str) -> Tuple[str, int]:
    found = find_occurrences(text, query)
    if not found:
        return text, 0
    pieces: List[str] = []
    pos = 0
    for start, end in found:
        pieces.append(text[pos:start])
        pieces.append(replacement)
        pos = end
    pieces.append(text[pos:])
    return "".join(pieces), len(found)
