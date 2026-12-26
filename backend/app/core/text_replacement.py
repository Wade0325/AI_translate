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
