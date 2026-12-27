"""其他平台裝了 Mono（mcs 與 mono）時也會跑，用 -langversion:5 擋下內建 csc 不支援的語法"""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pytest

from tools.portable import start

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER_SOURCE = ROOT / "tools" / "launcher.cs"
STUB_SOURCE = ROOT / "tests" / "fixtures" / "launcher_stub.cs"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
WINDOWS = sys.platform == "win32"

USER = "王小明"
TODAY_LOG = f"launcher-{date.today().isoformat()}.log"

windows_only = pytest.mark.skipif(not WINDOWS, reason="要 Windows：具名 mutex 與 32 位元的結束代碼")


def _compile(source: Path, out: Path, library: bool = False) -> None:
    if WINDOWS:
        cmd = [str(CSC), "/nologo", "/optimize", f"/out:{out}", str(source)]
    else:
        cmd = ["mcs", "-langversion:5", f"-out:{out}", str(source)]
    if library:
        cmd.insert(1, "/target:library" if WINDOWS else "-target:library")
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stdout + result.stderr


def _has_compiler() -> bool:
    if WINDOWS:
        return CSC.is_file()
    return shutil.which("mcs") is not None and shutil.which("mono") is not None


pytestmark = pytest.mark.skipif(not _has_compiler(), reason="沒有 C# 編譯器（Windows 內建 csc，或 Mono）")


@pytest.fixture(scope="module")
def binaries(tmp_path_factory) -> tuple[Path, Path]:
    folder = tmp_path_factory.mktemp("launcher-bin")
    launcher, stub = folder / "Mimiji.exe", folder / "stub.exe"
    _compile(LAUNCHER_SOURCE, launcher)
    _compile(STUB_SOURCE, stub)
    return launcher, stub


@dataclass
class Result:
    returncode: int
    output: str
    log: str


