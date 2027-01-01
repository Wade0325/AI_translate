import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from app.core.error_codes import ErrorCode, Failure, TaskFailedError, describe
from app.exceptions import TranscriptionCancelledError
from app.provider.base import ProgressAndCancel
from app.transcription.local import cpu, model_process
from tests.support import fake_model_work
from tests.support.processes import is_running, wait_until_gone
from tests.support.waiting import wait_until

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"


@pytest.fixture(autouse=True)
def child_imports_a_fake_torch(tmp_path, monkeypatch) -> Path:
    return fake_model_work.give_children_a_fake_torch(tmp_path / "child_modules", monkeypatch)


@pytest.fixture(autouse=True)
def three_threads(monkeypatch):
    monkeypatch.setattr(cpu, "transcription_plan", lambda: cpu.ThreadPlan(threads=3))


def progress(reports: list | None = None, cancelled=lambda: False) -> ProgressAndCancel:
    heard = reports.append if reports is not None else lambda reported: None
    return ProgressAndCancel(report=heard, cancel_requested=cancelled, transcribed_to=heard)


def test_the_result_and_progress_come_back_in_order():
    reports: list[str | float] = []

    result = model_process.run(
        fake_model_work.report_and_return,
        {"reports": ["轉錄中 0/1 分鐘", 0.5, 42.25, "轉錄中 1/1 分鐘", 60.5],
         "result": {"segments": [{"Start": 0.5, "End": 2.0, "Speaker": 1, "Content": "おはよう。"}]}},
        progress(reports), name="MOSS")

    assert result == {"segments": [{"Start": 0.5, "End": 2.0, "Speaker": 1, "Content": "おはよう。"}]}
    assert reports == ["轉錄中 0/1 分鐘", 0.5, 42.25, "轉錄中 1/1 分鐘", 60.5]


@pytest.mark.parametrize("error, reason, code", [
    (("MemoryError", ""), None, ErrorCode.LOCAL_NOT_ENOUGH_MEMORY),
    (("RuntimeError", "DefaultCPUAllocator: not enough memory: you tried to allocate 1073741824 bytes."), None,
     ErrorCode.LOCAL_NOT_ENOUGH_MEMORY),
    (("LocalNotReady", "moss-transcribe-diarize 套件載入失敗，本機轉錄不能用，請回報問題並附上診斷資訊，或改用 Gemini"),
     "package_load_failed", ErrorCode.LOCAL_PACKAGE_LOAD_FAILED),
    (("ValueError", "音檔過長（120 分鐘），超過 MOSS 單次可處理的上下文"), None, ErrorCode.INTERNAL),
])
def test_an_error_in_the_model_keeps_its_error_code_and_detail(error, reason, code):
    with pytest.raises(TaskFailedError) as caught:
        model_process.run(fake_model_work.raise_error, {"error": error, "reason": reason}, progress(), name="MOSS")

    assert describe(caught.value) == Failure(code, error[1] or "MemoryError")


class TestEndingWithoutAResult:
    def test_the_exit_code_is_given(self):
        with pytest.raises(TaskFailedError) as caught:
            model_process.run(fake_model_work.exit_now, {"code": 3}, progress(), name="MOSS")

        assert describe(caught.value) == Failure(ErrorCode.INTERNAL, "跑 MOSS 的行程沒有傳回結果就結束了（結束代碼 3）")

    def test_the_exit_code_is_given_when_it_ends_while_the_server_handles_a_message(self):
        def report(text: str) -> None:
            assert wait_until_gone(pid_of(text))

        with pytest.raises(TaskFailedError) as caught:
            model_process.run(fake_model_work.report_pid_and_exit, {"code": 3},
                              ProgressAndCancel(report=report, cancel_requested=lambda: False), name="MOSS")

        assert describe(caught.value) == Failure(ErrorCode.INTERNAL, "跑 MOSS 的行程沒有傳回結果就結束了（結束代碼 3）")

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows 的結束代碼")
    def test_windows_running_out_of_memory_is_not_enough_memory(self):
        with pytest.raises(TaskFailedError) as caught:
            model_process.run(fake_model_work.exit_now, {"code": -0x3FFFFFE9}, progress(), name="強制對齊")

        assert describe(caught.value) == Failure(
            ErrorCode.LOCAL_NOT_ENOUGH_MEMORY, "跑強制對齊的行程沒有傳回結果就結束了（結束代碼 0xC0000017：記憶體不夠）")


