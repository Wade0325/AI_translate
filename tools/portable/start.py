"""只用標準函式庫：第一次執行時還沒佈建，runtime 裡只有 Python 本身。"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

# 用 abspath 不用 resolve：啟動器以執行時的路徑（Path.GetFullPath）替 mutex 命名，
# resolve 會把 subst 的磁碟機與連線的網路磁碟機換成實際路徑
ROOT = Path(os.path.abspath(__file__)).parent.parent
APP_NAME = "Mimiji"
DEFAULT_PORT = 8000
URL_PATTERN = re.compile(r"http://127\.0\.0\.1:([0-9]{1,5})")

PROVISION_BANNER = """\
═══════════════════════════════════════════════════════
 首次啟動：正在下載執行環境（約 3.5 GB，含 PyTorch）
 過程視網速需要數分鐘到數十分鐘；中斷後重新執行，會從中斷的地方接著下載。
 沒有 NVIDIA 顯卡的電腦也會下載這些，只用 Gemini 時大部分用不到。
═══════════════════════════════════════════════════════"""

VC_REDIST_URL = "https://aka.ms/vc14/vc_redist.x64.exe"
VC_RUNTIME_DLLS = ("msvcp140.dll", "vcomp140.dll")
VC_RUNTIME_MIN_VERSION = (14, 38)


def python_exe(root: Path) -> Path:
    return root / "runtime" / "python.exe"


def provisioned_marker(root: Path) -> Path:
    return root / "runtime" / ".provisioned"


def downloads_dir(root: Path) -> Path:
    return root / "runtime" / "downloads"


def uv_cache_dir(root: Path) -> Path:
    return root / "runtime" / "uv-cache"


PREFETCH_INTERRUPTED = 2
PREFETCH_MISMATCH = 3
PREFETCH_DISK = 4
PREFETCH_FALLBACK = 5


def prefetch_command(root: Path) -> list[str]:
    return [str(python_exe(root)), "-I", "-X", "utf8",
            str(root / "bin" / "prefetch_wheels.py"), str(downloads_dir(root))]


def torch_lib(root: Path) -> Path:
    return root / "runtime" / "Lib" / "site-packages" / "torch" / "lib"


def remove_static_libraries(root: Path) -> None:
    try:
        files = [path for path in torch_lib(root).iterdir()
                 if path.suffix.lower() == ".lib" and path.is_file()]
    except OSError:
        return
    failed: list[str] = []
    for path in files:
        try:
            path.unlink()
        except OSError as e:
            failed.append(f"{path.name}（{type(e).__name__}：{e.strerror or e}）")
    if failed:
        print(f"注意：torch\\lib 裡有 {len(failed)} 個用不到的 .lib 刪不掉，不影響使用，下次啟動再試："
              + "、".join(failed), flush=True)


def provision_command(root: Path) -> list[str]:
    return [str(root / "bin" / "uv.exe"), "pip", "install",
            "--python", str(python_exe(root)),
            "--target", str(root / "runtime" / "Lib" / "site-packages"),
            "--cache-dir", str(uv_cache_dir(root)), "--link-mode", "hardlink",
            "-r", str(root / "backend" / "requirements-standalone.txt"),
            "--find-links", str(downloads_dir(root))]


def clean_uv_cache_command(root: Path) -> list[str]:
    return [str(root / "bin" / "uv.exe"), "cache", "clean", "--quiet",
            "--cache-dir", str(uv_cache_dir(root))]


def server_env(root: Path) -> dict[str, str]:
    data = root / "data"
    return {
        "APP_MODE": "standalone",
        "AIT_DATA_DIR": str(data),
        "AIT_FFMPEG_DIR": str(root / "bin"),
        "AIT_STATIC_DIR": str(root / "frontend" / "dist"),
        "HF_HOME": str(data / "models" / "hf_cache"),
        "PYTHONIOENCODING": "utf-8",
    }


def server_command(root: Path, port: int) -> list[str]:
    return [str(python_exe(root)), "-s", "-m", "uvicorn", "main:app", "--no-use-colors",
            "--host", "127.0.0.1", "--port", str(port)]


def instance_name(root: Path) -> str:
    path = os.path.abspath(root).rstrip("\\/")
    # 啟動器用 ToUpperInvariant：一個字元換成一個字元。str.upper 會把 ß 換成 SS 這類
    path = "".join(c.upper() if len(c.upper()) == 1 else c for c in path)
    return f"Local\\{APP_NAME}-launcher-" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:16]


def url_file(root: Path) -> Path:
    return root / "data" / "launcher-url.txt"


def acquire_instance(root: Path) -> Callable[[], None] | None:
    if sys.platform != "win32":
        return lambda: None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.CreateMutexW(None, True, instance_name(root))
    error = ctypes.get_last_error()
    if not handle:
        if error == 5:  # ERROR_ACCESS_DENIED
            return None
        raise ctypes.WinError(error)
    if error == 183:  # ERROR_ALREADY_EXISTS
        # WAIT_OBJECT_0；WAIT_ABANDONED 是上一個實例沒收尾就結束了，一樣算取得
        if kernel32.WaitForSingleObject(handle, 0) not in (0x0, 0x80):
            kernel32.CloseHandle(handle)
            return None

    def release() -> None:
        kernel32.ReleaseMutex(handle)
        kernel32.CloseHandle(handle)

    return release


def write_url_file(root: Path, url: str) -> None:
    try:
        url_file(root).parent.mkdir(parents=True, exist_ok=True)
        url_file(root).write_text(url, encoding="ascii")
    except OSError:
        pass


def read_url_file(root: Path) -> str | None:
    try:
        text = url_file(root).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    match = URL_PATTERN.fullmatch(text)
    return text if match and 1 <= int(match.group(1)) <= 65535 else None


def read_version(root: Path) -> str:
    try:
        text = (root / "backend" / "VERSION").read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError):
        return "dev"
    return text or "dev"


def page_url(root: Path, url: str) -> str:
    return f"{url}/?v={urllib.parse.quote(read_version(root), safe='')}"


def probe_health(url: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "/api/v1/health", timeout=2) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def show_running_instance(root: Path, probe: Callable[[str], bool]) -> None:
    url = read_url_file(root)
    if url is not None and probe(url):
        print(f"{APP_NAME} 已經在執行，不會再啟動第二個。")
        print(f"請用瀏覽器開啟 {page_url(root, url)}")
    else:
        print(f"{APP_NAME} 已經在另一個視窗啟動中，不會再啟動第二個。")
        print("首次佈建可能要數分鐘到數十分鐘，請切換到那個視窗查看進度。")


def exit_code_text(code: int) -> str:
    if 0 <= code <= 255:
        return str(code)
    return f"0x{code & 0xFFFFFFFF:08X}"


def parse_port(argv: Sequence[str]) -> int | None:
    if not argv:
        return DEFAULT_PORT
    try:
        port = int(argv[0])
    except ValueError:
        return None
    return port if 1 <= port <= 65535 else None


def pause() -> None:
    print("按任意鍵關閉...", flush=True)
    if sys.platform == "win32" and sys.stdin is not None and sys.stdin.isatty():
        import msvcrt
        while msvcrt.kbhit():
            msvcrt.getch()
        msvcrt.getch()


def provision(root: Path, run: Callable[..., int]) -> bool:
    print(PROVISION_BANNER, flush=True)
    if not prefetch(root, run):
        return False
    code = run(provision_command(root), cwd=root)
    if code != 0:
        print()
        print(f"執行環境佈建失敗（結束代碼 {exit_code_text(code)}，多半是網路中斷）。"
              "PyTorch 與已下載完的套件會保留，")
        print("重新執行 start.bat 會接著下載其餘的套件。")
        return False
    remove_downloads(root)
    remove_static_libraries(root)
    provisioned_marker(root).write_text(datetime.now().isoformat(), encoding="utf-8")
    print("執行環境佈建完成。", flush=True)
    remove_uv_cache(root, run)
    return True


def prefetch(root: Path, run: Callable[..., int]) -> bool:
    code = run(prefetch_command(root), cwd=root)
    reason = "原因在上方的最後幾行"
    if code == PREFETCH_INTERRUPTED:
        print()
        print(f"PyTorch 沒有下載完（{reason}）。")
        print("已下載的部分會保留：網路恢復後重新執行 start.bat，會從中斷的地方接著下載。")
        print("一直如此的話，公司或學校的網路可能擋了下載（防火牆、代理伺服器）：換一個網路再試。")
        return False
    if code == PREFETCH_MISMATCH:
        print()
        print(f"下載的 PyTorch 和預期的不同，已經刪掉（{reason}）。")
        print("請重新執行 start.bat 再下載一次；一直如此的話，可能是網路上的代理伺服器"
              "改動了下載的內容，請換一個網路再試。")
        return False
    if code == PREFETCH_DISK:
        print()
        print(f"PyTorch 下載到一半時寫不進資料夾（{reason}）。")
        print("已下載的部分會保留：清出磁碟空間後重新執行 start.bat，會從中斷的地方接著下載。")
        print("防毒軟體攔下了下載的檔案時，請把這個資料夾加入防毒軟體的排除清單後再試。")
        return False
    if code not in (0, PREFETCH_FALLBACK):
        print(f"沒有預先下載 PyTorch（結束代碼 {exit_code_text(code)}），改由 uv 下載；"
              "這次中斷的話，PyTorch 要從頭下載。", flush=True)
    return True


def remove_downloads(root: Path) -> None:
    shutil.rmtree(downloads_dir(root), ignore_errors=True)


def remove_uv_cache(root: Path, run: Callable[..., int]) -> None:
    if not uv_cache_dir(root).exists():
        return
    print("正在清掉首次佈建時暫存的檔案，請稍候。", flush=True)
    try:
        code = run(clean_uv_cache_command(root), cwd=root)
    except OSError as e:
        code = None
        reason = f"無法執行 bin\\uv.exe：{e.strerror or e}"
    else:
        reason = f"結束代碼 {exit_code_text(code)}"
    if code != 0 or uv_cache_dir(root).exists():
        print(f"注意：首次佈建時暫存的檔案（runtime\\uv-cache）沒有清乾淨（{reason}），"
              "不影響使用，下次啟動再清。", flush=True)


def system_folder() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"


def file_version(path: Path) -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    import ctypes

    version_dll = ctypes.WinDLL("version")
    size = version_dll.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    if not version_dll.GetFileVersionInfoW(str(path), 0, size, data):
        return None
    fixed, length = ctypes.c_void_p(), ctypes.c_uint()
    if not version_dll.VerQueryValueW(data, "\\", ctypes.byref(fixed), ctypes.byref(length)):
        return None
    if length.value < 16 or not fixed.value:
        return None
    # VS_FIXEDFILEINFO 的前四個 DWORD：dwSignature、dwStrucVersion、dwFileVersionMS、dwFileVersionLS
    words = ctypes.cast(fixed, ctypes.POINTER(ctypes.c_uint32 * 4)).contents
    if words[0] != 0xFEEF04BD:
        return None
    return words[2] >> 16, words[2] & 0xFFFF


def vc_runtime_problem(system: Path,
                       version: Callable[[Path], tuple[int, int] | None] = file_version) -> str | None:
    if not all((system / dll).is_file() for dll in VC_RUNTIME_DLLS):
        return "這台電腦沒有 Microsoft Visual C++ 可轉散發套件"
    current = version(system / VC_RUNTIME_DLLS[0])
    if current is not None and current < VC_RUNTIME_MIN_VERSION:
        return ("這台電腦的 Microsoft Visual C++ 可轉散發套件太舊"
                f"（目前 {current[0]}.{current[1]}，"
                f"需要 {VC_RUNTIME_MIN_VERSION[0]}.{VC_RUNTIME_MIN_VERSION[1]} 以上）")
    return None


def check_vc_runtime() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        return vc_runtime_problem(system_folder())
    except OSError:
        return None


def warn_vc_runtime(problem: str) -> None:
    print("───────────────────────────────────────────────────────")
    print(f" {problem}。")
    print(" 本機轉錄要用它，用顯卡或 CPU 都一樣；只用 Gemini 的話可以不裝。")
    print(f" 請下載安裝（需要系統管理員權限）：{VC_REDIST_URL}")
    print(" 在伺服器啟動之前裝好就不必重新開啟；之後才裝的話，裝好後關閉這個視窗，")
    print(" 再執行一次 start.bat。")
    print("───────────────────────────────────────────────────────", flush=True)


def stop_with_this_process(pid: int) -> Callable[[], None] | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class BasicLimit(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class ExtendedLimit(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimit),
                    ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                 wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = ExtendedLimit()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    extended_limit_information = 9  # JobObjectExtendedLimitInformation
    process = kernel32.OpenProcess(0x0100 | 0x0001, False, pid)  # PROCESS_SET_QUOTA | TERMINATE
    assigned = bool(
        process
        and kernel32.SetInformationJobObject(job, extended_limit_information,
                                             ctypes.byref(info), ctypes.sizeof(info))
        and kernel32.AssignProcessToJobObject(job, process))
    if process:
        kernel32.CloseHandle(process)
    if not assigned:
        kernel32.CloseHandle(job)
        return None

    def close() -> None:
        kernel32.CloseHandle(job)

    return close


def run_server(root: Path, port: int) -> int:
    env = {**os.environ, **server_env(root)}
    proc = subprocess.Popen(server_command(root, port), cwd=root / "backend", env=env)
    close_job = stop_with_this_process(proc.pid)
    interrupted = False
    try:
        while True:
            try:
                code = proc.wait()
                break
            except KeyboardInterrupt:
                interrupted = True
    finally:
        if close_job is not None:
            close_job()
    return 0 if interrupted else code


def _call(cmd: Sequence[str], cwd: Path) -> int:
    return subprocess.call(list(cmd), cwd=cwd)


def main(argv: Sequence[str], root: Path = ROOT, *,
         run: Callable[..., int] = _call,
         serve: Callable[[Path, int], int] = run_server,
         acquire: Callable[[Path], Callable[[], None] | None] = acquire_instance,
         probe: Callable[[str], bool] = probe_health,
         vc_problem: Callable[[], str | None] | None = None) -> int:
    port = parse_port(argv)
    if port is None:
        print(f"埠號要是 1 到 65535 的數字，例如 start.bat 8001（收到的是：{argv[0]}）。")
        pause()
        return 1

    needed = [python_exe(root), root / "bin" / "uv.exe", root / "bin" / "prefetch_wheels.py",
              root / "backend" / "main.py", root / "backend" / "requirements-standalone.txt"]
    missing = [path.relative_to(root) for path in needed if not path.exists()]
    if missing:
        print("找不到 " + "、".join(str(path) for path in missing) + "，請確認 zip 已完整解壓。")
        pause()
        return 1

    release = acquire(root)
    if release is None:
        show_running_instance(root, probe)
        pause()
        return 0
    try:
        started = _start(root, port, run, serve, vc_problem or check_vc_runtime)
    finally:
        try:
            url_file(root).unlink(missing_ok=True)
        except OSError:
            pass
        release()
    if not started:
        pause()
        return 1
    return 0


def _start(root: Path, port: int, run: Callable[..., int],
           serve: Callable[[Path, int], int], vc_problem: Callable[[], str | None]) -> bool:
    problem = vc_problem()
    if problem is not None:
        warn_vc_runtime(problem)
    if provisioned_marker(root).exists():
        remove_downloads(root)
        remove_static_libraries(root)
        remove_uv_cache(root, run)
    else:
        if not provision(root, run):
            return False
        if problem is not None:
            problem = vc_problem()
            if problem is None:
                print("已經裝好 Microsoft Visual C++ 可轉散發套件。", flush=True)
            else:
                warn_vc_runtime(problem)

    url = f"http://127.0.0.1:{port}"
    write_url_file(root, url)
    print(f"正在啟動 {APP_NAME} 伺服器（port {port}）...")
    print("首次啟動需載入模型函式庫，可能需要一兩分鐘，請稍候。")
    print(f"視窗出現「Uvicorn running on」之後，用瀏覽器開啟 {page_url(root, url)}")
    print(f"關閉此視窗即停止 {APP_NAME}。")
    print(flush=True)
    code = serve(root, port)
    if code != 0:
        print()
        print(f"伺服器已停止（結束代碼 {exit_code_text(code)}），請檢視上方日誌；"
              "日誌檔在 data\\logs。")
        print(f"埠 {port} 被占用時，在這個資料夾開啟命令提示字元，"
              f"執行 start.bat {port + 1 if port < 65535 else 8001} 換一個埠。")
        return False
    return True


def entry(argv: Sequence[str]) -> int:
    try:
        return main(argv)
    except Exception:
        import traceback
        traceback.print_exc()
        print()
        print("start.bat 發生沒有預料到的錯誤。回報問題時，請附上上面的訊息與 data\\logs 裡的日誌檔。")
        pause()
        return 1


if __name__ == "__main__":
    sys.exit(entry(sys.argv[1:]))
