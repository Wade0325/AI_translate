"""乾淨 Windows 首次啟動（發布前固定流程第 4 步，ADR 0012）：照使用者的做法解壓免安裝版、執行 Mimiji.exe，
確認首次佈建完成、伺服器就緒、API 回應正確；再啟動一次，確認不會重新佈建。

用法（.github/workflows/first-launch.yml 呼叫；要 Windows 與系統管理員權限：會暫時改長路徑設定）：

    python -m tools.first_launch <發布包.zip> <版本號> --sums <SHA256SUMS> --out <結果的資料夾>

照時間序做這些事：

1. 發布包的 SHA-256 和 SHA256SUMS 寫的相同。
2. 解壓到「下載」資料夾（Downloads\\Mimiji-v0.2.1.315-win64\\Mimiji），和使用者在 zip 上按「全部解壓縮」一樣。
3. 長路徑設定關掉：新裝的 Windows 預設是關的，GitHub 的 runner 預設開；結束時改回原本的值。
4. 第一次啟動：執行 Mimiji.exe。PATH 只留 Windows 內建的資料夾，拿掉 Python、uv、pip、Conda 與 Hugging Face
   的環境變數：app 不能靠 runner 預先裝好的東西才跑得起來。等視窗印出「執行環境佈建完成」與「伺服器已就緒」，
   確認印出來的網址（平常也在瀏覽器打開它）帶著這一版的版本號（#379），再問幾個 API：health、版本號是這一版、
   供應商、本機模型的狀態（免安裝模式）、readiness、診斷資訊、首頁。
   runner 沒有 NVIDIA 驅動，readiness 的原因要是 missing_weights：PyTorch 載入成功、沒有顯卡也能用 CPU 轉錄
   （#406），只差模型權重（PyTorch 載入失敗時是 torch_load_failed；連 CPU 都不能用時照舊是 no_gpu）。
5. 第二次啟動：不再佈建，伺服器就緒。之後確認佈建的收尾：完成標記在，下載的 torch、uv 的下載快取與 torch 的
   靜態庫都刪掉了（啟動器在佈建完、或下次啟動時刪），uv 沒有在 %LOCALAPPDATA% 另外留下快取。

沿用 #35 試發布的腳本（2026-11-01，只在當時的分支上），只留首次啟動成不成功：拿掉了量下載量的代理、
權重下載、VC++ 與斷網的實驗、簽章與大小的量測。runner 已經裝了 VC++ 可轉散發套件、即時防毒是關的、
沒有顯卡：和使用者電腦不同的這幾點，這一步看不到。

每一項的結果寫進 --out 的 results.json 與 summary.md（也附加到 GITHUB_STEP_SUMMARY），兩次啟動的視窗輸出與
data\\logs 也放在那裡；有任何一項沒過就結束代碼 1。只用標準函式庫。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from tools import ffmpeg_sources, release_assets
from tools.portable_zip import PRODUCT

FIRST_TIMEOUT = 30 * 60  # 第一次啟動：下載約 3.5 GB 再安裝；#35 在同一種 runner 上 131 秒就緒
SECOND_TIMEOUT = 5 * 60  # 第二次啟動：#35 是 5 秒
REQUEST_TIMEOUT = 300  # 第一次問 readiness 時伺服器才載入 PyTorch
LONG_PATHS_KEY = r"SYSTEM\CurrentControlSet\Control\FileSystem"
CREATE_NEW_PROCESS_GROUP = 0x00000200

# 啟動器（tools/launcher.cs）印在視窗裡的字
PROVISION_BANNER = "首次啟動：正在下載執行環境"
PROVISION_DONE = "執行環境佈建完成"
READY = re.compile(r"伺服器已就緒：((http://127\.0\.0\.1:\d+)\S*)")
# 啟動器只寫進 data\logs\launcher-日期.log 的細節
LOG_READY = re.compile(r"伺服器在 (\d+) 秒後就緒")
LOG_UV = re.compile(r"uv 結束，代碼 (\S+)，花了 (\d+) 秒")

# 乾淨的電腦上沒有這些環境變數：Python、uv、pip、Conda 與 Hugging Face 的設定
DROPPED_ENV = ("PYTHON", "UV_", "PIP_", "VIRTUAL_ENV", "CONDA", "PYO3", "HF_", "HUGGINGFACE")

ENDPOINTS = (
    "/api/v1/health",
    "/api/v1/version",
    "/api/v1/providers",
    "/api/v1/setting/local-models/status",
    "/api/v1/setting/local-models/readiness",
    "/api/v1/diagnostics",
    "/",
)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class Launch:
    """一次啟動在視窗裡看到的事；秒數從執行 Mimiji.exe 算起。"""

    label: str
    seconds: float = 0.0  # 就緒、結束或逾時的時候
    provisioning: bool = False  # 印了首次佈建的提示
    provisioned_at: float | None = None  # 印出「執行環境佈建完成」的時候
    url: str | None = None  # 就緒時印的網址，到埠號為止：API 接在後面問
    page_url: str | None = None  # 就緒時印的整個網址，平常也在瀏覽器打開它
    exit_code: int | None = None  # 還沒就緒就結束時的結束代碼
    timed_out: bool = False
    log: dict[str, list[str]] = field(default_factory=dict)  # 啟動器日誌裡的 uv 結果與就緒秒數


@dataclass
class Answer:
    status: int | None
    content_type: str = ""
    body: bytes = b""
    seconds: float = 0.0

    def json(self) -> object:
        try:
            return json.loads(self.body)
        except ValueError:
            return None


# ─── 判斷（不碰 Windows，tests/unit/test_first_launch.py 測） ─────────────────


def _get(environ: Mapping[str, str], name: str, default: str = "") -> str:
    """Windows 的環境變數名稱不分大小寫。"""
    return next((value for key, value in environ.items() if key.upper() == name.upper()), default)


def clean_env(environ: Mapping[str, str]) -> dict[str, str]:
    """乾淨的電腦上雙擊 Mimiji.exe 時的環境：PATH 只有 Windows 內建的資料夾，沒有 DROPPED_ENV 開頭的設定；
    不開瀏覽器（AIT_LAUNCHER_NO_BROWSER，網址照樣印在視窗裡）。"""
    windir = _get(environ, "SystemRoot", r"C:\Windows")
    path = [rf"{windir}\system32", windir, rf"{windir}\System32\Wbem", rf"{windir}\System32\WindowsPowerShell\v1.0"]
    local = _get(environ, "LOCALAPPDATA")
    if local:
        path.append(rf"{local}\Microsoft\WindowsApps")
    env = {key: value for key, value in environ.items()
           if not key.upper().startswith(DROPPED_ENV) and key.upper() != "PATH"}
    env["PATH"] = ";".join(path)
    env["AIT_LAUNCHER_NO_BROWSER"] = "1"
    return env


def read_console(launch: Launch, text: str, elapsed: float) -> None:
    """把視窗到目前為止的輸出記進 launch：有沒有開始佈建、什麼時候佈建完、就緒的網址。"""
    launch.provisioning = launch.provisioning or PROVISION_BANNER in text
    if launch.provisioned_at is None and PROVISION_DONE in text:
        launch.provisioned_at = round(elapsed, 1)
    match = READY.search(text)
    if match and launch.url is None:
        launch.page_url, launch.url = match[1], match[2]


def read_launcher_log(text: str) -> dict[str, list[str]]:
    """啟動器日誌裡每一次 uv 安裝的結束代碼與秒數，以及伺服器幾秒就緒。"""
    return {
        "uv": [f"代碼 {m[1]}，{m[2]} 秒" for m in LOG_UV.finditer(text)],
        "ready": [f"{m[1]} 秒" for m in LOG_READY.finditer(text)],
    }


def log_facts(log: Mapping[str, Sequence[str]]) -> str:
    """read_launcher_log 的結果寫成一句，例如「uv 代碼 0，83 秒；伺服器 11 秒就緒」。"""
    uv = "、".join(log.get("uv", ())) or "沒有紀錄"
    ready = "、".join(log.get("ready", ()))
    return f"uv {uv}；伺服器 {ready}就緒" if ready else f"uv {uv}；伺服器沒有就緒的紀錄"


def sums_check(zip_path: Path, sums_path: Path) -> Check:
    name = "發布包的 SHA-256 和 SHA256SUMS 相同"
    sums, problems = release_assets.parse_sums(sums_path.read_text(encoding="ascii", errors="replace"))
    if problems:
        return Check(name, False, "；".join(problems))
    expected = sums.get(zip_path.name)
    if expected is None:
        return Check(name, False, f"SHA256SUMS 沒有列出 {zip_path.name}")
    actual = ffmpeg_sources.sha256_of(zip_path)
    if actual != expected:
        return Check(name, False, f"算出 {actual}，SHA256SUMS 寫 {expected}")
    return Check(name, True, actual)


def first_launch_checks(launch: Launch, timeout: float) -> list[Check]:
    if launch.provisioned_at is not None:
        provisioned = f"{launch.provisioned_at:.0f} 秒佈建完成"
    elif not launch.provisioning:
        provisioned = "視窗沒有印出首次佈建的提示"
    else:
        provisioned = _not_ready(launch, timeout)
    return [
        Check("第一次啟動：首次佈建", launch.provisioning and launch.provisioned_at is not None, provisioned),
        Check("第一次啟動：伺服器就緒", launch.url is not None,
              f"{launch.seconds:.0f} 秒就緒" if launch.url else _not_ready(launch, timeout)),
    ]


def page_url_check(launch: Launch, version: str) -> Check:
    """升級後不會拿到瀏覽器存的舊畫面，靠的是網址上的版本號（#379）。"""
    return Check("第一次啟動：網址帶著版本號", launch.page_url == f"{launch.url}/?v={version}", str(launch.page_url))


