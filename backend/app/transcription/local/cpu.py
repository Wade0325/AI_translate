"""這台電腦的 CPU：裝置選單的 CPU 那一列（#406）寫它的型號，能不能用看記憶體總量；以及用 CPU 轉錄時的單次長度、記憶體
門檻與提示（#409），和跑模型的行程怎麼用 CPU（#408）。

單次長度與記憶體的數字照 #404 在維護者的桌機（i7-12700K）上的實測與維護者的定案（#402 Q28），見
https://github.com/Wade0325/AI_translate/issues/404#issuecomment-7942845658 。記憶體的 GB 是 2^30 位元組，和工作管理員
一樣；行程的峰值是私人工作集（工作管理員「記憶體（私人工作集）」那一欄）。

只用標準函式庫：CI 與 Docker 的映像沒有 psutil，免安裝版的 psutil 是 accelerate 帶進來的、沒有釘版本。Windows 以外
（Docker 模式的 GPU worker 在 Linux 上跑測試）讀 /proc 與 sysconf，讀不到就當成不知道。
"""

from __future__ import annotations

import math
import os
import platform
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass

# ─── 用 CPU 轉錄的單次長度與記憶體（#409，數字照 #404 的實測）──────────────────────────────────────

CPU_SINGLE_PASS_SECONDS = 300.0
"""用 CPU 時的單次長度（秒）：5 分鐘。每台電腦都一樣，維護者電腦上的 CPU 基準才代表筆電使用者（#402 Q6、Q28）。

16 GB 的電腦 5 分鐘與 10 分鐘一段都放得下，但段越長越慢：逐字生成每個 token 都要讀過整份權重與到目前為止的 KV cache，
段越長每個 token 越慢、token 也越多。分段轉錄把錄音一直切成兩段，直到每段不超過單次長度：1 小時的錄音是 16 段
3.75 分鐘對 8 段 7.5 分鐘，單次 10 分鐘整檔推算慢 29～38%。記憶體總量的門檻也比較低（13 GB 對 14 GB），內顯保留 2 GB
記憶體的 16 GB 電腦（Windows 看得到約 13.9 GB）不會被擋下。代價是接段多一倍，錯字率與說話者差多少在 #413 的 CPU 基準看。"""

CPU_MIN_VISIBLE_MEMORY_GB = 13.0
"""Windows 看得到的記憶體總量（:attr:`Memory.total_gb`）低於這個數字時 CPU 停用（Q2、Q7）。

放得下一段：MOSS 的行程 5 分鐘一段最多 6.35 GB，加上 Windows 與開著 app 的瀏覽器約 5.7 GB、伺服器約 0.6 GB，約 12.7 GB。
標示 16 GB 的電腦看得到約 15.7 GB（內顯在 BIOS 保留 2 GB 時約 13.9 GB），都過；12 GB 的電腦（約 11.7 GB）、內顯保留
4 GB 的 16 GB 電腦（約 12 GB）停用。看實際裝了多少的話，後者會被放行，其實不夠用。強制對齊的行程在 MOSS 的行程結束
之後才起，最多 5.1 GB，比 MOSS 小。"""

CPU_NOMINAL_MEMORY_GB = 16
"""CPU 停用時告訴使用者大約要多少記憶體（GB）：電腦上標示的記憶體大小（標示 16 GB 的電腦），和 README 的系統需求一樣，
只寫給人看。真正的門檻是 Windows 看得到的 :data:`CPU_MIN_VISIBLE_MEMORY_GB`。"""

CPU_LOW_AVAILABLE_MEMORY_GB = 6.5
"""每段開始前可用的記憶體（:attr:`Memory.available_gb`）低於這個數字時（:attr:`Memory.available_is_low`），進度提示其他程式佔用了很多記憶體，照樣轉
（Q20）。放得下 MOSS 的行程 5 分鐘一段的峰值（6.27～6.35 GB，說話的密度差兩倍多也一樣）：那時 MOSS 的行程還沒起，
伺服器與瀏覽器已經算在用掉的裡面。強制對齊的行程比較小，不另外看。"""


def rounded_down(gb: float) -> float:
    """寫給人看的記憶體（GB）：取到小數一位、無條件捨去。和門檻並列時不會進位到門檻：12.96 寫成 12.9，不會寫成 13.0
    卻低於 13 GB。"""
    return math.floor(gb * 10) / 10


@dataclass(frozen=True)
class Cpu:
    """偵測到的 CPU。"""

    name: str
    """型號，例如「Intel Core i7-12700K」。"""
    memory_gb: float | None
    """Windows 看得到的記憶體總量（GB，:attr:`Memory.total_gb`）；查不到時是 None。"""

    @property
    def shown_memory_gb(self) -> float | None:
        """寫給使用者看的記憶體總量（GB，:func:`rounded_down`）：12.96 寫成 12.9，不會寫成門檻的 13.0 卻停用；查不到時是
        None。"""
        return None if self.memory_gb is None else rounded_down(self.memory_gb)

    @property
    def has_enough_memory(self) -> bool:
        """記憶體總量夠用 CPU 轉錄；查不到時不擋（不知道的不擋）。"""
        return self.memory_gb is None or self.memory_gb >= CPU_MIN_VISIBLE_MEMORY_GB


def detect() -> Cpu:
    """這台電腦的 CPU 型號與記憶體總量。每次都重新讀：很快（登錄檔與一次系統呼叫），不必快取。"""
    return Cpu(clean_name(_reported_name()), memory().total_gb)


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
    two_kinds = len(performance) < len(cores)
    one_group = all(number < 64 for core in cores for number in core.logical_processors)
    processors = tuple(min(core.logical_processors) for core in performance) if two_kinds and one_group else None
    return ThreadPlan(threads=len(performance), processors=processors)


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
    name = _CPU_WORD.sub("", _GENERATION.sub("", without_trademarks(_CLOCK.sub("", reported))))
    return " ".join(name.split()) or "CPU"


def without_trademarks(reported: str) -> str:
    """Windows 回報的硬體名稱拿掉商標符號 (R)、(TM)：「Intel(R) UHD Graphics 770」→「Intel UHD Graphics 770」。CPU 的型號
    與 Windows 的顯示卡清單（:mod:`app.transcription.local.displays`）共用；空白由呼叫端整理。"""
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
    """這台電腦的記憶體（GB：2^30 位元組，和工作管理員一樣）。"""

    total_gb: float | None
    """Windows 看得到的總量（``ullTotalPhys``）：扣掉內顯等硬體保留的部分，標示 16 GB 的電腦約 15.7；查不到時是 None。"""
    available_gb: float | None
    """現在可用的量（``ullAvailPhys``）；查不到時是 None。"""

    @property
    def available_is_low(self) -> bool:
        """每段開始前可用的記憶體不夠：低於 :data:`CPU_LOW_AVAILABLE_MEMORY_GB`；查不到時不算（不知道的不提示）。"""
        return self.available_gb is not None and self.available_gb < CPU_LOW_AVAILABLE_MEMORY_GB


def memory() -> Memory:
    """這台電腦的記憶體總量與現在可用的量，兩個值用同一次系統呼叫讀（Windows ``GlobalMemoryStatusEx``）。Windows 以外
    總量讀 sysconf，可用量不讀（用 CPU 轉錄只在 Windows 上）；讀不到的是 None。"""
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
