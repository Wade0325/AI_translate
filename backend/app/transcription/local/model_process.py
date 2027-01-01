"""在伺服器的行程裡用 CPU 跑模型有三個問題：模型用過的記憶體沒有全部還回去，下一個模型疊上去；
按取消要等模型讀完整段錄音（prefill）才停；調低優先順序會連伺服器一起調低。

子行程用 ``multiprocessing`` 的 spawn 起：免安裝版隨包的 Python 有 ``python311._pth``，
工作目錄與 ``PYTHONPATH`` 都不在 ``sys.path`` 上，``python -m app.…`` 找不到 ``app``；
spawn 把伺服器的 ``sys.path`` 交給子行程。
"""

from __future__ import annotations

import contextlib
import functools
import logging
import multiprocessing
import os
import signal
import sys
import threading
import time
from typing import Any, Callable, Iterator, NoReturn, TypeVar

from app.core.error_codes import ErrorCode, TaskFailedError
from app.exceptions import TranscriptionCancelledError
from app.provider.base import CANCEL_CHECK_SECONDS, ProgressAndCancel
from app.transcription.local import cpu
from app.utils.logger import LOG_FILE, setup_logger

logger = setup_logger(__name__)

J = TypeVar("J")
R = TypeVar("R")

Work = Callable[[J, "Child"], R]
"""spawn 用名稱找它，所以要是模組最上層的函式。"""


class Child:
    def __init__(self, send: Callable[[tuple], None]):
        self._send = send
        self.progress = ProgressAndCancel(report=self._report, cancel_requested=lambda: False,
                                          transcribed_to=self._transcribed_to)

    def _report(self, text: str) -> None:
        self._send(("progress", text))

    def _transcribed_to(self, seconds: float) -> None:
        self._send(("transcribed_to", seconds))

    def loaded(self) -> None:
        """載入完才調：#404 量到一開始就調低、又有別的程式佔著效能核心時，光是 import 就卡 8～16 分鐘。"""
        _set_priority(_BELOW_NORMAL_PRIORITY_CLASS)


class ModelProcesses:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._live: set[Any] = set()
        self._stopped = False
        self._recorders: list[list[dict]] = []

    @contextlib.contextmanager
    def recording(self) -> Iterator[list[dict]]:
        recorded: list[dict] = []
        with self._lock:
            self._recorders.append(recorded)
        try:
            yield recorded
        finally:
            with self._lock:
                self._recorders.remove(recorded)

    def run(self, work: Work[J, R], job: J, progress: ProgressAndCancel, *, name: str) -> R:
        plan = cpu.transcription_plan()
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=_child_main, args=(work, job, plan, name, sender), name=f"Mimiji {name}",
                                  daemon=True)
        with self._lock:
            if self._stopped:
                receiver.close()
                sender.close()
                raise _interrupted(name)
            process.start()
            self._live.add(process)
        sender.close()  # 子行程結束時管線跟著斷，這邊讀到結尾
        assert process.pid is not None
        watch = _Watch(name, process.pid)
        succeeded = False
        try:
            _put_in_the_job_object(process.pid)
            result = self._wait(process, receiver, progress, name, watch)
            succeeded = True
            return result
        finally:
            if process.is_alive():
                process.kill()
            process.join()
            receiver.close()
            with self._lock:
                self._live.discard(process)
                recorders = list(self._recorders)
            record = watch.finish(succeeded)
            for recorded in recorders:
                recorded.append(record)

    def _wait(self, process: Any, receiver: Any, progress: ProgressAndCancel, name: str, watch: _Watch) -> Any:
        next_check = time.monotonic()
        while True:
            if time.monotonic() >= next_check:
                next_check = time.monotonic() + CANCEL_CHECK_SECONDS
                watch.sample()
                if progress.cancel_requested():
                    process.kill()
                    process.join()
                    raise TranscriptionCancelledError()
            try:
                if not receiver.poll(CANCEL_CHECK_SECONDS):
                    continue
                message = receiver.recv()
            except (EOFError, BrokenPipeError):
                # 在 poll() 等待時結束的，recv() 拋 EOFError；Windows 上在伺服器沒有
                # 等管線時結束、管線裡也沒有訊息了，poll() 一進去就拋 BrokenPipeError（PeekNamedPipe）。
                process.join()
                if self._stopped:
                    raise _interrupted(name) from None
                raise _ended_without_result(name, process.exitcode) from None
            if message[0] == "progress":
                progress.report(message[1])
            elif message[0] == "transcribed_to":
                progress.transcribed_to(message[1])
            elif message[0] == "threads":
                watch.threads = message[1]
            elif message[0] == "log":
                LOG_FILE.handle(logging.makeLogRecord(message[1]))
            elif message[0] == "result":
                return message[1]
            elif message[0] == "error":
                raise TaskFailedError(ErrorCode(message[1]), message[2])

    def stop_all(self) -> None:
        """不然 Python 結束前會等轉錄的執行緒，執行緒又等著模型跑完。"""
        with self._lock:
            self._stopped = True
            live = list(self._live)
        for process in live:
            process.kill()