def second_launch_checks(launch: Launch, timeout: float, health: Answer | None) -> list[Check]:
    ready = f"{launch.seconds:.0f} 秒就緒" if launch.url else _not_ready(launch, timeout)
    if health is not None:
        ready += f"，health 回 HTTP {health.status}"
    return [
        Check("第二次啟動：沒有重新佈建", not launch.provisioning,
              "又印了首次佈建的提示" if launch.provisioning else "沒有佈建"),
        Check("第二次啟動：伺服器就緒", launch.url is not None and health is not None and health.status == 200, ready),
    ]


def _not_ready(launch: Launch, timeout: float) -> str:
    if launch.timed_out:
        return f"{timeout / 60:.0f} 分鐘內沒有就緒，停掉了"
    if launch.exit_code is not None:
        return f"啟動器在第 {launch.seconds:.0f} 秒結束了（代碼 {launch.exit_code}），還沒就緒"
    return "沒有就緒"


def endpoint_checks(answers: Mapping[str, Answer], version: str, nvidia_driver: bool) -> list[Check]:
    """API 的回應。runner 沒有 NVIDIA 驅動（System32 沒有 nvcuda.dll）時，readiness 的原因要是 missing_weights：
    CPU 能用，只差模型權重（#406）。"""
    def body(path: str) -> object:
        return answers[path].json() if path in answers else None

    def status(path: str) -> str:
        answer = answers.get(path)
        return "沒有問" if answer is None else f"HTTP {answer.status}"

    def ok(path: str) -> bool:
        return path in answers and answers[path].status == 200

    health = body("/api/v1/health")
    reported = body("/api/v1/version")
    reported_version = reported.get("version") if isinstance(reported, dict) else None
    providers = body("/api/v1/providers")
    local = body("/api/v1/setting/local-models/status")
    standalone = isinstance(local, dict) and local.get("standalone") is True
    readiness = body("/api/v1/setting/local-models/readiness")
    readiness = readiness if isinstance(readiness, dict) else {}
    reason = readiness.get("reason")
    expected_reason = None if nvidia_driver else "missing_weights"
    readiness_ok = (ok("/api/v1/setting/local-models/readiness") and readiness.get("checked") is True
                    and (expected_reason is None or reason == expected_reason))
    diagnostics = body("/api/v1/diagnostics")
    diagnostics_text = str(diagnostics.get("text", "")) if isinstance(diagnostics, dict) else ""
    home = answers.get("/")
    is_page = (home is not None and home.status == 200 and home.content_type.startswith("text/html")
               and b'<div id="root">' in home.body)
    return [
        Check("health", ok("/api/v1/health") and health == {"status": "ok"}, status("/api/v1/health")),
        Check("版本號是這一版", ok("/api/v1/version") and reported_version == version,
              f"{status('/api/v1/version')}，回 {reported_version!r}"),
        Check("供應商清單", ok("/api/v1/providers") and bool(providers), status("/api/v1/providers")),
        Check("本機模型的狀態（免安裝模式）", ok("/api/v1/setting/local-models/status") and standalone,
              f"{status('/api/v1/setting/local-models/status')}，standalone={standalone}"),
        Check("本機轉錄的 readiness", readiness_ok,
              f"{status('/api/v1/setting/local-models/readiness')}，原因 {reason}：{readiness.get('message')}"
              + ("" if readiness_ok or expected_reason is None else f"（沒有 NVIDIA 驅動，應該是 {expected_reason}）")),
        Check("診斷資訊", ok("/api/v1/diagnostics") and version in diagnostics_text,
              f"{status('/api/v1/diagnostics')}，" + ("有版本號" if version in diagnostics_text else "沒有版本號")),
        Check("首頁", is_page, f"{status('/')}，{home.content_type if home else ''}"),
    ]


