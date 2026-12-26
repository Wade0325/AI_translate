from __future__ import annotations

from pypinyin import Style, lazy_pinyin

MERGE_RULES = [
    ("zh", "z"), ("ch", "c"), ("sh", "s"),
    ("eng", "en"), ("ing", "in"),
    ("uen", "un"), ("iou", "iu"), ("uei", "ui"),
]



def norm_syllable(s: str) -> str:
    s = s.lower()
    for a, b in MERGE_RULES:
        s = s.replace(a, b)
    if s.startswith("n"):
        s = "l" + s[1:]
    return s


def norm_pinyin(text: str) -> tuple[str, ...]:
    return tuple(
        norm_syllable(p)
        for p in lazy_pinyin(text, style=Style.NORMAL, errors=lambda x: x.lower())
    )


def homophone(a: str, b: str) -> bool:
    return norm_pinyin(a) == norm_pinyin(b)
