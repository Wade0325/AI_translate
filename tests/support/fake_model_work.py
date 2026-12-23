"""在跑模型的行程裡執行的假工作（#408）：不碰 torch，測 :mod:`app.transcription.local.model_process` 怎麼起行程、
傳回進度與結果、取消、失敗與結束。

子行程用名稱找到這些函式（spawn），所以都放在模組的最上層；參數 ``job`` 是測試給的 dict，``child`` 是
:class:`app.transcription.local.model_process.Child`。
"""

from __future__ import annotations

import os
import re
import textwrap
import time
from pathlib import Path
from typing import Any

FAKE_TORCH = textwrap.dedent("""
    _threads = 0

    def set_num_threads(n):
        global _threads
        _threads = n

    def get_num_threads():
        return _threads
""")
"""子行程匯入的假 torch：記下設成幾條執行緒。"""


def give_children_a_fake_torch(folder: Path, monkeypatch: Any) -> Path:
    """在 ``folder`` 放假的 ``torch.py``，放到 ``sys.path`` 最前面，回傳 ``folder``。子行程拿到的 ``sys.path`` 和這個
    行程相同（spawn），設定執行緒數時匯入的是它：CI 沒有裝 torch 也跑得了，也看得到設成幾條。"""
    folder.mkdir(exist_ok=True)
    (folder / "torch.py").write_text(FAKE_TORCH, encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    return folder


def report_and_return(job: dict, child: Any) -> Any:
    """依序回報 ``job["reports"]``，回傳 ``job["result"]``。"""
    for text in job["reports"]:
        child.progress.report(text)
    return job["result"]


def raise_error(job: dict, child: Any) -> None:
    """丟出 ``job["error"]``：（類別名稱, 訊息），``LocalNotReady`` 另外帶 ``job["reason"]``。例外在子行程裡建立：
    ``LocalNotReady`` 這類自己定義建構參數的例外 pickle 不回來，伺服器拿不到例外本身。"""
    kind, text = job["error"]
    if kind == "LocalNotReady":
        from app.transcription.local.weights import LocalNotReady

        raise LocalNotReady(job["reason"], text)
    raise {"MemoryError": MemoryError, "RuntimeError": RuntimeError, "ValueError": ValueError}[kind](text)


def log_a_line(job: dict, child: Any) -> None:
    """用模型的模組的 logger 寫一行 ``job["text"]``，像 moss.py 寫生成了幾個 token。"""
    from app.utils.logger import setup_logger

    setup_logger("app.transcription.local.moss").info(job["text"])


def allocate(job: dict, child: Any) -> None:
    """配置 ``job["mb"]`` MB 的記憶體、每一頁都寫過（算進私人工作集），留 ``job["seconds"]`` 秒再放掉。"""
    block = bytearray(job["mb"] * 2**20)
    for offset in range(0, len(block), 4096):
        block[offset] = 1
    time.sleep(job["seconds"])
    del block


def report_pid_and_wait(job: dict, child: Any) -> None:
    """回報「pid <這個行程的 pid>」，再卡在一個很長的呼叫裡，像 MOSS 讀整段錄音（prefill）時停不下來。"""
    child.progress.report(f"pid {os.getpid()}")
    time.sleep(job.get("seconds", 120))


def report_pid_and_return(job: dict, child: Any) -> Any:
    """回報「pid <這個行程的 pid>」，接著馬上回傳 ``job["result"]``（子行程送出結果就結束）。"""
    child.progress.report(f"pid {os.getpid()}")
    return job["result"]


def report_pid_and_exit(job: dict, child: Any) -> None:
    """回報「pid <這個行程的 pid>」，接著不傳回結果、立刻以 ``job["code"]`` 結束。"""
    child.progress.report(f"pid {os.getpid()}")
    os._exit(job["code"])


def report_pid_and_hold_the_gil(job: dict, child: Any) -> None:
    """回報「pid <這個行程的 pid>」，再卡在一個不放開 GIL 的 C 呼叫裡（``re`` 的災難性回溯，2^40 步）：這個行程裡
    別的 Python 執行緒都動不了，像 C 擴充的長時間運算。"""
    child.progress.report(f"pid {os.getpid()}")
    re.match(r"(a+)+$", "a" * 40 + "b")


def report_pid_and_keep_reporting(job: dict, child: Any) -> None:
    """回報「pid <這個行程的 pid>」，之後每 5 毫秒回報一次進度，最多 ``job["seconds"]`` 秒。"""
    child.progress.report(f"pid {os.getpid()}")
    deadline = time.monotonic() + job.get("seconds", 60)
    while time.monotonic() < deadline:
        child.progress.report("本機模型：強制對齊中...")
        time.sleep(0.005)


def exit_now(job: dict, child: Any) -> None:
    """不傳回結果、立刻以 ``job["code"]`` 結束，像被系統或別的程式結束。"""
    os._exit(job["code"])


_PRIORITY_CLASSES = {0x40: "IDLE", 0x4000: "BELOW_NORMAL", 0x20: "NORMAL", 0x8000: "ABOVE_NORMAL", 0x80: "HIGH"}


def _priority_class() -> str:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
    kernel32.GetPriorityClass.restype = wintypes.DWORD
    return _PRIORITY_CLASSES.get(kernel32.GetPriorityClass(kernel32.GetCurrentProcess()), "?")


def priority_around_loading(job: dict, child: Any) -> dict:
    """這個行程的優先順序類別（Windows）：模型載入完（``child.loaded()``）之前與之後。"""
    before = _priority_class()
    child.loaded()
    return {"before": before, "after": _priority_class()}


def affinity(job: dict, child: Any) -> list[int]:
    """這個行程綁在哪些邏輯處理器上（Windows ``GetProcessAffinityMask``）。"""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t),
                                                ctypes.POINTER(ctypes.c_size_t)]
    process_mask, system_mask = ctypes.c_size_t(), ctypes.c_size_t()
    assert kernel32.GetProcessAffinityMask(kernel32.GetCurrentProcess(), ctypes.byref(process_mask),
                                           ctypes.byref(system_mask))
    return [bit for bit in range(64) if process_mask.value >> bit & 1]


def threads(job: dict, child: Any) -> dict:
    """子行程裡的執行緒設定：torch（測試放的假模組）設成幾條，以及 OpenMP、MKL 的環境變數。"""
    import torch

    return {"torch": torch.get_num_threads(), "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS"),
            "MKL_NUM_THREADS": os.environ.get("MKL_NUM_THREADS")}
