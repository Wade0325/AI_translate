"""單次長度與記憶體的數字照 #404 在維護者的桌機（i7-12700K）上的實測與維護者的定案，見
https://github.com/Wade0325/AI_translate/issues/404#issuecomment-7942845658
"""

from __future__ import annotations

import math
import os
import platform
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass

CPU_SINGLE_PASS_SECONDS = 300.0

CPU_MIN_VISIBLE_MEMORY_GB = 13.0

CPU_NOMINAL_MEMORY_GB = 16

CPU_LOW_AVAILABLE_MEMORY_GB = 6.5


def rounded_down(gb: float) -> float:
    return math.floor(gb * 10) / 10


@dataclass(frozen=True)
class Cpu:
    name: str
    memory_gb: float | None

    @property
    def shown_memory_gb(self) -> float | None:
        return None if self.memory_gb is None else rounded_down(self.memory_gb)

    @property
    def has_enough_memory(self) -> bool:
        return self.memory_gb is None or self.memory_gb >= CPU_MIN_VISIBLE_MEMORY_GB


def detect() -> Cpu:
    return Cpu(clean_name(_reported_name()), memory().total_gb)


@dataclass(frozen=True)
class Core:
    efficiency_class: int
    """數字大的是效能核心（i7-12700K 的效能核心是 1、節能核心是 0）；只有一種核心的 CPU 都是 0。"""
    logical_processors: tuple[int, ...]


@dataclass(frozen=True)
class ThreadPlan:
    threads: int
    processors: tuple[int, ...] | None = None


def plan_for(cores: Sequence[Core]) -> ThreadPlan:
    """執行緒數固定，同一台電腦每次的輸出才一樣。
    跑模型的行程載入完會調低優先順序，不綁的話 Windows 把它的執行緒擠到節能核心上，慢一倍。
    好幾個處理器群組（超過 64 個邏輯處理器）時不綁：只能在一個群組裡綁。
    """
    fastest = max(core.efficiency_class for core in cores)
    performance = [core for core in cores if core.efficiency_class == fastest]
    two_kinds = len(performance) < len(cores)
    one_group = all(number < 64 for core in cores for number in core.logical_processors)
    processors = tuple(min(core.logical_processors) for core in performance) if two_kinds and one_group else None
    return ThreadPlan(threads=len(performance), processors=processors)


def transcription_plan() -> ThreadPlan:
    found = cores()
    if found:
        return plan_for(found)
    return ThreadPlan(threads=os.cpu_count() or 1)


def cores() -> tuple[Core, ...]:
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
    name = _CPU_WORD.sub("", _GENERATION.sub("", without_trademarks(_CLOCK.sub("", reported))))
    return " ".join(name.split()) or "CPU"


def without_trademarks(reported: str) -> str:
    return _TRADEMARK.sub("", reported)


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


@dataclass(frozen=True)
class Memory:
    total_gb: float | None
    available_gb: float | None

    @property
    def available_is_low(self) -> bool:
        return self.available_gb is not None and self.available_gb < CPU_LOW_AVAILABLE_MEMORY_GB


def memory() -> Memory:
    if sys.platform == "win32":
        return _windows_memory()
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (AttributeError, OSError, ValueError):
        total = None
    return Memory(total, None)


def _windows_memory() -> Memory:
    if sys.platform != "win32":
        return Memory(None, None)
    import ctypes
    from ctypes import wintypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(MemoryStatus)
    if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
        return Memory(None, None)
    return Memory(_gib(status.ullTotalPhys), _gib(status.ullAvailPhys))


def _gib(size: int) -> float | None:
    return size / 2**30 if size else None