_processes = ModelProcesses()


def recording() -> contextlib.AbstractContextManager[list[dict]]:
    return _processes.recording()


def run(work: Work[J, R], job: J, progress: ProgressAndCancel, *, name: str) -> R:
    return _processes.run(work, job, progress, name=name)


def stop_all() -> None:
    _processes.stop_all()


def _interrupted(name: str) -> TaskFailedError:
    return TaskFailedError(ErrorCode.INTERRUPTED, f"應用程式正在關閉，{_the_process(name)}結束了")


GIB = 2 ** 30


class _Watch:
    """私人工作集：作業系統不記它的峰值，每 :data:`CANCEL_CHECK_SECONDS` 秒取樣一次。
    行程結束後只要 handle 還開著，作業系統記的峰值照樣讀得到。
    """

    def __init__(self, name: str, pid: int):
        self.name = name
        self.threads: int | None = None
        self._started = time.monotonic()
        self._handle = _open_for_query(pid)
        self._peak_private: int | None = None

    def sample(self) -> None:
        if self._handle is None:
            return
        try:
            private = _private_working_set(self._handle)
        except OSError:
            private = None
        if private is not None and (self._peak_private is None or private > self._peak_private):
            self._peak_private = private

    def finish(self, succeeded: bool) -> dict:
        seconds = time.monotonic() - self._started
        peak_working_set = peak_commit = None
        if self._handle is not None:
            try:
                self.sample()
                peak_working_set, peak_commit = _peaks(self._handle)
            except OSError:
                pass
            finally:
                _close(self._handle)
                self._handle = None
        record = {
            "name": self.name,
            "succeeded": succeeded,
            "seconds": round(seconds, 3),
            "threads": self.threads,
            "peak_private_working_set_gb": _gb(self._peak_private),
            "peak_working_set_gb": _gb(peak_working_set),
            "peak_commit_gb": _gb(peak_commit),
        }
        logger.info(f"{_the_process(self.name)}{'結束' if succeeded else '沒有跑完'}：{seconds:.1f} 秒，"
                    f"{'？' if self.threads is None else self.threads} 條執行緒；記憶體峰值：私人工作集 "
                    f"{_shown(record['peak_private_working_set_gb'])}、工作集 {_shown(record['peak_working_set_gb'])}、"
                    f"認可大小 {_shown(record['peak_commit_gb'])}")
        return record


def _gb(size: int | None) -> float | None:
    return None if size is None else round(size / GIB, 2)


def _shown(gb: float | None) -> str:
    return "量不到" if gb is None else f"{gb} GB"


def _windows_only() -> NoReturn:
    raise OSError("只有 Windows 有這個系統呼叫")


