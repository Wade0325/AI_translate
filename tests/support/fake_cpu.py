from __future__ import annotations

from typing import Any

NAME = "Test CPU"
MEMORY_GB = 32.0
AVAILABLE_MEMORY_GB = 20.0

PERFORMANCE_CORES = 6


def install(monkeypatch: Any) -> None:
    from app.transcription.local import cpu

    monkeypatch.setattr(cpu, "detect", lambda: cpu.Cpu(NAME, memory_gb=MEMORY_GB))
    monkeypatch.setattr(cpu, "memory", lambda: cpu.Memory(MEMORY_GB, AVAILABLE_MEMORY_GB))
    cores = (*(cpu.Core(1, (2 * i, 2 * i + 1)) for i in range(PERFORMANCE_CORES)),
             *(cpu.Core(0, (2 * PERFORMANCE_CORES + i,)) for i in range(4)))
    monkeypatch.setattr(cpu, "cores", lambda: cores)
