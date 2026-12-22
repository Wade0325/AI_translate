"""用 CPU 時，MOSS 與強制對齊各自在獨立的行程裡跑，跑完就結束（#408、#402 Q9）。

在伺服器的行程裡用 CPU 跑模型有三個問題：模型用過的記憶體沒有全部還回去，下一個模型疊上去；按取消要等模型讀完
整段錄音（prefill）才停；調低優先順序會連伺服器一起調低。所以每個模型各起一個行程（:func:`run`），跑完就結束：

- 進度與結果經管線傳回伺服器的行程。
- 子行程用 ``multiprocessing`` 的 spawn 起：免安裝版隨包的 Python 有 ``python311._pth``，工作目錄與 ``PYTHONPATH``
  都不在 ``sys.path`` 上，``python -m app.…`` 找不到 ``app``；spawn 把伺服器的 ``sys.path`` 交給子行程。
"""

from __future__ import annotations

import contextlib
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
"""在子行程裡執行的工作：``work(job, child)``。spawn 用名稱找它，所以要是模組最上層的函式。"""


class Child:
    """子行程裡給工作用的：回報進度，以及模型載入完了。"""

    def __init__(self, send: Callable[[tuple], None]):
        self._send = send
        self.progress = ProgressAndCancel(report=self._report, cancel_requested=lambda: False)
        """工作的進度與取消：進度傳回伺服器；取消由伺服器直接結束這個行程，這裡一律是沒有取消。"""

    def _report(self, text: str) -> None:
        self._send(("progress", text))

    def loaded(self) -> None:
        """模型載入完、開始轉錄之前呼叫：這個行程的優先順序調成「低於標準」，使用者在用電腦時前景的程式先用 CPU
        （#402 Q8）。載入完才調：#404 量到一開始就調低、又有別的程式佔著效能核心時，光是 import 就卡 8～16 分鐘。"""
        _set_priority(_BELOW_NORMAL_PRIORITY_CLASS)


class ModelProcesses:
    """這個行程起的、還在跑的模型行程：:meth:`run` 起一個，app 關閉時 :meth:`stop_all` 全部結束。伺服器的行程共用
    一個（模組的 :func:`run` 與 :func:`stop_all`）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._live: set[Any] = set()
        self._stopped = False
        self._recorders: list[list[dict]] = []

    @contextlib.contextmanager
    def recording(self) -> Iterator[list[dict]]:
        """這段期間結束的每個模型行程記一筆（:class:`_Watch` 的 :meth:`~_Watch.finish`），照結束的順序：評測的
        manifest 記它（#408）。"""
        recorded: list[dict] = []
        with self._lock:
            self._recorders.append(recorded)
        try:
            yield recorded
        finally:
            with self._lock:
                self._recorders.remove(recorded)

    def run(self, work: Work[J, R], job: J, progress: ProgressAndCancel, *, name: str) -> R:
        """在新的行程裡執行 ``work(job, child)``，回傳它的結果；它的進度照順序交給 ``progress``。``name`` 是 log 與
        錯誤訊息裡的名稱，例如「MOSS」。

        使用者取消時結束子行程、拋 :class:`TranscriptionCancelledError`；子行程出錯時拋 :class:`TaskFailedError`，
        錯誤碼與細節照子行程裡的例外；app 關閉時拋錯誤碼是 ``INTERRUPTED`` 的 :class:`TaskFailedError`。不管怎麼
        結束，返回之前子行程都已經結束。
        """
        # 執行緒數在這裡算好交給子行程：轉錄環境記的是同一個函式算出的數字（#402 Q8）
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
            _put_in_the_job(process.pid)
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
        """收子行程的訊息，直到結果、錯誤或子行程結束；其間照時間看取消、量記憶體。"""
        next_check = time.monotonic()
        while True:
            # 子行程一直傳訊息時也照時間看取消
            if time.monotonic() >= next_check:
                next_check = time.monotonic() + CANCEL_CHECK_SECONDS
                watch.sample()
                if progress.cancel_requested():
                    # 直接結束行程：不必等模型讀完整段錄音（prefill）
                    process.kill()
                    process.join()
                    raise TranscriptionCancelledError()
            try:
                if not receiver.poll(CANCEL_CHECK_SECONDS):
                    continue
                message = receiver.recv()
            except (EOFError, BrokenPipeError):
                # 管線斷了、沒有結果：子行程已經結束。在 poll() 等待時結束的，recv() 拋 EOFError；Windows 上在伺服器沒有
                # 等管線時（處理訊息、看取消、量記憶體）結束、管線裡也沒有訊息了，poll() 一進去就拋 BrokenPipeError
                # （PeekNamedPipe）。管線裡還有訊息時 poll() 照樣回 True，已經送到的結果照樣收得到
                process.join()
                if self._stopped:
                    raise _interrupted(name) from None
                raise _ended_without_result(name, process.exitcode) from None
            if message[0] == "progress":
                progress.report(message[1])
            elif message[0] == "threads":
                watch.threads = message[1]
            elif message[0] == "log":
                # 子行程的 log 已經印在主控台（它自己的 stdout），這裡只寫進日誌檔
                LOG_FILE.handle(logging.makeLogRecord(message[1]))
            elif message[0] == "result":
                return message[1]
            elif message[0] == "error":
                # 子行程已經照原本的例外歸類（describe），錯誤碼與細節原樣交給分段轉錄
                raise TaskFailedError(ErrorCode(message[1]), message[2])

    def stop_all(self) -> None:
        """結束正在跑的模型行程，之後不再起新的：等著它們的任務拋 ``INTERRUPTED``，很快結束，app 的行程才關得掉
        （不然 Python 結束前會等轉錄的執行緒，執行緒又等著模型跑完）。"""
        with self._lock:
            self._stopped = True
            live = list(self._live)
        for process in live:
            process.kill()