@functools.cache
def _kernel32() -> Any:
    if sys.platform != "win32":
        _windows_only()
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "OpenProcess": ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
        "K32GetProcessMemoryInfo": ([wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
        "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
        "SetInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
        "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        "GetCurrentProcess": ([], wintypes.HANDLE),
        "SetPriorityClass": ([wintypes.HANDLE, wintypes.DWORD], wintypes.BOOL),
        "SetProcessAffinityMask": ([wintypes.HANDLE, ctypes.c_size_t], wintypes.BOOL),
    }
    for name, (argtypes, restype) in signatures.items():
        function = getattr(kernel32, name)
        function.argtypes = argtypes
        function.restype = restype
    return kernel32


def _open_for_query(pid: int) -> int | None:
    if sys.platform != "win32":
        return None
    handle = _kernel32().OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    return handle or None


def _close(handle: int) -> None:
    _kernel32().CloseHandle(handle)


def _memory_counters_type() -> Any:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivateUsage", ctypes.c_size_t), ("PrivateWorkingSetSize", ctypes.c_size_t),
                    ("SharedCommitUsage", ctypes.c_ulonglong)]

    return Counters


def _counters(handle: int, size: int) -> Any:
    if sys.platform != "win32":
        _windows_only()
    import ctypes

    counters = _memory_counters_type()()
    counters.cb = size
    if not _kernel32().K32GetProcessMemoryInfo(handle, ctypes.byref(counters), size):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters


def _private_working_set(handle: int) -> int | None:
    import ctypes

    try:
        counters = _counters(handle, ctypes.sizeof(_memory_counters_type()))
    except OSError:
        return None
    return counters.PrivateWorkingSetSize or None


def _peaks(handle: int) -> tuple[int, int]:
    import ctypes

    counters = _counters(handle, 2 * 4 + 8 * ctypes.sizeof(ctypes.c_size_t))
    return counters.PeakWorkingSetSize, counters.PeakPagefileUsage


_job_object: int | None = None
_job_object_lock = threading.Lock()


