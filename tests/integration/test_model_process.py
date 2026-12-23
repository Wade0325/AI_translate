"""用 CPU 時，模型在獨立的行程裡跑（#408、#402 Q9）：真的起子行程，子行程裡跑 tests/support/fake_model_work.py 的
假工作（不碰 torch），看進度與結果怎麼傳回、取消與失敗怎麼收、行程有沒有留下。

子行程拿到的 ``sys.path`` 和這個行程相同（multiprocessing 的 spawn），最前面放一個假的 ``torch`` 模組：子行程設定
執行緒數時匯入的是它，CI 沒有裝 torch 也跑得了，也看得到設成幾條。真的 MOSS 與強制對齊在子行程裡跑，由實機驗收。
"""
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
    """子行程匯入假的 torch（tests/support/fake_model_work.py）；回傳放它的資料夾。"""
    return fake_model_work.give_children_a_fake_torch(tmp_path / "child_modules", monkeypatch)


@pytest.fixture(autouse=True)
def three_threads(monkeypatch):
    """執行緒的規則換成固定的 3 條：測試不看跑測試那台電腦的 CPU（規則本身在 tests/unit/test_cpu_threads.py）。"""
    monkeypatch.setattr(cpu, "transcription_plan", lambda: cpu.ThreadPlan(threads=3))


def progress(reports: list | None = None, cancelled=lambda: False) -> ProgressAndCancel:
    return ProgressAndCancel(report=(reports.append if reports is not None else lambda text: None),
                             cancel_requested=cancelled)


def test_the_result_and_progress_come_back_in_order():
    reports: list[str] = []

    result = model_process.run(
        fake_model_work.report_and_return,
        {"reports": ["本機模型：MOSS 轉錄中 0/1 分鐘...", "本機模型：MOSS 轉錄中 1/1 分鐘..."],
         "result": {"segments": [{"Start": 0.5, "End": 2.0, "Speaker": 1, "Content": "おはよう。"}]}},
        progress(reports), name="MOSS")

    assert result == {"segments": [{"Start": 0.5, "End": 2.0, "Speaker": 1, "Content": "おはよう。"}]}
    assert reports == ["本機模型：MOSS 轉錄中 0/1 分鐘...", "本機模型：MOSS 轉錄中 1/1 分鐘..."]


@pytest.mark.parametrize("error, reason, code", [
    (("MemoryError", ""), None, ErrorCode.LOCAL_NOT_ENOUGH_MEMORY),
    (("RuntimeError", "DefaultCPUAllocator: not enough memory: you tried to allocate 1073741824 bytes."), None,
     ErrorCode.LOCAL_NOT_ENOUGH_MEMORY),
    (("LocalNotReady", "moss-transcribe-diarize 套件載入失敗，本機轉錄不能用，請回報問題並附上診斷資訊，或改用 Gemini"),
     "package_load_failed", ErrorCode.LOCAL_PACKAGE_LOAD_FAILED),
    (("ValueError", "音檔過長（120 分鐘），超過 MOSS 單次可處理的上下文"), None, ErrorCode.INTERNAL),
])
def test_an_error_in_the_model_keeps_its_error_code_and_detail(error, reason, code):
    # 和在伺服器的行程裡跑時一樣：分段轉錄用 describe 讀出錯誤碼與細節，畫面照錯誤碼說原因與下一步
    with pytest.raises(TaskFailedError) as caught:
        model_process.run(fake_model_work.raise_error, {"error": error, "reason": reason}, progress(), name="MOSS")

    assert describe(caught.value) == Failure(code, error[1] or "MemoryError")


class TestEndingWithoutAResult:
    """子行程沒有傳回結果就結束（被系統或別的程式結束、當掉）：任務失敗，寫出結束代碼與看得懂的原因，不會卡住。"""

    def test_the_exit_code_is_given(self):
        with pytest.raises(TaskFailedError) as caught:
            model_process.run(fake_model_work.exit_now, {"code": 3}, progress(), name="MOSS")

        assert describe(caught.value) == Failure(ErrorCode.INTERNAL, "跑 MOSS 的行程沒有傳回結果就結束了（結束代碼 3）")

    def test_the_exit_code_is_given_when_it_ends_while_the_server_handles_a_message(self):
        # 伺服器在處理進度（或寫 log、看取消、量記憶體）時子行程結束、管線裡已經沒有訊息：Windows 上下一次 poll() 一進去
        # 就拋 BrokenPipeError，不像在 poll() 等待時結束那樣走到 recv() 的 EOFError。伺服器等子行程真的不在了才從
        # report 返回，每次都走到這條路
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

        # 0xC0000017 是 STATUS_NO_MEMORY
        assert describe(caught.value) == Failure(
            ErrorCode.LOCAL_NOT_ENOUGH_MEMORY, "跑強制對齊的行程沒有傳回結果就結束了（結束代碼 0xC0000017：記憶體不夠）")


class TestLog:
    """子行程的 log 寫進 app 的日誌檔：使用者回報問題時附的是它。"""

    def test_a_line_from_the_model_is_in_the_log_file(self, log_file):
        model_process.run(fake_model_work.log_a_line, {"text": "MOSS 生成 308 tokens"}, progress(), name="MOSS")

        [line] = [line for line in log_file().splitlines() if "MOSS 生成 308 tokens" in line]
        # 和伺服器自己寫的 log 同一種格式：時間、等級、模組與行號
        assert " - INFO - [local/fake_model_work.py:" in line

    def test_an_error_in_the_model_is_logged_with_its_traceback(self, log_file):
        with pytest.raises(TaskFailedError):
            model_process.run(fake_model_work.raise_error, {"error": ("ValueError", "音檔過長")}, progress(),
                              name="MOSS")

        text = log_file()
        assert "跑 MOSS 的行程出錯" in text
        assert "Traceback (most recent call last)" in text and "ValueError: 音檔過長" in text