_processes = ModelProcesses()


def recording() -> contextlib.AbstractContextManager[list[dict]]:
    """這段期間伺服器的行程起的模型行程，每個結束時記一筆（見 :meth:`ModelProcesses.recording`）。"""
    return _processes.recording()


def run(work: Work[J, R], job: J, progress: ProgressAndCancel, *, name: str) -> R:
    """在新的行程裡執行 ``work(job, child)``（見 :meth:`ModelProcesses.run`）。"""
    return _processes.run(work, job, progress, name=name)


def stop_all() -> None:
    """app 關閉時呼叫：結束這個行程起的模型行程，之後不再起新的（見 :meth:`ModelProcesses.stop_all`）。"""
    _processes.stop_all()


def _interrupted(name: str) -> TaskFailedError:
    return TaskFailedError(ErrorCode.INTERRUPTED, f"應用程式正在關閉，{_the_process(name)}結束了")


GIB = 2 ** 30


class _Watch:
    """伺服器這邊記一個模型行程：花的時間、子行程回報的執行緒數，以及記憶體峰值（Windows）。

    - 私人工作集（工作管理員「記憶體（私人工作集）」那一欄，只有這個行程用的實體記憶體）：作業系統不記它的峰值，每
      :data:`CANCEL_CHECK_SECONDS` 秒取樣一次。#404 的記憶體門檻照它算。
    - 工作集：作業系統記的確切峰值，含映射進來的模型檔，比私人工作集多。
    - 認可大小：作業系統記的確切峰值，行程要過的記憶體（實體記憶體加分頁檔都算），含 import torch 時認可、沒有真的用到的。

    行程結束後只要 handle 還開著，作業系統記的峰值照樣讀得到。讀不到的（Windows 以外、較舊的 Windows 沒有私人工作集）是
    None，不讓轉錄失敗。
    """

    def __init__(self, name: str, pid: int):
        self.name = name
        self.threads: int | None = None
        """子行程裡 torch 實際開的執行緒數；子行程還沒回報時是 None。"""
        self._started = time.monotonic()
        self._handle = _open_for_query(pid)
        self._peak_private: int | None = None

    def sample(self) -> None:
        """取樣一次私人工作集。"""
        if self._handle is None:
            return
        try:
            private = _private_working_set(self._handle)
        except OSError:
            private = None
        if private is not None and (self._peak_private is None or private > self._peak_private):
            self._peak_private = private

    def finish(self, succeeded: bool) -> dict:
        """子行程結束之後呼叫一次：讀作業系統記的峰值、關掉 handle、寫一行 log，回傳記下的一筆。"""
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


def _kernel32() -> Any:
    if sys.platform != "win32":
        _windows_only()
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    kernel32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
    return kernel32


def _open_for_query(pid: int) -> int | None:
    """Windows：可以讀子行程記憶體計數的 handle；Windows 以外或開不了時是 None。"""
    if sys.platform != "win32":
        return None
    handle = _kernel32().OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    return handle or None


def _close(handle: int) -> None:
    _kernel32().CloseHandle(handle)


def _memory_counters_type() -> Any:
    """``PROCESS_MEMORY_COUNTERS_EX2``：前面是 ``PROCESS_MEMORY_COUNTERS``，接著 PrivateUsage、PrivateWorkingSetSize、
    SharedCommitUsage。"""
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
    """讀 ``size`` bytes 的記憶體計數；讀不到時拋 OSError。"""
    if sys.platform != "win32":
        _windows_only()
    import ctypes

    counters = _memory_counters_type()()
    counters.cb = size
    if not _kernel32().K32GetProcessMemoryInfo(handle, ctypes.byref(counters), size):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters


def _private_working_set(handle: int) -> int | None:
    """現在的私人工作集（bytes）；這版 Windows 沒有（不認得 ``PROCESS_MEMORY_COUNTERS_EX2``）時是 None。"""
    import ctypes

    try:
        counters = _counters(handle, ctypes.sizeof(_memory_counters_type()))
    except OSError:
        return None
    return counters.PrivateWorkingSetSize or None


def _peaks(handle: int) -> tuple[int, int]:
    """作業系統記的工作集峰值與認可大小峰值（bytes）：``PROCESS_MEMORY_COUNTERS``（兩個 DWORD 加八個 SIZE_T）就有，
    每一版 Windows 都讀得到。"""
    import ctypes

    counters = _counters(handle, 2 * 4 + 8 * ctypes.sizeof(ctypes.c_size_t))
    return counters.PeakWorkingSetSize, counters.PeakPagefileUsage


_job: int | None = None
_job_lock = threading.Lock()


def _put_in_the_job(pid: int) -> None:
    """Windows：把子行程放進這個行程的 Job Object。伺服器的行程不管怎麼結束（包括被直接結束），Windows 都關掉
    這個 job 的 handle，裡面的子行程跟著結束（Kill-on-close）；子行程卡在不放開 GIL 的呼叫裡、自己看著伺服器的
    執行緒動不了時，也收得掉。放不進去時（例如伺服器所在的 job 不准再套一層）寫 log，照樣跑：子行程自己看著伺服器。"""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        job = _kill_on_close_job(kernel32)
        process = kernel32.OpenProcess(0x0100 | 0x0001, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not kernel32.AssignProcessToJobObject(job, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel32.CloseHandle(process)
    except OSError as error:
        logger.warning(f"跑模型的行程放不進 Job Object，伺服器被直接結束時靠它自己看著伺服器結束: {error}")


def _kill_on_close_job(kernel32: Any) -> int:
    """這個行程的 Kill-on-close Job Object，第一次用時建立。handle 不關：伺服器的行程結束時 Windows 關掉它，裡面的
    子行程跟著結束。另外開 ``DIE_ON_UNHANDLED_EXCEPTION``：子行程當掉時直接結束，不跳出 Windows 的錯誤對話框、等人
    按掉才結束（那樣伺服器會一直等）。"""
    if sys.platform != "win32":
        _windows_only()
    import ctypes
    from ctypes import wintypes

    global _job
    with _job_lock:
        if _job is not None:
            return _job

        class BasicLimit(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BasicLimit), ("IoInfo", ctypes.c_uint64 * 6),  # IO_COUNTERS
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        info = ExtendedLimit()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        info.BasicLimitInformation.LimitFlags = 0x2000 | 0x0400
        extended_limit_information = 9  # JobObjectExtendedLimitInformation
        if not kernel32.SetInformationJobObject(job, extended_limit_information, ctypes.byref(info),
                                                ctypes.sizeof(info)):
            error = ctypes.get_last_error()
            kernel32.CloseHandle(job)
            raise ctypes.WinError(error)
        _job = job
        return job


_EXIT_REASONS = {
    0xC0000017: ("記憶體不夠", ErrorCode.LOCAL_NOT_ENOUGH_MEMORY),             # STATUS_NO_MEMORY
    0xC000012D: ("記憶體與分頁檔都用完了", ErrorCode.LOCAL_NOT_ENOUGH_MEMORY),   # STATUS_COMMITMENT_LIMIT
    0xC0000005: ("程式存取了不該存取的記憶體", ErrorCode.INTERNAL),             # STATUS_ACCESS_VIOLATION
    0xC00000FD: ("堆疊用完了", ErrorCode.INTERNAL),                            # STATUS_STACK_OVERFLOW
    0xC0000409: ("程式偵測到錯誤、自己中止", ErrorCode.INTERNAL),               # STATUS_STACK_BUFFER_OVERRUN
    0xC000013A: ("被 Ctrl+C 結束", ErrorCode.INTERNAL),                        # STATUS_CONTROL_C_EXIT
    1: ("可能是被其他程式結束（例如工作管理員），或還沒開始就出錯", ErrorCode.INTERNAL),
}
"""Windows 的結束代碼 → 看得懂的原因與錯誤碼。記憶體不夠時 Windows 不會直接結束行程（沒有 Linux 那種 OOM killer），
PyTorch 配置不到記憶體會丟例外、照例外歸類；這裡是例外都來不及丟的情況。"""


def _ended_without_result(name: str, code: int | None) -> TaskFailedError:
    """子行程沒有傳回結果就結束了：結束代碼與原因寫進細節。Windows 的 NTSTATUS（0xC0000000 以上）寫成十六進位。"""
    ended = f"{_the_process(name)}沒有傳回結果就結束了"
    if code is None:
        return TaskFailedError(ErrorCode.INTERNAL, ended)
    unsigned = code & 0xFFFFFFFF if sys.platform == "win32" else code
    reason, error_code = _EXIT_REASONS.get(unsigned, ("", ErrorCode.INTERNAL))
    shown = f"0x{unsigned:08X}" if unsigned >= 0xC0000000 else str(code)
    because = f"：{reason}" if reason else ""
    return TaskFailedError(error_code, f"{ended}（結束代碼 {shown}{because}）")


def _the_process(name: str) -> str:
    """「跑 MOSS 的行程」「跑強制對齊的行程」：中文和英文之間空一格。"""
    before = " " if name[:1].isascii() else ""
    after = " " if name[-1:].isascii() else ""
    return f"跑{before}{name}{after}的行程"


def _child_main(work: Work[Any, Any], job: Any, plan: cpu.ThreadPlan, name: str, connection: Any) -> None:
    """子行程的進入點：照 ``plan`` 設定執行緒，執行工作，把結果傳回去。"""
    # 在主控台按 Ctrl+C 時同一個主控台的行程都收到：由伺服器收尾（app 關閉時結束這個行程、任務記成中斷）
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    _end_with_the_server()
    # 用標準的優先順序 import 與載入模型（伺服器可能是被別的程式用較低的優先順序啟動的），載入完才調低（Child.loaded）
    _set_priority(_NORMAL_PRIORITY_CLASS)
    send = _Sender(connection)
    # app 的 log 照樣印在這個行程的主控台，另外傳回伺服器寫進日誌檔
    LOG_FILE.forward(lambda record: send(("log", record)))
    try:
        # 綁核心要在匯入 torch 之前：OpenMP 的執行緒照行程綁的邏輯處理器開
        _pin(plan.processors)
        # 評測的 manifest 記的是 torch 實際開的執行緒數，和規則算出的不一致時才看得出來
        send(("threads", _use_threads(plan.threads)))
        result = work(job, Child(send))
        send(("result", result))
    except BaseException as error:
        logger.exception(f"{_the_process(name)}出錯")
        # 例外本身不一定 pickle 得回去（例如 LocalNotReady），在這裡照它歸類，錯誤碼與細節和在伺服器的行程裡跑時相同
        from app.core.error_codes import describe

        failure = describe(error)
        send(("error", failure.code.value, failure.detail))
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        # 不等直譯器收尾（torch 與模型的記憶體由作業系統收回），伺服器才能立刻起下一個行程
        os._exit(0)


def _end_with_the_server() -> None:
    """伺服器的行程一結束（包括被直接結束），這個行程就跟著結束：另一條執行緒等著伺服器的行程（multiprocessing 交給
    子行程的 handle），等到就 ``os._exit``。開發時直接 ``python -m uvicorn`` 起的伺服器沒有啟動器的 Job Object，靠這個。"""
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
    """Windows：這個行程的優先順序類別（``SetPriorityClass``）。改不了時寫 log，照樣跑。"""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetPriorityClass.restype = wintypes.BOOL
    if not kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), priority_class):
        logger.warning(f"跑模型的行程改不了優先順序（0x{priority_class:X}）: {ctypes.WinError(ctypes.get_last_error())}")