def provisioning_checks(root: Path, uv_cache_existed: bool, uv_cache: Path) -> list[Check]:
    """佈建的收尾（tools/launcher.cs 的 Provision）：第二次啟動之後看，啟動器每次啟動都會補刪上次沒刪掉的。"""
    runtime = root / "runtime"
    torch_lib = runtime / "Lib" / "site-packages" / "torch" / "lib"
    static = sorted(path.name for path in torch_lib.glob("*.lib")) if torch_lib.is_dir() else []
    checks = [
        Check("佈建完成的標記", (runtime / ".provisioned").is_file(), r"runtime\.provisioned"),
        Check("刪掉下載的 torch", not (runtime / "downloads").exists(), r"runtime\downloads"),
        Check("清掉 uv 的下載快取", not (runtime / "uv-cache").exists(), r"runtime\uv-cache"),
        Check("刪掉 torch 的靜態庫", torch_lib.is_dir() and not static,
              "找不到 torch\\lib" if not torch_lib.is_dir() else (f"還有 {len(static)} 個 .lib：{static[:5]}"
                                                                 if static else "沒有 .lib")),
    ]
    if not uv_cache_existed:
        checks.append(Check("uv 沒有在 %LOCALAPPDATA% 留下快取", not uv_cache.exists(), str(uv_cache)))
    return checks