def pid_of(text: str) -> int:
    """fake_model_work.report_pid_and_wait 回報的「pid 1234」。"""
    return int(text.removeprefix("pid "))


def test_cancelling_stops_the_model_at_once_and_leaves_no_process():
    reports: list[str] = []
    cancelled_at: list[float] = []

    def report(text: str) -> None:
        reports.append(text)
        cancelled_at.append(time.monotonic())  # 子行程一開始工作就按取消

    with pytest.raises(TranscriptionCancelledError):
        model_process.run(fake_model_work.report_pid_and_wait, {}, ProgressAndCancel(
            report=report, cancel_requested=lambda: bool(cancelled_at)), name="MOSS")

    # 不必等模型讀完整段錄音：工作還卡在呼叫裡就停了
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
    # 在主控台按 Ctrl+C 時伺服器也收到，由它收尾（app 關閉時記成中斷）；子行程不自己出錯結束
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
    """app 關閉時（lifespan 的收尾呼叫 stop_all）：正在跑的模型行程被結束，等著它的任務記成中斷，之後不再起新的。
    用自己的 ModelProcesses，不動伺服器共用的那一個。"""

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
        # app 關閉時伺服器剛好在處理子行程的訊息：被結束的子行程已經不在、管線裡也沒有訊息了，照樣記成中斷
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
"""以免安裝模式跑真的 lifespan：app 開著時起一個模型行程，再關掉 app。參數同 SERVER 的前三個。"""


def test_closing_the_app_ends_the_model_process(tmp_path, child_imports_a_fake_torch):
    # 不然 Python 結束前會等轉錄的執行緒，執行緒又等模型跑完：關掉 app 要等轉錄做完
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
"""像伺服器一樣跑模型的行程：參數是 backend、repo 根目錄、放假 torch 的資料夾、寫下子行程 pid 的檔案與子行程裡跑的
假工作（fake_model_work 裡的名稱）。"""


@pytest.mark.parametrize("work", [
    "report_pid_and_wait",
    # 子行程卡在不放開 GIL 的呼叫裡：它自己的執行緒都動不了，要靠作業系統把它結束（Windows 的 Job Object）
    pytest.param("report_pid_and_hold_the_gil",
                 marks=pytest.mark.skipif(sys.platform != "win32", reason="Job Object 只在 Windows")),
])
def test_when_the_server_is_killed_the_model_process_ends_too(tmp_path, child_imports_a_fake_torch, work):
    # 開發時直接 python -m uvicorn 起的伺服器沒有啟動器的 Job Object，被結束時子行程也不能留下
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
            if is_running(leftover):  # 沒收掉時不讓它在背景一直跑
                os.kill(leftover, signal.SIGTERM)


class TestRecordingEachProcess:
    """評測的 manifest 記每個行程（#408）：名稱、花的時間、子行程裡 torch 實際開的執行緒數與記憶體峰值。"""

    def test_a_finished_process_is_recorded_with_the_threads_it_really_used(self):
        processes = model_process.ModelProcesses()

        with processes.recording() as recorded:
            processes.run(fake_model_work.allocate, {"mb": 1, "seconds": 0.5}, progress(), name="MOSS")

        [moss] = recorded
        # 執行緒數是子行程裡讀到的（假 torch 照規則設成 3），不是規則算出的：兩者不一致時才看得出來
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
        # 私人工作集（工作管理員那一欄，#404 的門檻照它算）每 0.2 秒取樣；工作集另外含映射進來的檔案，作業系統記的
        # 峰值不會比它小；認可大小是行程要過的記憶體
        assert moss["peak_private_working_set_gb"] >= 0.29
        assert moss["peak_working_set_gb"] >= moss["peak_private_working_set_gb"]
        assert moss["peak_commit_gb"] >= 0.29

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows 的記憶體計數")
    def test_an_older_windows_without_the_private_working_set_leaves_it_empty(self, monkeypatch):
        # 較舊的 Windows 可能沒有 PROCESS_MEMORY_COUNTERS_EX2：那一欄留空，轉錄照樣完成
        monkeypatch.setattr(model_process, "_private_working_set", lambda handle: None)
        processes = model_process.ModelProcesses()

        with processes.recording() as recorded:
            processes.run(fake_model_work.allocate, {"mb": 1, "seconds": 0.5}, progress(), name="MOSS")

        [moss] = recorded
        assert moss["peak_private_working_set_gb"] is None
        assert moss["peak_working_set_gb"] > 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 的優先順序")
def test_the_priority_is_lowered_only_after_the_model_is_loaded():
    # #404：一開始就調低、又有別的程式佔著效能核心時，光是 import 就卡 8～16 分鐘；載入完才調低就沒有這個問題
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
    # 子行程送出結果就結束，伺服器那時還在處理前一則進度：管線裡的結果照樣收得到（子行程已經不在也一樣）
    def report(text: str) -> None:
        assert wait_until_gone(pid_of(text))

    assert model_process.run(fake_model_work.report_pid_and_return, {"result": {"segments": 7}},
                             ProgressAndCancel(report=report, cancel_requested=lambda: False),
                             name="MOSS") == {"segments": 7}


def test_the_model_runs_with_the_planned_number_of_threads():
    # 伺服器的行程裡 Silero 把 torch 設成 1 條、評測工具是 torch 的預設（#406）：子行程明確設成規則算出的數字
    assert model_process.run(fake_model_work.threads, {}, progress(), name="MOSS") == {
        "torch": 3, "OMP_NUM_THREADS": "3", "MKL_NUM_THREADS": "3"}
