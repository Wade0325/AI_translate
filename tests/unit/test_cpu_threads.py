"""用 CPU 轉錄時開幾條執行緒（#408、#402 Q8）：用滿所有效能核心；有效能核心和節能核心兩種時只開效能核心；
執行緒數照 CPU 的結構決定，不隨當下忙不忙改變。

拓撲照 Windows 的 ``GetLogicalProcessorInformationEx`` 讀到的寫：每顆實體核心的效率等級（數字大的是效能核心，只有
一種核心時都是 0）與它的邏輯處理器。
"""
import os
import sys

import pytest

from app.transcription.local import cpu
from app.transcription.local.cpu import Core

REAL_CORES = cpu.cores
"""真的讀 CPU 結構：tests/conftest.py 的 ``test_cpu`` 在每個測試把 ``cpu.cores`` 換成假的，這裡在換之前先留著。"""

I7_12700K = (*(Core(1, (2 * i, 2 * i + 1)) for i in range(8)),   # 8 顆效能核心，各 2 個邏輯處理器
             *(Core(0, (16 + i,)) for i in range(4)))            # 4 顆節能核心
"""維護者的桌機：logical processor 0～15 是效能核心，16～19 是節能核心（研究區 runs/cpu-moss-bench/cpu_sets.py）。"""

I5_1135G7 = tuple(Core(0, (2 * i, 2 * i + 1)) for i in range(4))
"""目標機種的筆電：4 核 8 緒，只有一種核心。"""


class TestThreads:
    def test_a_cpu_with_two_kinds_of_cores_uses_only_the_performance_cores(self):
        assert cpu.plan_for(I7_12700K).threads == 8

    def test_a_cpu_with_one_kind_of_core_uses_every_physical_core(self):
        assert cpu.plan_for(I5_1135G7).threads == 4

    def test_cores_without_hyperthreading_count_once_each(self):
        assert cpu.plan_for(tuple(Core(0, (i,)) for i in range(6))).threads == 6


class TestPinning:
    """#404 量到：調低優先順序之後不綁核心，Windows 把執行緒擠到節能核心上（60 秒的錄音 0.61 倍變 1.23～1.33 倍）。
    所以有兩種核心的 CPU 綁在效能核心上；只有一種核心的不綁（協調者 2026-12-22 的決定：那裡沒有節能核心可以掉過去，
    不綁的話 Windows 才能避開使用者正在用的核心；#404 建議也綁，但沒有量過）。"""

    def test_two_kinds_of_cores_pin_to_the_first_processor_of_each_performance_core(self):
        # 同一顆核心的第二個邏輯處理器與節能核心都不放（#404 量的就是這樣綁）
        assert cpu.plan_for(I7_12700K).processors == (0, 2, 4, 6, 8, 10, 12, 14)

    def test_one_kind_of_core_is_not_pinned(self):
        assert cpu.plan_for(I5_1135G7).processors is None

    def test_more_than_one_processor_group_is_not_pinned(self):
        # 超過 64 個邏輯處理器的電腦有好幾個處理器群組，綁核心只能在一個群組裡設；不在目標機種裡，照樣開效能核心數條
        big = (*(Core(1, (2 * i, 2 * i + 1)) for i in range(40)), *(Core(0, (80 + i,)) for i in range(8)))

        assert cpu.plan_for(big) == cpu.ThreadPlan(threads=40, processors=None)


class TestThisComputer:
    @pytest.mark.skipif(sys.platform != "win32", reason="讀 Windows 的 CPU 結構")
    def test_windows_reports_every_logical_processor_once(self):
        found = REAL_CORES()

        processors = [number for core in found for number in core.logical_processors]
        assert len(processors) == len(set(processors)) == os.cpu_count()

    def test_without_the_structure_every_logical_processor_gets_a_thread(self, monkeypatch):
        # 讀不到結構（Windows 以外，或系統呼叫失敗）：照邏輯處理器數開，數字照樣固定
        monkeypatch.setattr(cpu, "cores", lambda: ())
        monkeypatch.setattr(cpu.os, "cpu_count", lambda: 6)

        assert cpu.transcription_plan().threads == 6
