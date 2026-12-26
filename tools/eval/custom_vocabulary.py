from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class CustomVocabulary:
    terms: list[str] = field(default_factory=list)
    zh_terms: list[str] = field(default_factory=list)

    @property
    def all_terms(self) -> list[str]:
        return [*self.terms, *self.zh_terms]


def load_custom_vocabulary(*paths: str | Path) -> CustomVocabulary:
    vocabulary = CustomVocabulary()
    for p in paths:
        data = json.loads(Path(p).read_text(encoding="utf-8"))
        for merged, key in ((vocabulary.terms, "terms"), (vocabulary.zh_terms, "zh_terms")):
            for t in data.get(key, []):
                if t not in merged:
                    merged.append(t)
    return vocabulary
