"""這台電腦的 CPU：裝置選單的 CPU 那一列（#406）寫它的型號，能不能用看記憶體總量；以及用 CPU 轉錄時的暫定值。

只用標準函式庫：CI 與 Docker 的映像沒有 psutil，免安裝版的 psutil 是 accelerate 帶進來的、沒有釘版本。Windows 以外
（Docker 模式的 GPU worker 在 Linux 上跑測試）讀 /proc 與 sysconf，讀不到就當成不知道。
"""

from __future__ import annotations

import os
import platform
import re
import sys
from collections.abc import Sequence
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


# ─── 用 CPU 轉錄時怎麼用 CPU（#408、#402 Q8）──────────────────────────────────────────────────

@dataclass(frozen=True)
class Core:
    """一顆實體核心（Windows ``GetLogicalProcessorInformationEx`` 的 ``RelationProcessorCore``）。"""

    efficiency_class: int
    """效率等級：數字大的是效能核心（i7-12700K 的效能核心是 1、節能核心是 0）；只有一種核心的 CPU 都是 0。"""
    logical_processors: tuple[int, ...]
    """這顆核心的邏輯處理器編號：有超執行緒時兩個，沒有時一個。"""


@dataclass(frozen=True)
class ThreadPlan:
    """用 CPU 轉錄時，跑模型的行程怎麼用 CPU。"""

    threads: int
    """PyTorch 開幾條執行緒。"""
    processors: tuple[int, ...] | None = None
    """行程綁在這些邏輯處理器上；None 是不綁。"""


def plan_for(cores: Sequence[Core]) -> ThreadPlan:
    """照 CPU 的結構決定怎麼用 CPU（Q8，規則照 #404 的實測）。純函式。

    - 執行緒數：用滿所有效能核心，開效能核心（效率等級最大的那種核心）的顆數；只有一種核心時就是實體核心數。不看
      當下忙不忙：執行緒數固定，同一台電腦每次的輸出才一樣。
    - 綁核心：有效能核心和節能核心兩種時，綁在每顆效能核心編號最小的邏輯處理器（同一顆核心的第二個與節能核心都不放）：
      跑模型的行程載入完會調低優先順序，不綁的話 Windows 把它的執行緒擠到節能核心上，慢一倍。只有一種核心時不綁，
      讓 Windows 避開使用者正在用的核心。好幾個處理器群組（超過 64 個邏輯處理器）時不綁：只能在一個群組裡綁。
    """
    fastest = max(core.efficiency_class for core in cores)
    performance = [core for core in cores if core.efficiency_class == fastest]
    processors = None
    if len(performance) < len(cores):
        firsts = tuple(min(core.logical_processors) for core in performance)
        processors = firsts if max(firsts) < 64 and max(_all_processors(cores)) < 64 else None
    return ThreadPlan(threads=len(performance), processors=processors)


def _all_processors(cores: Sequence[Core]) -> list[int]:
    return [number for core in cores for number in core.logical_processors]


def transcription_plan() -> ThreadPlan:
    """這台電腦用 CPU 轉錄時怎麼用 CPU（:func:`plan_for`）。跑模型的行程照它設定，轉錄環境記它的執行緒數，兩邊
    走同一段程式。讀不到 CPU 的結構時（Windows 以外，或系統呼叫失敗）每個邏輯處理器一條，數字照樣固定。"""
    found = cores()
    if found:
        return plan_for(found)
    return ThreadPlan(threads=os.cpu_count() or 1)


def cores() -> tuple[Core, ...]:
    """這台電腦的每顆實體核心（Windows ``GetLogicalProcessorInformationEx``）；Windows 以外或讀不到時是空的。

    邏輯處理器的編號是 處理器群組 × 64 ＋ 群組裡的位置：64 個邏輯處理器以下的電腦只有一個群組，編號就是工作管理員
    看到的那個。
    """
    if sys.platform != "win32":
        return ()
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetLogicalProcessorInformationEx.argtypes = [ctypes.c_int, ctypes.c_void_p,
                                                          ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetLogicalProcessorInformationEx.restype = wintypes.BOOL
    relation_processor_core = 0
    size = wintypes.DWORD(0)
    kernel32.GetLogicalProcessorInformationEx(relation_processor_core, None, ctypes.byref(size))
    if not size.value:
        return ()
    buffer = ctypes.create_string_buffer(size.value)
    if not kernel32.GetLogicalProcessorInformationEx(relation_processor_core, buffer, ctypes.byref(size)):
        return ()
    return _parse_cores(buffer.raw[:size.value], ctypes.sizeof(ctypes.c_void_p))


def _parse_cores(raw: bytes, pointer_size: int) -> tuple[Core, ...]:
    """``SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX`` 一筆接一筆：Relationship（4 bytes）、Size（4）、
    ``PROCESSOR_RELATIONSHIP``（Flags 1、EfficiencyClass 1、Reserved 20、GroupCount 2、``GROUP_AFFINITY`` 陣列：
    Mask 是 KAFFINITY，64 位元的 Windows 是 8 bytes，接著 Group 2、Reserved 6）。"""
    found = []
    offset = 0
    while offset + 8 <= len(raw):
        size = int.from_bytes(raw[offset + 4:offset + 8], "little")
        if size <= 0:
            break
        efficiency_class = raw[offset + 9]
        group_count = int.from_bytes(raw[offset + 30:offset + 32], "little")
        processors = []
        for index in range(group_count):
            start = offset + 32 + index * (pointer_size + 8)
            mask = int.from_bytes(raw[start:start + pointer_size], "little")
            group = int.from_bytes(raw[start + pointer_size:start + pointer_size + 2], "little")
            processors += [group * 64 + bit for bit in range(pointer_size * 8) if mask >> bit & 1]
        found.append(Core(efficiency_class, tuple(processors)))
        offset += size
    return tuple(found)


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