class TestLog:
    def test_a_line_from_the_model_is_in_the_log_file(self, log_file):
        model_process.run(fake_model_work.log_a_line, {"text": "MOSS 生成 308 tokens"}, progress(), name="MOSS")

        [line] = [line for line in log_file().splitlines() if "MOSS 生成 308 tokens" in line]
        assert " - INFO - [local/fake_model_work.py:" in line

    def test_an_error_in_the_model_is_logged_with_its_traceback(self, log_file):
        with pytest.raises(TaskFailedError):
            model_process.run(fake_model_work.raise_error, {"error": ("ValueError", "音檔過長")}, progress(),
                              name="MOSS")

        text = log_file()
        assert "跑 MOSS 的行程出錯" in text
        assert "Traceback (most recent call last)" in text and "ValueError: 音檔過長" in text


def pid_of(text: str) -> int:
    return int(text.removeprefix("pid "))


def test_cancelling_stops_the_model_at_once_and_leaves_no_process():
    reports: list[str] = []
    cancelled_at: list[float] = []

    def report(text: str) -> None:
        reports.append(text)
        cancelled_at.append(time.monotonic())

    with pytest.raises(TranscriptionCancelledError):
        model_process.run(fake_model_work.report_pid_and_wait, {}, ProgressAndCancel(
            report=report, cancel_requested=lambda: bool(cancelled_at)), name="MOSS")

    assert time.monotonic() - cancelled_at[0] < 5
    assert not is_running(pid_of(reports[0]))


def test_cancelling_a_model_that_keeps_reporting_progress_stops_it_too():
    reports: list[str] = []
    cancelled_at: list[float] = []

    def report(text: str) -> None:
        reports.append(text)
        if not cancelled_at:
            cancelled_at.append(time.monotonic())

    with pytest.raises(TranscriptionCancelledError):
        model_process.run(fake_model_work.report_pid_and_keep_reporting, {}, ProgressAndCancel(
            report=report, cancel_requested=lambda: bool(cancelled_at)), name="強制對齊")

    assert time.monotonic() - cancelled_at[0] < 5
    assert not is_running(pid_of(reports[0]))


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows 的 Ctrl+C 送給同一個主控台的所有行程，沒辦法只送給子行程")
def test_ctrl_c_is_left_to_the_server():
    reports: list[str] = []
    cancelled: list[bool] = []

    def report(text: str) -> None:
        reports.append(text)
        os.kill(pid_of(text), signal.SIGINT)
        threading.Timer(1.0, lambda: cancelled.append(True)).start()

    with pytest.raises(TranscriptionCancelledError):
        model_process.run(fake_model_work.report_pid_and_wait, {}, ProgressAndCancel(
            report=report, cancel_requested=lambda: bool(cancelled)), name="MOSS")


