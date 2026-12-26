from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Dict, List, Mapping, Optional, Sequence

_BREAK_MARK_RE = re.compile(r"([。．！？!?…、，,])")


def aligner_words(text: str) -> List[str]:
    """照抄 transformers 5.13 ``Qwen3ASRProcessor.split_words_for_alignment`` 的預設規則"""
    words: List[str] = []
    buffer: List[str] = []

    def flush() -> None:
        if buffer:
            words.append("".join(buffer))
            buffer.clear()

    for char in _BREAK_MARK_RE.sub(r"\1 ", text).strip():
        if _is_cjk_ideograph(char):
            flush()
            words.append(char)
        elif char.isspace():
            flush()
        elif char == "'" or unicodedata.category(char)[0] in "LN":
            buffer.append(char)
    flush()
    return words


def _is_cjk_ideograph(char: str) -> bool:
    code = ord(char)
    return (0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF
            or 0x20000 <= code <= 0x2A6DF or 0x2A700 <= code <= 0x2B73F
            or 0x2B740 <= code <= 0x2B81F or 0x2B820 <= code <= 0x2CEAF
            or 0xF900 <= code <= 0xFAFF or 0x2F800 <= code <= 0x2FA1F)


def words_match(text: str, words: Sequence[Mapping[str, Any]]) -> bool:
    return ([w.get("text") for w in words] == aligner_words(text)
            and all(w.get("start") is not None and w.get("end") is not None for w in words))


def for_corrected_text(
    original_text: str,
    words: Optional[Sequence[Mapping[str, Any]]],
    corrected_text: str,
    *,
    start: float,
    end: Optional[float],
) -> Optional[List[Dict[str, Any]]]:
    if not words or not words_match(original_text, words):
        return None
    new_texts = aligner_words(corrected_text)
    if not new_texts:
        return None
    old_texts = [str(word["text"]) for word in words]
    # autojunk 會把常出現的詞（例如「的」）當成不能對上
    kept = {block.b + offset: block.a + offset
            for block in SequenceMatcher(None, old_texts, new_texts, autojunk=False).get_matching_blocks()
            for offset in range(block.size)}
    segment_end = end if end is not None else words[-1]["end"]

    retimed: List[Dict[str, Any]] = []
    changed: List[str] = []
    for index, text in enumerate(new_texts):
        if index not in kept:
            changed.append(text)
            continue
        if changed:
            next_start = words[kept[index]]["start"]
            retimed += _spread(changed, min(_gap_start(retimed, start), next_start), next_start)
            changed = []
        retimed.append(dict(words[kept[index]]))
    if changed:
        retimed += _spread(changed, _gap_start(retimed, start), segment_end)
    return retimed


def _gap_start(retimed: Sequence[Mapping[str, Any]], segment_start: float) -> float:
    return retimed[-1]["end"] if retimed else segment_start


def _spread(texts: Sequence[str], start: float, end: float) -> List[Dict[str, Any]]:
    end = max(end, start)
    step = (end - start) / sum(len(text) for text in texts)
    spread: List[Dict[str, Any]] = []
    chars = 0
    for position, text in enumerate(texts):
        word_start = start + step * chars
        chars += len(text)
        word_end = end if position == len(texts) - 1 else start + step * chars
        spread.append({"text": text, "start": word_start, "end": word_end})
    return spread
