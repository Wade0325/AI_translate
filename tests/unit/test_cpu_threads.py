import os
import sys

import pytest

from app.transcription.local import cpu
from app.transcription.local.cpu import Core

REAL_CORES = cpu.cores

I7_12700K = (*(Core(1, (2 * i, 2 * i + 1)) for i in range(8)),
             *(Core(0, (16 + i,)) for i in range(4)))

I5_1135G7 = tuple(Core(0, (2 * i, 2 * i + 1)) for i in range(4))


class TestThreads:
    def test_a_cpu_with_two_kinds_of_cores_uses_only_the_performance_cores(self):
        assert cpu.plan_for(I7_12700K).threads == 8

    def test_a_cpu_with_one_kind_of_core_uses_every_physical_core(self):
        assert cpu.plan_for(I5_1135G7).threads == 4

    def test_cores_without_hyperthreading_count_once_each(self):
        assert cpu.plan_for(tuple(Core(0, (i,)) for i in range(6))).threads == 6


class TestPinning:
    def test_two_kinds_of_cores_pin_to_the_first_processor_of_each_performance_core(self):
        assert cpu.plan_for(I7_12700K).processors == (0, 2, 4, 6, 8, 10, 12, 14)

    def test_one_kind_of_core_is_not_pinned(self):
        assert cpu.plan_for(I5_1135G7).processors is None

    def test_more_than_one_processor_group_is_not_pinned(self):
        big = (*(Core(1, (2 * i, 2 * i + 1)) for i in range(40)), *(Core(0, (80 + i,)) for i in range(8)))

        assert cpu.plan_for(big) == cpu.ThreadPlan(threads=40, processors=None)


class TestThisComputer:
    @pytest.mark.skipif(sys.platform != "win32", reason="讀 Windows 的 CPU 結構")
    def test_windows_reports_every_logical_processor_once(self):
        found = REAL_CORES()

        processors = [number for core in found for number in core.logical_processors]
        assert len(processors) == len(set(processors)) == os.cpu_count()

    def test_without_the_structure_every_logical_processor_gets_a_thread(self, monkeypatch):
        monkeypatch.setattr(cpu, "cores", lambda: ())
        monkeypatch.setattr(cpu.os, "cpu_count", lambda: 6)

        assert cpu.transcription_plan().threads == 6
