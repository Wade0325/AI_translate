from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

PROBS = "speaker_probs"
CONFIDENCE = "speaker_confidence"


def renamed(segment: Mapping[str, Any], mapping: Mapping[str, str]) -> Optional[Dict[str, float]]:
    probs = segment.get(PROBS)
    if probs is None:
        return None
    if not mapping:
        return dict(probs)
    speaker = segment.get("speaker")
    out: Dict[str, float] = {}
    for label, probability in probs.items():
        if label in mapping:
            new = mapping[label]
        elif label == speaker:
            new = label
        else:
            continue
        out[new] = out.get(new, 0.0) + probability
    return out


def settled(segment: Mapping[str, Any]) -> Dict[str, Any]:
    out = dict(segment)
    if PROBS not in out:
        return out
    probs = out.pop(PROBS)
    speaker = out.get("speaker")
    out[CONFIDENCE] = None if probs is None or speaker is None else probs.get(speaker)
    return out