def summary_markdown(version: str, checks: Sequence[Check], facts: Sequence[str]) -> str:
    failed = [check for check in checks if not check.ok]
    verdict = f"全部通過（{len(checks)} 項）" if not failed else f"{len(failed)} 項沒過（共 {len(checks)} 項）"
    lines = [f"## 乾淨 Windows 首次啟動：{PRODUCT} {version}", "", verdict, "",
             "| 檢查 | 結果 | 說明 |", "| --- | --- | --- |"]
    for check in checks:
        detail = check.detail.replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {check.name} | {'通過' if check.ok else '**沒過**'} | {detail} |")
    lines.append("")
    lines += [f"- {fact}" for fact in facts]
    lines += ["- 這一步看不到的：runner 已經裝了 VC++ 可轉散發套件、即時防毒是關的、沒有顯卡", ""]
    return "\n".join(lines)


# ─── 在 Windows 上做的事 ─────────────────────────────────────────────────────


def _long(path: Path) -> str:
    """加上 \\\\?\\ 前綴：長路徑設定關掉時，超過 260 字元的路徑也能操作。"""
    text = str(path)
    return text if text.startswith("\\\\?\\") else "\\\\?\\" + text


def long_paths() -> int | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, LONG_PATHS_KEY) as key:
            return int(winreg.QueryValueEx(key, "LongPathsEnabled")[0])
    except OSError:
        return None


def set_long_paths(value: int) -> None:
    if sys.platform != "win32":
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, LONG_PATHS_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "LongPathsEnabled", 0, winreg.REG_DWORD, value)


