import sys

import pytest

from app.transcription.local import cpu

REAL_MEMORY = cpu.memory
REAL_DETECT = cpu.detect


@pytest.mark.skipif(sys.platform != "win32", reason="讀 Windows 的記憶體")
class TestThisWindowsComputer:
    def test_reads_the_total_and_what_is_available_now(self):
        found = REAL_MEMORY()

        assert found.total_gb is not None and found.available_gb is not None
        assert 0 < found.available_gb <= found.total_gb

    def test_the_total_is_what_windows_sees_not_what_is_installed(self, monkeypatch):
        psutil = pytest.importorskip("psutil")
        monkeypatch.setattr(cpu, "memory", REAL_MEMORY)

        assert REAL_DETECT().memory_gb == pytest.approx(psutil.virtual_memory().total / 2**30, abs=0.01)


class TestAvailableMemoryBeforeEachChunk:
    def test_less_than_6_5_gb_is_low(self):
        assert cpu.Memory(15.7, 6.4).available_is_low

    def test_exactly_6_5_gb_is_enough(self):
        assert not cpu.Memory(15.7, 6.5).available_is_low

    def test_when_it_cannot_be_read_it_is_not_low(self):
        assert not cpu.Memory(15.7, None).available_is_low