@dataclass
class App:
    root: Path
    home: Path
    extra_env: dict[str, str] = field(default_factory=dict)

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def system(self) -> Path:
        return self.root.parent / "System32"

    @property
    def sentinel(self) -> Path:
        return self.root / "runtime" / ".provisioned"

    @property
    def downloads(self) -> Path:
        return self.root / "runtime" / "downloads"

    @property
    def uv_cache(self) -> Path:
        return self.root / "runtime" / "uv-cache"

    def env(self, server: str, uv_exit: int, timeout: int, prefetch_exit: int = 0) -> dict[str, str]:
        env = {**os.environ,
               "USERPROFILE": str(self.home), "USERNAME": USER,
               "AIT_LAUNCHER_NO_BROWSER": "1", "AIT_LAUNCHER_HEALTH_TIMEOUT": str(timeout),
               "LAUNCHER_STUB_SERVER": server, "LAUNCHER_STUB_UV_EXIT": str(uv_exit),
               "LAUNCHER_STUB_PREFETCH_EXIT": str(prefetch_exit),
               "AIT_LAUNCHER_SYSTEM_DIR": str(self.system), **self.extra_env}
        return env

    def cmd(self) -> list[str]:
        exe = str(self.root / "Mimiji.exe")
        return [exe] if WINDOWS else ["mono", exe]

    def start(self, server: str = "serve", uv_exit: int = 0, timeout: int = 30,
              name: str = "first", prefetch_exit: int = 0) -> tuple[subprocess.Popen, Path]:
        """輸出寫進檔案（替身沿用啟動器的輸出，接管線的話要等替身也結束才讀得完）。"""
        output = self.root.parent / f"{name}-output.txt"
        with output.open("wb") as out:
            process = subprocess.Popen(
                self.cmd(), cwd=self.root, env=self.env(server, uv_exit, timeout, prefetch_exit),
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        return process, output

    def run(self, server: str = "serve", uv_exit: int = 0, timeout: int = 30,
            name: str = "run", prefetch_exit: int = 0) -> Result:
        process, output = self.start(server, uv_exit, timeout, name, prefetch_exit)
        try:
            returncode = process.wait(timeout=60)
        finally:
            if process.poll() is None:
                process.kill()
        return Result(returncode, _read(output), self.log())

    def log(self) -> str:
        path = self.data / "logs" / TODAY_LOG
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def calls(self) -> list[list[str]]:
        path = self.root / "stub-calls.txt"
        if not path.exists():
            return []
        return [line.split() for line in path.read_text(encoding="utf-8").splitlines()]


def _read(path: Path) -> str:
    # 啟動器的標準輸出與錯誤輸出各自可能先寫一個 BOM
    return path.read_bytes().decode("utf-8", errors="replace").replace("\ufeff", "")


def _make_app(base: Path, binaries: tuple[Path, Path], home: Path) -> App:
    launcher, stub = binaries
    root = base / "Mimiji"
    for folder in ("runtime", "bin", "backend"):
        (root / folder).mkdir(parents=True)
    (base / "System32").mkdir()
    shutil.copy(launcher, root / "Mimiji.exe")
    shutil.copy(stub, root / "runtime" / "python.exe")
    shutil.copy(stub, root / "bin" / "uv.exe")
    (root / "bin" / "prefetch_wheels.py").write_text("# 替身\n", encoding="utf-8")
    (root / "backend" / "requirements-standalone.txt").write_text("fastapi\n", encoding="utf-8")
    (root / "backend" / "VERSION").write_text("v0.0.0-test", encoding="ascii")
    (root / "runtime" / ".provisioned").write_text("", encoding="ascii")
    return App(root, home)


@pytest.fixture
def app(tmp_path, binaries) -> App:
    home = tmp_path / "Users" / USER
    return _make_app(home / "Downloads", binaries, home)


def _alive(pid: int) -> bool:
    if WINDOWS:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _wait(condition, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "等太久"
        time.sleep(0.1)


def _opened(log: str) -> list[str]:
    return [line.split("開啟瀏覽器：", 1)[1] for line in log.splitlines() if "開啟瀏覽器：" in line]


def _server_port(app: App) -> str:
    [server] = app.calls()
    return server[server.index("--port") + 1]


LOG_FOLDER_HINT = "日誌在："


class TestServerFailures:
    def test_server_that_exits_before_ready_reports_its_exit_code(self, app):
        result = app.run(server="exit:3")

        assert result.returncode == 1
        assert "伺服器還沒就緒就結束了（結束代碼 3）" in result.output
        assert "秒內沒有就緒" not in result.output
        assert f"{LOG_FOLDER_HINT}{app.data / 'logs'}" in result.output
        assert result.output.rstrip().endswith("按任意鍵關閉...")
        assert not (app.data / "launcher-url.txt").exists()

    def test_server_that_never_gets_ready_times_out_and_is_stopped(self, app):
        result = app.run(server="hang", timeout=2)

        assert result.returncode == 1
        assert "伺服器在 2 秒內沒有就緒，已經停止它" in result.output
        assert "還沒就緒就結束" not in result.output
        assert f"{LOG_FOLDER_HINT}{app.data / 'logs'}" in result.output
        [[_, pid, *_]] = app.calls()
        assert not _alive(int(pid))

    def test_server_that_crashes_after_ready_stops_the_window(self, app):
        result = app.run(server="serve-then-exit:7")

        assert result.returncode == 7
        ready = result.output.index("伺服器已就緒：http://127.0.0.1:")
        crashed = result.output.index("伺服器意外停止了（結束代碼 7）")
        assert ready < crashed
        assert f"{LOG_FOLDER_HINT}{app.data / 'logs'}" in result.output
        assert result.output.rstrip().endswith("按任意鍵關閉...")

    @windows_only
    def test_windows_status_codes_are_shown_in_hex_with_their_meaning(self, app):
        result = app.run(server="exit:-1073741819")

        assert "結束代碼 0xC0000005，記憶體存取違規" in result.output


def _is_prefetch(call: list[str]) -> bool:
    return call[0] == "python" and call[-2].endswith("prefetch_wheels.py")


class TestProvisioning:
    def test_failure_lists_common_causes_and_the_log_folder(self, app):
        app.sentinel.unlink()

        result = app.run(uv_exit=2)

        assert result.returncode == 1
        assert "執行環境佈建失敗（uv 結束代碼 2）" in result.output
        for cause in ("網路中斷", "磁碟空間不足", "防毒軟體", "防火牆", "路徑太長"):
            assert cause in result.output
        assert "PyTorch 與已下載完的套件會保留" in result.output
        assert f"{LOG_FOLDER_HINT}{app.data / 'logs'}" in result.output
        assert not app.sentinel.exists()
        prefetch, uv = app.calls()
        assert _is_prefetch(prefetch) and uv[0] == "uv"
        assert (app.downloads / "torch-stub.whl").exists()
        assert (app.uv_cache / "archive-v0" / "torch-stub.py").exists()

    def test_success_marks_the_runtime_and_starts_the_server(self, app):
        app.sentinel.unlink()

        app.run(server="exit:3")

        assert app.sentinel.exists()
        prefetch, uv, clean, server = app.calls()
        assert prefetch[2:] == ["-I", "-X", "utf8", str(app.root / "bin" / "prefetch_wheels.py"),
                                str(app.downloads)]
        assert uv[0] == "uv" and uv[2:4] == ["pip", "install"]
        assert uv[-2:] == ["--find-links", str(app.downloads)]
        assert uv[uv.index("--cache-dir") + 1] == str(app.uv_cache)
        assert uv[uv.index("--link-mode") + 1] == "hardlink"
        assert clean[0] == "uv" and clean[2:] == ["cache", "clean", "--quiet", "--cache-dir", str(app.uv_cache)]
        assert server[0] == "python" and not _is_prefetch(server)
        assert not app.downloads.exists()
        assert not app.uv_cache.exists()

    @pytest.mark.parametrize(("code", "message", "kept"), [
        (2, "PyTorch 沒有下載完", "已下載的部分會保留：網路恢復後重新執行 Mimiji.exe，會從中斷的地方接著下載"),
        (3, "下載的 PyTorch 和預期的不同，已經刪掉", "請重新執行 Mimiji.exe 再下載一次"),
        (4, "PyTorch 下載到一半時寫不進資料夾", "清出磁碟空間後重新執行 Mimiji.exe，會從中斷的地方接著下載"),
    ], ids=["interrupted", "mismatch", "disk"])
    def test_torch_download_that_stops_says_what_to_do(self, app, code, message, kept):
        app.sentinel.unlink()

        result = app.run(prefetch_exit=code)

        assert result.returncode == 1
        assert message in result.output and kept in result.output
        assert f"{LOG_FOLDER_HINT}{app.data / 'logs'}" in result.output
        assert result.output.rstrip().endswith("按任意鍵關閉...")
        [prefetch] = app.calls()
        assert _is_prefetch(prefetch)
        assert not app.sentinel.exists()
        assert (app.downloads / "torch-stub.whl.part").exists()
        assert f"下載 PyTorch 結束，代碼 {code}" in result.log

    @pytest.mark.parametrize("code", [5, 1])
    def test_torch_that_cannot_be_prefetched_is_left_to_uv(self, app, code):
        app.sentinel.unlink()

        app.run(server="exit:3", prefetch_exit=code)

        assert app.sentinel.exists()
        assert [call[0] for call in app.calls()] == ["python", "uv", "uv", "python"]
        assert not app.downloads.exists()

    def test_leftover_downloads_are_removed_on_the_next_start(self, app):
        app.downloads.mkdir(parents=True)
        (app.downloads / "torch-stub.whl").write_text("stub", encoding="utf-8")

        app.run(server="exit:3")

        assert not app.downloads.exists()
        assert [call[0] for call in app.calls()] == ["python"]


class TestUvCache:
    def test_first_provisioning_clears_it_after_marking_the_runtime(self, app):
        app.sentinel.unlink()

        result = app.run(server="exit:3")

        assert (app.root / "stub-clean-saw-sentinel.txt").read_text(encoding="utf-8") == "yes"
        assert not app.uv_cache.exists()
        assert result.output.index("執行環境佈建完成") < result.output.index("正在清掉首次佈建時暫存的檔案")
        assert "清 uv 的下載快取" in result.log and "結束，代碼 0" in result.log
        assert "沒有清乾淨" not in result.log

    def test_provisioned_runtime_clears_what_is_left(self, app):
        (app.uv_cache / "archive-v0").mkdir(parents=True)

        app.run(server="exit:3")

        assert [call[0] for call in app.calls()] == ["uv", "python"]
        assert not app.uv_cache.exists()

    def test_one_that_cannot_be_cleared_does_not_stop_the_launch(self, app):
        (app.uv_cache / "archive-v0").mkdir(parents=True)
        app.extra_env["LAUNCHER_STUB_UV_CLEAN_EXIT"] = "2"

        result = app.run(server="exit:3")

        assert [call[0] for call in app.calls()] == ["uv", "python"]
        assert app.uv_cache.exists()
        assert "結束，代碼 2" in result.log
        assert "uv 的下載快取沒有清乾淨，下次啟動再清" in result.log

    def test_uv_that_cannot_run_does_not_stop_the_launch(self, app):
        (app.uv_cache / "archive-v0").mkdir(parents=True)
        (app.root / "bin" / "uv.exe").unlink()

        result = app.run(server="exit:3")

        assert [call[0] for call in app.calls()] == ["python"]
        assert "無法執行 bin\\uv.exe，這次沒有清 uv 的下載快取（下次啟動再清）" in result.log


class TestServerCommand:
    def test_server_does_not_load_the_users_own_packages(self, app):
        # -s：使用者自己裝的套件（%APPDATA%\Python\Python311\site-packages）不進 sys.path。
        # -I 與 -E 會連 PYTHON* 環境變數一起忽略，啟動器設的 PYTHONIOENCODING 就失效
        app.run(server="exit:3")

        [server] = app.calls()
        args = server[2:]
        flags = args[:args.index("-m")]
        assert "-s" in flags
        assert not {"-I", "-E"} & set(flags)
        assert args[args.index("-m") + 1:][:2] == ["uvicorn", "main:app"]


SITE_PACKAGES = ("runtime", "Lib", "site-packages")
TORCH_LIB_FILES = {"dnnl.lib": 300, "KINETO.LIB": 200, "torch_cpu.lib": 100,
                   "torch_cpu.dll": 7, "c10.dll": 5,
                   "notes.libx": 3}  # 檔名比對 *.lib 時會被誤刪的副檔名
KEPT = {"torch_cpu.dll", "c10.dll", "notes.libx"}


def _install_torch(app: App) -> tuple[Path, Path]:
    torch_lib = app.root.joinpath(*SITE_PACKAGES, "torch", "lib")
    torch_lib.mkdir(parents=True)
    for name, size in TORCH_LIB_FILES.items():
        (torch_lib / name).write_bytes(b"x" * size)
    other = app.root.joinpath(*SITE_PACKAGES, "numpy", "_core", "lib", "npymath.lib")
    other.parent.mkdir(parents=True)
    other.write_bytes(b"x")
    return torch_lib, other


class TestStaticLibraries:
    def test_first_provisioning_removes_them_and_keeps_the_dlls(self, app):
        app.sentinel.unlink()
        torch_lib, other = _install_torch(app)

        result = app.run(server="exit:3")

        assert {p.name for p in torch_lib.iterdir()} == KEPT
        assert other.exists()
        assert app.sentinel.exists()
        assert [call[0] for call in app.calls()] == ["python", "uv", "uv", "python"]
        assert "刪掉 torch\\lib 裡執行時用不到的 .lib：3 個，600 位元組" in result.log

    def test_provisioned_runtime_removes_what_is_left_at_the_next_start(self, app):
        marked = app.sentinel.read_bytes()
        torch_lib, _ = _install_torch(app)

        result = app.run(server="exit:3")

        assert {p.name for p in torch_lib.iterdir()} == KEPT
        assert [call[0] for call in app.calls()] == ["python"]
        assert app.sentinel.read_bytes() == marked
        assert "刪掉 torch\\lib 裡執行時用不到的 .lib：3 個" in result.log

        again = app.run(server="exit:3", name="again")

        assert "torch\\lib" not in again.log[len(result.log):]

    def test_runtime_without_torch_starts_as_usual(self, app):
        result = app.run(server="exit:3")

        assert "伺服器還沒就緒就結束了（結束代碼 3）" in result.output
        assert "torch\\lib" not in result.log

    @windows_only
    def test_one_that_cannot_be_removed_does_not_stop_provisioning(self, app):
        # Python 的 open 不帶 FILE_SHARE_DELETE，DeleteFile 會失敗
        app.sentinel.unlink()
        torch_lib, _ = _install_torch(app)

        with (torch_lib / "dnnl.lib").open("rb"):
            result = app.run(server="exit:3")

        assert {p.name for p in torch_lib.iterdir()} == KEPT | {"dnnl.lib"}
        assert app.sentinel.exists()
        assert [call[0] for call in app.calls()] == ["python", "uv", "uv", "python"]
        assert "佈建失敗" not in result.output
        assert "刪掉 torch\\lib 裡執行時用不到的 .lib：2 個，300 位元組" in result.log
        assert "torch\\lib 裡有 1 個 .lib 刪不掉，下次啟動再試：dnnl.lib（IOException：" in result.log
        assert USER not in result.log


class TestIoErrors:
    def test_data_folder_that_cannot_be_created_names_the_path(self, app):
        app.data.write_text("佔住 data 這個名稱的檔案", encoding="utf-8")

        result = app.run()

        assert result.returncode == 1
        assert f"無法建立資料夾：{app.data}" in result.output
        if WINDOWS:
            assert "那個位置已經有一個同名的檔案" in result.output
        assert "日誌沒有寫成" in result.output
        assert app.calls() == []

    @windows_only
    def test_data_folder_without_write_permission_is_reported_before_starting(self, app):
        app.data.mkdir()
        user = os.environ["USERNAME"]
        subprocess.run(["icacls", str(app.data), "/deny", f"{user}:(OI)(CI)(W,AD)"],
                       check=True, capture_output=True)
        try:
            result = app.run()
        finally:
            subprocess.run(["icacls", str(app.data), "/remove:d", user],
                           check=True, capture_output=True)

        assert result.returncode == 1
        assert f"無法寫入資料夾：{app.data}" in result.output
        assert "原因：沒有寫入權限（存取被拒）" in result.output
        assert "不要放在 C:\\Program Files 底下" in result.output
        assert app.calls() == []

    def test_log_folder_that_cannot_be_created_does_not_stop_the_launch(self, app):
        app.data.mkdir()
        (app.data / "logs").write_text("佔住 logs 這個名稱的檔案", encoding="utf-8")

        result = app.run(server="exit:3")

        assert "注意：日誌檔寫不進去，只顯示在這個視窗" in result.output
        assert "伺服器還沒就緒就結束了（結束代碼 3）" in result.output
        assert "日誌沒有寫成：無法建立" in result.output
        assert "。。" not in result.output and ".。" not in result.output
        assert "同一個資料夾" not in result.output


class TestPageUrl:
    @pytest.mark.parametrize(("content", "version"), [
        (b"v0.2.1.400\r\n", "v0.2.1.400"),
        (b"\r\n", "dev"), (None, "dev"),
    ], ids=["release", "blank", "missing"])
    def test_browser_opens_an_address_with_the_version(self, app, content, version):
        (app.root / "backend" / "VERSION").unlink()
        if content is not None:
            (app.root / "backend" / "VERSION").write_bytes(content)

        result = app.run(server="serve-then-exit:7")

        page_url = f"http://127.0.0.1:{_server_port(app)}/?v={version}"
        assert _opened(result.log) == [page_url]
        assert f"伺服器已就緒：{page_url}" in result.output.splitlines()
        assert set(re.findall(r"http://127\.0\.0\.1\S*", result.output)) == {page_url}

    def test_address_file_keeps_the_format_older_launchers_read(self, app):
        first, output = app.start(server="serve")
        try:
            _wait(lambda: "伺服器已就緒：" in _read(output))
            address = (app.data / "launcher-url.txt").read_text(encoding="utf-8")
        finally:
            first.kill()
            first.wait()

        assert address == f"http://127.0.0.1:{_server_port(app)}"


@windows_only
class TestSingleInstance:
    def test_second_launch_opens_the_running_server_instead_of_starting_another(self, app):
        first, output = app.start(server="serve")
        try:
            _wait(lambda: "伺服器已就緒：" in _read(output))
            url = _read(output).split("伺服器已就緒：", 1)[1].split()[0]

            second = app.run(name="second")

            assert second.returncode == 0
            assert "已經在執行，不會再啟動第二個" in second.output
            assert f"已在瀏覽器開啟：{url}" in second.output
            assert _opened(second.log) == [url, url]
            assert [call[0] for call in app.calls()] == ["python"]
            assert first.poll() is None
        finally:
            first.kill()
            first.wait()
            for call in app.calls():
                _wait(lambda pid=int(call[1]): not _alive(pid))

    def test_second_launch_while_the_first_is_still_starting_points_to_its_window(self, app):
        first, output = app.start(server="hang", timeout=30)
        try:
            _wait(lambda: len(app.calls()) == 1)

            second = app.run(name="second")

            assert second.returncode == 0
            assert "已經在另一個視窗啟動中" in second.output
            assert len(app.calls()) == 1
        finally:
            first.kill()
            first.wait()


@windows_only
class TestSharedWithStartBat:
    def test_launcher_does_not_start_a_server_while_start_bat_runs(self, app):
        release = start.acquire_instance(app.root)
        assert release is not None
        try:
            second = app.run(name="second")
        finally:
            release()

        assert second.returncode == 0
        assert "已經在另一個視窗啟動中" in second.output
        assert app.calls() == []

    def test_start_bat_does_not_start_a_server_while_the_launcher_runs(self, app, capsys):
        (app.root / "backend" / "main.py").write_text("", encoding="utf-8")
        first, output = app.start(server="serve")
        try:
            _wait(lambda: "伺服器已就緒：" in _read(output))
            url = _read(output).split("伺服器已就緒：", 1)[1].split()[0]

            def serve(root: Path, port: int) -> int:
                raise AssertionError("不該啟動第二個伺服器")

            assert start.main([], app.root, serve=serve) == 0
        finally:
            first.kill()
            first.wait()

        out = capsys.readouterr().out
        assert "Mimiji 已經在執行，不會再啟動第二個" in out
        assert f"請用瀏覽器開啟 {url}" in out

    def test_launcher_starts_once_start_bat_has_released(self, app):
        release = start.acquire_instance(app.root)
        assert release is not None
        release()

        result = app.run(server="exit:3")

        assert "已經在" not in result.output
        assert [call[0] for call in app.calls()] == ["python"]


class TestLog:
    def test_writes_what_the_window_showed_into_the_data_folder(self, app):
        result = app.run(server="exit:3")

        assert "啟動器開始：版本 v0.0.0-test" in result.log
        if WINDOWS:
            # 真正的 Windows 版本，不是相容性設定降成的 6.2.9200（Windows 8）
            major = int(result.log.split("啟動器開始：版本 v0.0.0-test，Windows ", 1)[1].split(".")[0])
            assert major >= 10
        assert "正在啟動 Mimiji 伺服器" in result.log
        assert " - ERROR - " in result.log
        assert "伺服器還沒就緒就結束了（結束代碼 3）" in result.log

    def test_writes_the_home_folder_as_tilde(self, app):
        result = app.run(server="exit:3")

        assert USER not in result.log
        assert str(app.home) not in result.log
        assert f"程式資料夾：~{os.sep}Downloads{os.sep}Mimiji" in result.log

    def test_writes_the_user_name_in_other_paths_as_a_placeholder(self, tmp_path, binaries):
        app = _make_app(tmp_path / "D" / USER, binaries, home=tmp_path / "Users" / USER)

        result = app.run(server="exit:3")

        assert USER not in result.log
        assert f"{os.sep}%USERNAME%{os.sep}Mimiji" in result.log

    def test_keeps_the_last_seven_days_of_launcher_logs(self, app):
        logs = app.data / "logs"
        logs.mkdir(parents=True)
        for days_ago in range(1, 10):
            day = date.today() - timedelta(days=days_ago)
            (logs / f"launcher-{day.isoformat()}.log").write_text("舊的", encoding="utf-8")
        old_app_log = f"app-{(date.today() - timedelta(days=9)).isoformat()}.log"
        (logs / old_app_log).write_text("", encoding="utf-8")
        (logs / "launcher-notes.log").write_text("", encoding="utf-8")

        app.run(server="exit:3")

        assert sorted(p.name for p in logs.iterdir()) == sorted(
            [f"launcher-{(date.today() - timedelta(days=d)).isoformat()}.log" for d in range(7)]
            + [old_app_log, "launcher-notes.log"])


VC_MISSING = "這台電腦沒有 Microsoft Visual C++ 可轉散發套件。"
VC_OLD = "這台電腦的 Microsoft Visual C++ 可轉散發套件太舊（目前 14.29，需要 14.38 以上）。"
VC_NEEDED = "本機轉錄要用它，用顯卡或 CPU 都一樣；只用 Gemini 的話可以不裝。"
VC_URL = "https://aka.ms/vc14/vc_redist.x64.exe"
VC_INSTALLED = "已經裝好 Microsoft Visual C++ 可轉散發套件。"
PROVISION_BANNER = "首次啟動：正在下載執行環境"
VERSIONED_DLL = """[assembly: System.Reflection.AssemblyFileVersion("{version}")]
public class Fake {{}}
"""


@pytest.fixture(scope="module")
def msvcp140(tmp_path_factory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("msvcp140")
    dlls = {}
    for version in ("14.29.30133.0", "14.44.35211.0"):
        source = folder / f"{version}.cs"
        source.write_text(VERSIONED_DLL.format(version=version), encoding="utf-8")
        (folder / version).mkdir()
        dlls[version] = folder / version / "msvcp140.dll"
        _compile(source, dlls[version], library=True)
    return dlls


def _install_vc_runtime(folder: Path, msvcp140: Path) -> None:
    folder.mkdir(exist_ok=True)
    shutil.copy(msvcp140, folder / "msvcp140.dll")
    (folder / "vcomp140.dll").write_bytes(b"")


def _reminder(output: str) -> list[str]:
    lines = output.splitlines()
    rules = [i for i, line in enumerate(lines) if line and set(line) == {"─"}]
    return lines[rules[0] + 1:rules[1]]


class TestVcRuntime:
    @pytest.fixture
    def nvidia(self, app) -> App:
        (app.system / "nvcuda.dll").write_bytes(b"")
        return app

    def test_missing_runtime_is_reported_before_the_download_and_again_after(self, nvidia):
        nvidia.sentinel.unlink()

        result = nvidia.run(server="serve-then-exit:7")

        output = result.output
        first = output.index(VC_MISSING)
        assert first < output.index(PROVISION_BANNER) < output.index(VC_MISSING, first + 1)
        assert output.count(VC_URL) == 2
        assert output.count(VC_NEEDED) == 2
        assert "伺服器已就緒：http://127.0.0.1:" in output
        assert [call[0] for call in nvidia.calls()] == ["python", "uv", "uv", "python"]
        assert VC_MISSING in result.log
        assert "System32 沒有 msvcp140.dll" in result.log

    def test_installing_during_the_download_is_noticed(self, nvidia, msvcp140, tmp_path):
        nvidia.sentinel.unlink()
        installer = tmp_path / "vc_redist"
        _install_vc_runtime(installer, msvcp140["14.44.35211.0"])
        nvidia.extra_env.update(LAUNCHER_STUB_UV_COPY_FROM=str(installer),
                                LAUNCHER_STUB_UV_COPY_TO=str(nvidia.system))

        result = nvidia.run(server="exit:3")

        assert result.output.count(VC_MISSING) == 1
        assert result.output.index(PROVISION_BANNER) < result.output.index(VC_INSTALLED)

    def test_already_provisioned_reports_once(self, nvidia):
        result = nvidia.run(server="exit:3")

        assert result.output.count(VC_MISSING) == 1
        assert VC_INSTALLED not in result.output

    def test_old_runtime_is_reported_with_both_versions(self, nvidia, msvcp140):
        _install_vc_runtime(nvidia.system, msvcp140["14.29.30133.0"])

        result = nvidia.run(server="exit:3")

        assert VC_OLD in result.output
        assert VC_NEEDED in result.output
        assert VC_URL in result.output
        assert "msvcp140.dll 的版本：14.29.30133.0" in result.log

    def test_recent_runtime_is_not_mentioned(self, nvidia, msvcp140):
        _install_vc_runtime(nvidia.system, msvcp140["14.44.35211.0"])

        result = nvidia.run(server="exit:3")

        assert "可轉散發套件" not in result.output

    def test_missing_vcomp140_counts_as_missing(self, nvidia, msvcp140):
        _install_vc_runtime(nvidia.system, msvcp140["14.44.35211.0"])
        (nvidia.system / "vcomp140.dll").unlink()

        result = nvidia.run(server="exit:3")

        assert VC_MISSING in result.output
        assert "System32 沒有 vcomp140.dll" in result.log

    def test_unreadable_version_is_not_called_old(self, nvidia):
        (nvidia.system / "msvcp140.dll").write_bytes(b"not a PE file")
        (nvidia.system / "vcomp140.dll").write_bytes(b"")

        result = nvidia.run(server="exit:3")

        assert "可轉散發套件" not in result.output

    def test_without_nvidia_driver_missing_runtime_is_reported_too(self, app):
        app.sentinel.unlink()

        result = app.run(server="serve-then-exit:7")

        output = result.output
        first = output.index(VC_MISSING)
        assert first < output.index(PROVISION_BANNER) < output.index(VC_MISSING, first + 1)
        assert output.count(VC_URL) == 2
        assert output.count(VC_NEEDED) == 2
        assert "伺服器已就緒：http://127.0.0.1:" in output
        assert "System32 沒有 msvcp140.dll" in result.log

    def test_without_nvidia_driver_old_runtime_is_reported_too(self, app, msvcp140):
        _install_vc_runtime(app.system, msvcp140["14.29.30133.0"])

        result = app.run(server="exit:3")

        assert VC_OLD in result.output
        assert VC_NEEDED in result.output
        assert result.output.count(VC_URL) == 1

    def test_start_bat_says_the_same(self, app, capsys):
        (app.root / "backend" / "main.py").write_text("", encoding="utf-8")
        launcher = app.run(server="exit:3")

        assert start.main([], app.root, serve=lambda root, port: 0,
                          vc_problem=lambda: start.vc_runtime_problem(app.system)) == 0

        start_bat = _reminder(capsys.readouterr().out)
        assert f" {VC_NEEDED}" in start_bat
        assert start_bat == [line.replace("Mimiji.exe", "start.bat") for line in _reminder(launcher.output)]