def _put_in_the_job_object(pid: int) -> None:
    """伺服器的行程不管怎麼結束（包括被直接結束），Windows 都關掉這個 Job Object 的 handle，
    裡面的子行程跟著結束（Kill-on-close）；子行程卡在不放開 GIL 的呼叫裡、自己看著伺服器的執行緒動不了時，
    也收得掉。
    """
    if sys.platform != "win32":
        return
    import ctypes

    kernel32 = _kernel32()
    try:
        job_object = _kill_on_close_job_object()
        process = kernel32.OpenProcess(0x0100 | 0x0001, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not kernel32.AssignProcessToJobObject(job_object, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel32.CloseHandle(process)
    except OSError as error:
        logger.warning(f"跑模型的行程放不進 Job Object，伺服器被直接結束時靠它自己看著伺服器結束: {error}")


def _kill_on_close_job_object() -> int:
    """handle 不關：伺服器的行程結束時 Windows 關掉它，裡面的子行程跟著結束。另外開 ``DIE_ON_UNHANDLED_EXCEPTION``：
    子行程當掉時直接結束，不跳出 Windows 的錯誤對話框、等人按掉才結束。
    """
    if sys.platform != "win32":
        _windows_only()
    import ctypes
    from ctypes import wintypes

    global _job_object
    with _job_object_lock:
        if _job_object is not None:
            return _job_object

        class BasicLimit(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BasicLimit), ("IoInfo", ctypes.c_uint64 * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kernel32 = _kernel32()
        job_object = kernel32.CreateJobObjectW(None, None)
        if not job_object:
            raise ctypes.WinError(ctypes.get_last_error())
        info = ExtendedLimit()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        info.BasicLimitInformation.LimitFlags = 0x2000 | 0x0400
        extended_limit_information = 9
        if not kernel32.SetInformationJobObject(job_object, extended_limit_information, ctypes.byref(info),
                                                ctypes.sizeof(info)):
            error = ctypes.get_last_error()
            kernel32.CloseHandle(job_object)
            raise ctypes.WinError(error)
        _job_object = job_object
        return job_object


_EXIT_REASONS = {
    0xC0000017: ("記憶體不夠", ErrorCode.LOCAL_NOT_ENOUGH_MEMORY),
    0xC000012D: ("記憶體與分頁檔都用完了", ErrorCode.LOCAL_NOT_ENOUGH_MEMORY),
    0xC0000005: ("程式存取了不該存取的記憶體", ErrorCode.INTERNAL),
    0xC00000FD: ("堆疊用完了", ErrorCode.INTERNAL),
    0xC0000409: ("程式偵測到錯誤、自己中止", ErrorCode.INTERNAL),
    0xC000013A: ("被 Ctrl+C 結束", ErrorCode.INTERNAL),
    1: ("可能是被其他程式結束（例如工作管理員），或還沒開始就出錯", ErrorCode.INTERNAL),
}


def _ended_without_result(name: str, code: int | None) -> TaskFailedError:
    ended = f"{_the_process(name)}沒有傳回結果就結束了"
    if code is None:
        return TaskFailedError(ErrorCode.INTERNAL, ended)
    unsigned = code & 0xFFFFFFFF if sys.platform == "win32" else code
    reason, error_code = _EXIT_REASONS.get(unsigned, ("", ErrorCode.INTERNAL))
    shown = f"0x{unsigned:08X}" if unsigned >= 0xC0000000 else str(code)
    because = f"：{reason}" if reason else ""
    return TaskFailedError(error_code, f"{ended}（結束代碼 {shown}{because}）")


def _the_process(name: str) -> str:
    before = " " if name[:1].isascii() else ""
    after = " " if name[-1:].isascii() else ""
    return f"跑{before}{name}{after}的行程"


def _child_main(work: Work[Any, Any], job: Any, plan: cpu.ThreadPlan, name: str, connection: Any) -> None:
    # 在主控台按 Ctrl+C 時同一個主控台的行程都收到
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    _end_with_the_server()
    # 伺服器可能是被別的程式用較低的優先順序啟動的
    _set_priority(_NORMAL_PRIORITY_CLASS)
    send = _Sender(connection)
    LOG_FILE.forward(lambda record: send(("log", record)))
    try:
        # 綁核心要在匯入 torch 之前：OpenMP 的執行緒照行程綁的邏輯處理器開
        _pin(plan.processors)
        send(("threads", _use_threads(plan.threads)))
        result = work(job, Child(send))
        send(("result", result))
    except BaseException as error:
        logger.exception(f"{_the_process(name)}出錯")
        from app.core.error_codes import describe

        failure = describe(error)
        send(("error", failure.code.value, failure.detail))
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)


def _end_with_the_server() -> None:
    server = multiprocessing.parent_process()
    if server is None:
        return

    def watch() -> None:
        server.join()
        os._exit(1)

    threading.Thread(target=watch, name="watch-server", daemon=True).start()


_NORMAL_PRIORITY_CLASS = 0x20
_BELOW_NORMAL_PRIORITY_CLASS = 0x4000


def _set_priority(priority_class: int) -> None:
    if sys.platform != "win32":
        return
    import ctypes

    kernel32 = _kernel32()
    if not kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), priority_class):
        logger.warning(f"跑模型的行程改不了優先順序（0x{priority_class:X}）: {ctypes.WinError(ctypes.get_last_error())}")


def _pin(processors: tuple[int, ...] | None) -> None:
    if processors is None or sys.platform != "win32":
        return
    import ctypes

    kernel32 = _kernel32()
    mask = sum(1 << number for number in processors)
    if not kernel32.SetProcessAffinityMask(kernel32.GetCurrentProcess(), mask):
        logger.warning(f"跑模型的行程綁不到邏輯處理器 {list(processors)}: {ctypes.WinError(ctypes.get_last_error())}")


def _use_threads(threads: int) -> int:
    """OpenMP 與 MKL 的環境變數要在匯入 torch 之前設（它們在載入時讀）"""
    os.environ["OMP_NUM_THREADS"] = os.environ["MKL_NUM_THREADS"] = str(threads)
    import torch

    torch.set_num_threads(threads)
    return int(torch.get_num_threads())


class _Sender:
    def __init__(self, connection: Any):
        self._connection = connection
        self._lock = threading.Lock()

    def __call__(self, message: tuple) -> None:
        with self._lock:
            self._connection.send(message)
