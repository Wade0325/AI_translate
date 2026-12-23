"""用 CPU 轉錄時看的記憶體（#409、#402 Q20）：每段開始前，可用的記憶體放不下 MOSS 的行程時提示，照樣轉。

記憶體總量的門檻（停用 CPU）照裝置選單看，見 tests/unit/test_local_devices.py。
"""
import sys

import pytest

from app.transcription.local import cpu

REAL_MEMORY = cpu.memory
REAL_DETECT = cpu.detect
"""真的讀記憶體與 CPU：tests/conftest.py 的 ``test_cpu`` 在每個測試把它們換成假的，這裡在換之前先留著。"""


@pytest.mark.skipif(sys.platform != "win32", reason="讀 Windows 的記憶體")
class TestThisWindowsComputer:
    def test_reads_the_total_and_what_is_available_now(self):
        found = REAL_MEMORY()

        assert found.total_gb is not None and found.available_gb is not None
        assert 0 < found.available_gb <= found.total_gb

    def test_the_total_is_what_windows_sees_not_what_is_installed(self, monkeypatch):
        # psutil 讀的也是 Windows 看得到的總量（GlobalMemoryStatusEx 的 ullTotalPhys）；維護者的電腦裝了 64 GB，看得到約
        # 63.8 GB。CI 沒有 psutil，跳過
        psutil = pytest.importorskip("psutil")
        monkeypatch.setattr(cpu, "memory", REAL_MEMORY)

        assert REAL_DETECT().memory_gb == pytest.approx(psutil.virtual_memory().total / 2**30, abs=0.01)


class TestAvailableMemoryBeforeEachChunk:
    """門檻 6.5 GB（#404）：MOSS 的行程 5 分鐘一段要 6.27～6.35 GB。每段開始前 MOSS 的行程還沒起，伺服器與瀏覽器已經算在
    用掉的裡面，所以只要放得下 MOSS 的峰值。"""

    def test_less_than_6_5_gb_is_low(self):
        assert cpu.Memory(15.7, 6.4).available_is_low

    def test_exactly_6_5_gb_is_enough(self):
        assert not cpu.Memory(15.7, 6.5).available_is_low

    def test_when_it_cannot_be_read_it_is_not_low(self):
        # 不知道的不提示
        assert not cpu.Memory(15.7, None).available_is_low