class TestClosingTheApp:
    def test_the_running_model_is_ended_and_its_task_is_interrupted(self):
        processes = model_process.ModelProcesses()
        reports: list[str] = []
        errors: list[BaseException] = []

        def task() -> None:
            try:
                processes.run(fake_model_work.report_pid_and_wait, {}, progress(reports), name="MOSS")
            except BaseException as error:
                errors.append(error)

        thread = threading.Thread(target=task)
        thread.start()
        wait_until(lambda: bool(reports))

        processes.stop_all()
        thread.join(10)

        assert not thread.is_alive()
        assert describe(errors[0]).code == ErrorCode.INTERRUPTED
        assert not is_running(pid_of(reports[0]))

    def test_closing_while_the_server_handles_a_message_is_interrupted_too(self):
        processes = model_process.ModelProcesses()

        def report(text: str) -> None:
            processes.stop_all()
            assert wait_until_gone(pid_of(text))

        with pytest.raises(TaskFailedError) as caught:
            processes.run(fake_model_work.report_pid_and_wait, {},
                          ProgressAndCancel(report=report, cancel_requested=lambda: False), name="MOSS")

        assert describe(caught.value).code == ErrorCode.INTERRUPTED

    def test_no_model_starts_after_closing(self):
        processes = model_process.ModelProcesses()
        processes.stop_all()

        with pytest.raises(TaskFailedError) as caught:
            processes.run(fake_model_work.report_and_return, {"reports": [], "result": None}, progress(), name="強制對齊")

        assert describe(caught.value).code == ErrorCode.INTERRUPTED


APP = textwrap.dedent("""
    import json, sys, threading, time
    sys.path[:0] = sys.argv[1:4]
    from fastapi.testclient import TestClient
    from main import app
    from app.core.error_codes import describe
    from app.provider.base import ProgressAndCancel
    from app.transcription.local import model_process
    from tests.support import fake_model_work

    reports, errors = [], []

    def task():
        try:
            model_process.run(fake_model_work.report_pid_and_wait, {}, ProgressAndCancel(reports.append, lambda: False),
                              name="MOSS")
        except BaseException as error:
            errors.append(error)

    with TestClient(app, base_url="http://127.0.0.1:8000"):
        thread = threading.Thread(target=task)
        thread.start()
        while not reports:
            time.sleep(0.05)
    thread.join(15)
    print(json.dumps({"pid": int(reports[0].removeprefix("pid ")), "task_ended": not thread.is_alive(),
                      "code": str(describe(errors[0]).code) if errors else None}))
""")


def test_closing_the_app_ends_the_model_process(tmp_path, child_imports_a_fake_torch):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "APP_MODE": "standalone", "AIT_DATA_DIR": str(tmp_path / "data")}
    env.pop("DATABASE_URL", None)
    result = subprocess.run([sys.executable, "-c", APP, str(BACKEND), str(ROOT), str(child_imports_a_fake_torch)],
                            cwd=BACKEND, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=180, env=env)

    assert result.returncode == 0, result.stderr
    ended = json.loads([line for line in result.stdout.splitlines() if line.startswith("{")][-1])
    assert (ended["task_ended"], ended["code"]) == (True, "INTERRUPTED")
    assert not is_running(ended["pid"])


SERVER = textwrap.dedent("""
    import sys
    sys.path[:0] = sys.argv[1:4]
    from app.provider.base import ProgressAndCancel
    from app.transcription.local import model_process
    from tests.support import fake_model_work

    def report(text):
        with open(sys.argv[4], "w", encoding="utf-8") as f:
            f.write(text)

    model_process.run(getattr(fake_model_work, sys.argv[5]), {}, ProgressAndCancel(report, lambda: False),
                      name="MOSS")
""")


@pytest.mark.parametrize("work", [
    "report_pid_and_wait",
    pytest.param("report_pid_and_hold_the_gil",
                 marks=pytest.mark.skipif(sys.platform != "win32", reason="Job Object 只在 Windows")),
])
def test_when_the_server_is_killed_the_model_process_ends_too(tmp_path, child_imports_a_fake_torch, work):
    pid_file = tmp_path / "pid.txt"
    server = subprocess.Popen([sys.executable, "-c", SERVER, str(BACKEND), str(ROOT),
                               str(child_imports_a_fake_torch), str(pid_file), work])
    try:
        deadline = time.monotonic() + 60
        while not (pid_file.exists() and pid_file.read_text(encoding="utf-8")):
            assert time.monotonic() < deadline and server.poll() is None, "跑模型的行程沒有起來"
            time.sleep(0.05)
        pid = pid_of(pid_file.read_text(encoding="utf-8"))
        assert is_running(pid)

        server.kill()
        server.wait()

        assert wait_until_gone(pid), "伺服器被結束之後，跑模型的行程還在"
    finally:
        server.kill()
        if pid_file.exists() and pid_file.read_text(encoding="utf-8"):
            leftover = pid_of(pid_file.read_text(encoding="utf-8"))
            if is_running(leftover):
                os.kill(leftover, signal.SIGTERM)