def _pin(processors: tuple[int, ...] | None) -> None:
    """Windows：這個行程綁在 ``processors`` 這些邏輯處理器上（``SetProcessAffinityMask``，#404 量的就是這樣綁）；
    None 是不綁。綁不了時寫 log，照樣跑：只是可能比較慢。"""
    if processors is None or sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    kernel32.SetProcessAffinityMask.restype = wintypes.BOOL
    mask = sum(1 << number for number in processors)
    if not kernel32.SetProcessAffinityMask(kernel32.GetCurrentProcess(), mask):
        logger.warning(f"跑模型的行程綁不到邏輯處理器 {list(processors)}: {ctypes.WinError(ctypes.get_last_error())}")


def _use_threads(threads: int) -> int:
    """PyTorch 開 ``threads`` 條執行緒，回傳 torch 實際開的條數。OpenMP 與 MKL 的環境變數要在匯入 torch 之前設（它們
    在載入時讀），torch 的 ``set_num_threads`` 在匯入之後。"""
    os.environ["OMP_NUM_THREADS"] = os.environ["MKL_NUM_THREADS"] = str(threads)
    import torch

    torch.set_num_threads(threads)
    return int(torch.get_num_threads())


class _Sender:
    """子行程往伺服器傳訊息；同一條管線一次只讓一個執行緒寫（進度與 log 可能來自不同的執行緒）。"""

    def __init__(self, connection: Any):
        self._connection = connection
        self._lock = threading.Lock()

    def __call__(self, message: tuple) -> None:
        with self._lock:
            self._connection.send(message)
