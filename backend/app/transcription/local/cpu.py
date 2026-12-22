"""這台電腦的 CPU：裝置選單的 CPU 那一列（#406）寫它的型號，能不能用看記憶體總量；以及用 CPU 轉錄時的暫定值。

只用標準函式庫：CI 與 Docker 的映像沒有 psutil，免安裝版的 psutil 是 accelerate 帶進來的、沒有釘版本。Windows 以外
（Docker 模式的 GPU worker 在 Linux 上跑測試）讀 /proc 與 sysconf，讀不到就當成不知道。
"""

from __future__ import annotations

import os
import platform
import re
import sys
from dataclasses import dataclass

# ─── 用 CPU 轉錄的暫定值（#402 Q26：#409 照 #404 的實測改成定案的數字）─────────────────────────────

CPU_SINGLE_PASS_SECONDS = 300.0
"""用 CPU 時的單次長度（秒），每台電腦都一樣（Q6）。暫定 5 分鐘：2026-12-21 在 i7-12700K 上用 4 條執行緒轉 5 分鐘的
公開錄音，記憶體峰值 7.75 GB，16 GB 的電腦放得下。"""

CPU_MIN_MEMORY_GB = 16
"""記憶體總量（GB）低於這個數字時 CPU 停用（Q2、Q7）。暫定 16：放得下一段 :data:`CPU_SINGLE_PASS_SECONDS`，再扣掉
Windows 與瀏覽器。比的是四捨五入到整數的 GB：Windows 讀不到實際裝了多少時，16 GB 的筆電可能只看得到約 15.7 GB。"""


@dataclass(frozen=True)
class Cpu:
    """偵測到的 CPU。"""

    name: str
    """型號，例如「Intel Core i7-12700K」。"""
    memory_gb: float | None
    """這台電腦的記憶體總量（GB）；查不到時是 None。"""

    @property
    def nominal_memory_gb(self) -> int | None:
        """記憶體總量四捨五入到整數 GB，和門檻比、寫給使用者看都用它；查不到時是 None。"""
        return None if self.memory_gb is None else round(self.memory_gb)

    @property
    def has_enough_memory(self) -> bool:
        """記憶體總量夠用 CPU 轉錄；查不到時不擋（不知道的不擋）。"""
        nominal = self.nominal_memory_gb
        return nominal is None or nominal >= CPU_MIN_MEMORY_GB


def detect() -> Cpu:
    """這台電腦的 CPU 型號與記憶體總量。每次都重新讀：很快（登錄檔與一次系統呼叫），不必快取。"""
    return Cpu(clean_name(_reported_name()), _memory_gb())


_CLOCK = re.compile(r"\s*@\s*[\d.]+\s*[GM]Hz\b", re.IGNORECASE)
_TRADEMARK = re.compile(r"\((?:R|TM)\)", re.IGNORECASE)
_GENERATION = re.compile(r"\b\d+(?:st|nd|rd|th) Gen\b", re.IGNORECASE)
_CPU_WORD = re.compile(r"\bCPU\b")


def clean_name(reported: str) -> str:
    """作業系統回報的 CPU 名稱只留型號：「12th Gen Intel(R) Core(TM) i7-12700K」→「Intel Core i7-12700K」。
    拿掉商標符號、世代、時脈與多餘的「CPU」；什麼都沒有時寫「CPU」。"""
    name = _CPU_WORD.sub("", _GENERATION.sub("", _TRADEMARK.sub("", _CLOCK.sub("", reported))))
    return " ".join(name.split()) or "CPU"


def _reported_name() -> str:
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0])
        except OSError:
            return ""
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as cpuinfo:
            for line in cpuinfo:
                key, _, value = line.partition(":")
                if key.strip() == "model name":
                    return value.strip()
    except OSError:
        pass
    return platform.processor()


def _memory_gb() -> float | None:
    if sys.platform == "win32":
        return _windows_memory_gb()
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (AttributeError, OSError, ValueError):
        return None


def _windows_memory_gb() -> float | None:
    """先讀實際裝了多少（``GetPhysicallyInstalledSystemMemory``，讀主機板的 SMBIOS：16 GB 的電腦就是 16.0）；讀不到時
    （例如某些虛擬機）用 Windows 看得到的總量（``GlobalMemoryStatusEx``，扣掉硬體保留的部分，16 GB 的筆電約 15.7）。"""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    kernel32 = ctypes.WinDLL("kernel32")
    installed_kib = ctypes.c_ulonglong()
    if kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(installed_kib)) and installed_kib.value:
        return installed_kib.value / 2**20
    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(MemoryStatus)
    if kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) and status.ullTotalPhys:
        return status.ullTotalPhys / 2**30
    return None