def extract(zip_path: Path, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(_long(dest))
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(_long(dest))


def http_get(url: str) -> Answer:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 不經過任何代理
    started = time.monotonic()
    try:
        with opener.open(urllib.request.Request(url), timeout=REQUEST_TIMEOUT) as response:
            return Answer(response.status, response.headers.get("Content-Type", ""), response.read(),
                          round(time.monotonic() - started, 2))
    except urllib.error.HTTPError as e:
        return Answer(e.code, e.headers.get("Content-Type", ""), e.read(), round(time.monotonic() - started, 2))
    except (OSError, ValueError) as e:
        return Answer(None, "", f"{type(e).__name__}: {e}".encode(), round(time.monotonic() - started, 2))


def stop(process: subprocess.Popen[bytes] | None, root: Path) -> None:
    """停掉啟動器與它起的伺服器；首次佈建時 uv 不在啟動器的 Job Object 裡，照路徑再找一次。"""
    if process is not None and process.poll() is None:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(60)
    script = (f"Get-CimInstance Win32_Process | Where-Object {{ $_.ExecutablePath -like '{root}\\*' }} | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
    # workflow 的步驟在 pwsh 7 裡跑，PSModulePath 指向 pwsh 7 的模組，Windows PowerShell 5.1 沿用時載入
    # 內建模組會失敗（#35 試發布碰過），所以拿掉
    env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, env=env)
    time.sleep(2)


def launch(root: Path, label: str, out: Path, timeout: float) -> tuple[Launch, subprocess.Popen[bytes] | None]:
    """執行 Mimiji.exe，等到就緒、結束或逾時。就緒時回傳還在跑的行程，由呼叫端停掉。"""
    console = out / f"{label}-console.log"
    result = Launch(label)
    started = time.monotonic()
    with console.open("wb") as output:
        process = subprocess.Popen([str(root / f"{PRODUCT}.exe")], cwd=root, env=clean_env(os.environ),
                                   stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                   creationflags=CREATE_NEW_PROCESS_GROUP)
    while True:
        time.sleep(1)
        elapsed = time.monotonic() - started
        read_console(result, console.read_bytes().decode("utf-8", errors="replace"), elapsed)
        result.seconds = round(elapsed, 1)
        if result.url is not None:
            break
        if process.poll() is not None:
            result.exit_code = process.returncode
            break
        if elapsed > timeout:
            result.timed_out = True
            stop(process, root)
            break
    logs = sorted((root / "data" / "logs").glob("launcher-*.log"))
    result.log = read_launcher_log("\n".join(p.read_text(encoding="utf-8", errors="replace") for p in logs))
    print(f"{label}：{asdict(result)}", flush=True)
    return result, (process if result.url is not None else None)


def tree_facts(root: Path) -> str:
    total = files = longest = 0
    for directory, _dirs, names in os.walk(_long(root)):
        for name in names:
            path = os.path.join(directory, name)
            files += 1
            with contextlib.suppress(OSError):
                total += os.path.getsize(path)
            longest = max(longest, len(path) - 4)  # 不算 \\?\
    return (f"佈建後的資料夾：{total / 1024 ** 3:.2f} GiB，{files:,} 個檔案；最長的路徑 {longest} 字元"
            f"（程式資料夾以下 {longest - len(str(root)) - 1} 字元）")


def _moment(seconds: float | None, what: str) -> str:
    return f"{seconds:.0f} 秒{what}" if seconds is not None else f"沒有{what}"


class Run:
    def __init__(self, zip_path: Path, version: str, sums: Path, out: Path) -> None:
        self.zip_path = zip_path
        self.version = version
        self.sums = sums
        self.out = out
        downloads = Path(os.environ["USERPROFILE"]) / "Downloads"
        self.dest = downloads / zip_path.stem
        self.root = self.dest / PRODUCT
        self.uv_cache = Path(os.environ["LOCALAPPDATA"]) / "uv" / "cache"
        self.checks: list[Check] = []
        self.facts: list[str] = []
        self.results: dict[str, object] = {"version": version, "zip": zip_path.name}

    def check(self, *checks: Check) -> bool:
        self.checks += checks
        for check in checks:
            print(f"{'通過' if check.ok else '沒過'}：{check.name}：{check.detail}", flush=True)
        return all(check.ok for check in checks)

    def go(self) -> None:
        if not self.check(sums_check(self.zip_path, self.sums)):
            return
        extract(self.zip_path, self.dest)
        if not self.check(Check("解壓到「下載」資料夾", (self.root / f"{PRODUCT}.exe").is_file(), str(self.root))):
            return

        original = long_paths()
        self.results["long_paths_original"] = original
        try:
            set_long_paths(0)
            if not self.check(Check("長路徑設定關掉", long_paths() == 0, f"runner 原本是 {original}")):
                return
            self.launches()
        finally:
            if original is not None:
                set_long_paths(original)

    def launches(self) -> None:
        nvidia_driver = (Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvcuda.dll").exists()
        uv_cache_existed = self.uv_cache.exists()
        self.facts.append(f"NVIDIA 驅動：{'有' if nvidia_driver else '沒有'}；%LOCALAPPDATA%\\uv\\cache 原本"
                          f"{'就有' if uv_cache_existed else '沒有'}")

        first, process = launch(self.root, "first", self.out, FIRST_TIMEOUT)
        self.results["first"] = asdict(first)
        ready = first.seconds if first.url else None
        self.facts.append(f"第一次啟動：{_moment(first.provisioned_at, '佈建完成')}，{_moment(ready, '就緒')}"
                          f"（啟動器日誌：{log_facts(first.log)}）")
        try:
            if not self.check(*first_launch_checks(first, FIRST_TIMEOUT)) or first.url is None:
                return
            self.check(page_url_check(first, self.version))
            answers = {path: http_get(first.url + path) for path in ENDPOINTS}
            self.results["answers"] = {path: {"status": a.status, "seconds": a.seconds, "json": a.json()}
                                       for path, a in answers.items() if path != "/"}
            self.check(*endpoint_checks(answers, self.version, nvidia_driver))
        finally:
            stop(process, self.root)

        second, process = launch(self.root, "second", self.out, SECOND_TIMEOUT)
        self.results["second"] = asdict(second)
        self.facts.append(f"第二次啟動：{_moment(second.seconds if second.url else None, '就緒')}")
        try:
            health = http_get(second.url + "/api/v1/health") if second.url else None
            self.check(*second_launch_checks(second, SECOND_TIMEOUT, health))
        finally:
            stop(process, self.root)
        self.check(*provisioning_checks(self.root, uv_cache_existed, self.uv_cache))
        self.facts.append(tree_facts(self.root))

    def finish(self) -> bool:
        logs = self.root / "data" / "logs"
        if logs.is_dir():
            shutil.copytree(logs, self.out / "data-logs", dirs_exist_ok=True)
        self.results["checks"] = [asdict(check) for check in self.checks]
        self.results["facts"] = self.facts
        (self.out / "results.json").write_text(json.dumps(self.results, ensure_ascii=False, indent=2),
                                               encoding="utf-8")
        text = summary_markdown(self.version, self.checks, self.facts)
        (self.out / "summary.md").write_text(text, encoding="utf-8")
        step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if step_summary:
            with open(step_summary, "a", encoding="utf-8") as f:
                f.write(text)
        print(text, flush=True)
        return bool(self.checks) and all(check.ok for check in self.checks)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="乾淨 Windows 首次啟動（發布前固定流程第 4 步）")
    parser.add_argument("zip", type=Path, help="發布包，例如 Mimiji-v0.2.1.315-win64.zip")
    parser.add_argument("version", help="版本號，例如 v0.2.1.315")
    parser.add_argument("--sums", type=Path, required=True, help="同一個版本的 SHA256SUMS")
    parser.add_argument("--out", type=Path, required=True, help="放結果、視窗輸出與日誌的資料夾")
    args = parser.parse_args(argv)
    try:
        version = release_assets.check_tag(args.version)
    except ValueError as e:
        parser.error(str(e))
    if args.zip.name != release_assets.zip_name(version):
        parser.error(f"{args.zip.name} 不是 {version} 的發布包（應該是 {release_assets.zip_name(version)}）")
    if sys.platform != "win32":
        parser.error("要在 Windows 上執行")
    args.out.mkdir(parents=True, exist_ok=True)
    run = Run(args.zip.resolve(), version, args.sums.resolve(), args.out.resolve())
    try:
        run.go()
    except Exception as e:  # 腳本自己出錯也寫進結果，照樣附上日誌
        run.check(Check("腳本跑完", False, f"{type(e).__name__}: {e}"))
    return 0 if run.finish() else 1


if __name__ == "__main__":
    sys.exit(main())
