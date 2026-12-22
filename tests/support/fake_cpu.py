"""測試用的 CPU（#406、#408）：tests/conftest.py 的 ``test_cpu`` 在每個測試換上，測試不看跑測試那台電腦的 CPU。"""

from __future__ import annotations

from typing import Any

NAME = "Test CPU"
MEMORY_GB = 32.0

PERFORMANCE_CORES = 6
"""效能核心數，也就是用 CPU 轉錄時開幾條執行緒（#408）。和假 torch 預設的執行緒數（12）不同，測得出轉錄環境記的是
規則算出的數字。"""


def install(monkeypatch: Any) -> None:
    """換上「Test CPU」：記憶體 32 GB；6 顆效能核心（各 2 個邏輯處理器）加 4 顆節能核心。"""
    from app.transcription.local import cpu

    monkeypatch.setattr(cpu, "detect", lambda: cpu.Cpu(NAME, memory_gb=MEMORY_GB))
    cores = (*(cpu.Core(1, (2 * i, 2 * i + 1)) for i in range(PERFORMANCE_CORES)),
             *(cpu.Core(0, (2 * PERFORMANCE_CORES + i,)) for i in range(4)))
    monkeypatch.setattr(cpu, "cores", lambda: cores)
