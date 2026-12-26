from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np
import soundfile as sf

DIMENSIONS = 64


class FakeEmbedder:
    def __init__(self) -> None:
        self.opened = 0
        self.open_error: Optional[Exception] = None
        self.notice: Optional[str] = None
        self.embed_error: Optional[Exception] = None
        self.calls: List[Tuple[Path, Tuple[Tuple[float, float], ...]]] = []

    def __call__(self, report: Callable[[str], None]) -> "FakeEmbedder":
        self.opened += 1
        if self.notice is not None:
            report(self.notice)
        if self.open_error is not None:
            raise self.open_error
        return self

    def embed(self, audio: Path, spans: Sequence[Tuple[float, float]]) -> List[Optional[np.ndarray]]:
        self.calls.append((audio, tuple(spans)))
        if self.embed_error is not None:
            raise self.embed_error
        samples, rate = sf.read(str(audio), dtype="float32", always_2d=True)
        mono = samples.mean(axis=1)
        return [_voice(mono[int(start * rate):int(end * rate)], end - start)
                for start, end in spans]


def _voice(piece: np.ndarray, seconds: float) -> Optional[np.ndarray]:
    if seconds <= 0 or not np.any(np.abs(piece) > 0.01):
        return None
    crossings = int(np.count_nonzero(np.signbit(piece[1:]) != np.signbit(piece[:-1])))
    tone = int(round(crossings / 2 / seconds / 100))
    vector = np.zeros(DIMENSIONS)
    vector[tone % DIMENSIONS] = 1.0
    return vector