class TestRecordingEachProcess:
    def test_a_finished_process_is_recorded_with_the_threads_it_really_used(self):
        processes = model_process.ModelProcesses()

        with processes.recording() as recorded:
            processes.run(fake_model_work.allocate, {"mb": 1, "seconds": 0.5}, progress(), name="MOSS")

        [moss] = recorded
        assert (moss["name"], moss["threads"], moss["succeeded"]) == ("MOSS", 3, True)
        assert moss["seconds"] >= 0.5

    def test_a_failed_process_is_recorded_too(self):
        processes = model_process.ModelProcesses()

        with processes.recording() as recorded, pytest.raises(TaskFailedError):
            processes.run(fake_model_work.raise_error, {"error": ("MemoryError", "")}, progress(), name="強制對齊")

        assert [(process["name"], process["succeeded"]) for process in recorded] == [("強制對齊", False)]

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows 的記憶體計數")
    def test_the_memory_peaks_of_the_process_are_recorded(self):
        processes = model_process.ModelProcesses()

        with processes.recording() as recorded:
            processes.run(fake_model_work.allocate, {"mb": 300, "seconds": 1.0}, progress(), name="MOSS")

        [moss] = recorded
        assert moss["peak_private_working_set_gb"] >= 0.29
        assert moss["peak_working_set_gb"] >= moss["peak_private_working_set_gb"]
        assert moss["peak_commit_gb"] >= 0.29

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows 的記憶體計數")
    def test_an_older_windows_without_the_private_working_set_leaves_it_empty(self, monkeypatch):
        monkeypatch.setattr(model_process, "_private_working_set", lambda handle: None)
        processes = model_process.ModelProcesses()

        with processes.recording() as recorded:
            processes.run(fake_model_work.allocate, {"mb": 1, "seconds": 0.5}, progress(), name="MOSS")

        [moss] = recorded
        assert moss["peak_private_working_set_gb"] is None
        assert moss["peak_working_set_gb"] > 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 的優先順序")
def test_the_priority_is_lowered_only_after_the_model_is_loaded():
    assert model_process.run(fake_model_work.priority_around_loading, {}, progress(), name="MOSS") == {
        "before": "NORMAL", "after": "BELOW_NORMAL"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 的綁核心")
class TestPinning:
    def test_the_model_is_pinned_to_the_planned_processors(self, monkeypatch):
        monkeypatch.setattr(cpu, "transcription_plan", lambda: cpu.ThreadPlan(threads=1, processors=(0,)))

        assert model_process.run(fake_model_work.affinity, {}, progress(), name="MOSS") == [0]

    def test_without_a_plan_to_pin_the_model_may_use_every_processor(self):
        assert len(model_process.run(fake_model_work.affinity, {}, progress(), name="MOSS")) == os.cpu_count()


def test_a_result_sent_while_the_server_handles_a_message_still_arrives():
    def report(text: str) -> None:
        assert wait_until_gone(pid_of(text))

    assert model_process.run(fake_model_work.report_pid_and_return, {"result": {"segments": 7}},
                             ProgressAndCancel(report=report, cancel_requested=lambda: False),
                             name="MOSS") == {"segments": 7}


def test_the_model_runs_with_the_planned_number_of_threads():
    assert model_process.run(fake_model_work.threads, {}, progress(), name="MOSS") == {
        "torch": 3, "OMP_NUM_THREADS": "3", "MKL_NUM_THREADS": "3"}
