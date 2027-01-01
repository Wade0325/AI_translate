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


def give_children_a_fake_torch(folder: Path, monkeypatch: Any) -> Path:
    folder.mkdir(exist_ok=True)
    (folder / "torch.py").write_text(FAKE_TORCH, encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    return folder


def report_and_return(job: dict, child: Any) -> Any:
    for reported in job["reports"]:
        if isinstance(reported, str):
            child.progress.report(reported)
        else:
            child.progress.transcribed_to(reported)
    return job["result"]


def raise_error(job: dict, child: Any) -> None:
    kind, text = job["error"]
    if kind == "LocalNotReady":
        from app.transcription.local.weights import LocalNotReady

        raise LocalNotReady(job["reason"], text)
    raise {"MemoryError": MemoryError, "RuntimeError": RuntimeError, "ValueError": ValueError}[kind](text)


def log_a_line(job: dict, child: Any) -> None:
    from app.utils.logger import setup_logger

    setup_logger("app.transcription.local.moss").info(job["text"])


def allocate(job: dict, child: Any) -> None:
    block = bytearray(job["mb"] * 2**20)
    for offset in range(0, len(block), 4096):
        block[offset] = 1
    time.sleep(job["seconds"])
    del block


def report_pid_and_wait(job: dict, child: Any) -> None:
    child.progress.report(f"pid {os.getpid()}")
    time.sleep(job.get("seconds", 120))


def report_pid_and_return(job: dict, child: Any) -> Any:
    child.progress.report(f"pid {os.getpid()}")
    return job["result"]


def report_pid_and_exit(job: dict, child: Any) -> None:
    child.progress.report(f"pid {os.getpid()}")
    os._exit(job["code"])


def report_pid_and_hold_the_gil(job: dict, child: Any) -> None:
    """卡在一個不放開 GIL 的 C 呼叫裡（``re`` 的災難性回溯，2^40 步）"""
    child.progress.report(f"pid {os.getpid()}")
    re.match(r"(a+)+$", "a" * 40 + "b")


def report_pid_and_keep_reporting(job: dict, child: Any) -> None:
    child.progress.report(f"pid {os.getpid()}")
    deadline = time.monotonic() + job.get("seconds", 60)
    while time.monotonic() < deadline:
        child.progress.report("強制對齊中")
        time.sleep(0.005)


def exit_now(job: dict, child: Any) -> None:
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
    before = _priority_class()
    child.loaded()
    return {"before": before, "after": _priority_class()}


def affinity(job: dict, child: Any) -> list[int]:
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
    import torch

    return {"torch": torch.get_num_threads(), "OMP_NUM_THREADS": os.environ.get("OMP_NUM_THREADS"),
            "MKL_NUM_THREADS": os.environ.get("MKL_NUM_THREADS")}
