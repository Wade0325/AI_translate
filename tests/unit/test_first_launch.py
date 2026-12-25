"""乾淨 Windows 首次啟動（tools/first_launch.py，發布前固定流程第 4 步，ADR 0012）的判斷。

真的啟動要在 Windows 上解壓發布包、下載約 3.5 GB，由「發測試版」與它的試跑在 GitHub 的 runner 上跑
（.github/workflows/first-launch.yml）；這裡測不碰 Windows 的部分：乾淨的環境變數、從視窗輸出與日誌讀出的事、
每一項檢查的判斷與摘要，以及它認得的字和啟動器（tools/launcher.cs）印的相同。
"""
import hashlib
from pathlib import Path

import pytest

from tools import first_launch
from tools.first_launch import Answer, Check, Launch

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = (ROOT / "tools" / "launcher.cs").read_text(encoding="utf-8")
VERSION = "v0.2.1.315"
ZIP = f"Mimiji-{VERSION}-win64.zip"


class TestCleanEnv:
    ENVIRON = {
        "SYSTEMROOT": r"C:\Windows",
        "LOCALAPPDATA": r"C:\Users\runneradmin\AppData\Local",
        "USERPROFILE": r"C:\Users\runneradmin",
        "TEMP": r"C:\Users\runneradmin\AppData\Local\Temp",
        "Path": r"C:\hostedtoolcache\windows\Python\3.11.9\x64;C:\Program Files\Git\bin",
        "PYTHONPATH": r"C:\somewhere",
        "PYTHONHOME": r"C:\Python311",
        "UV_CACHE_DIR": r"D:\uv",
        "PIP_INDEX_URL": "https://example.invalid/simple",
        "VIRTUAL_ENV": r"C:\venv",
        "CONDA_PREFIX": r"C:\conda",
        "HF_HOME": r"D:\hf",
        "HUGGINGFACE_HUB_CACHE": r"D:\hf\hub",
    }

    def test_path_has_only_the_windows_folders(self):
        env = first_launch.clean_env(self.ENVIRON)
        assert env["PATH"].split(";") == [
            r"C:\Windows\system32", r"C:\Windows", r"C:\Windows\System32\Wbem",
            r"C:\Windows\System32\WindowsPowerShell\v1.0", r"C:\Users\runneradmin\AppData\Local\Microsoft\WindowsApps",
        ]
        # Windows 的名稱不分大小寫：原本的 Path 不能和新的 PATH 並存
        assert [key for key in env if key.upper() == "PATH"] == ["PATH"]

    def test_drops_python_uv_pip_conda_and_hugging_face_settings(self):
        env = first_launch.clean_env(self.ENVIRON)
        for key in ("PYTHONPATH", "PYTHONHOME", "UV_CACHE_DIR", "PIP_INDEX_URL", "VIRTUAL_ENV", "CONDA_PREFIX",
                    "HF_HOME", "HUGGINGFACE_HUB_CACHE"):
            assert key not in env
        for key in ("SYSTEMROOT", "LOCALAPPDATA", "USERPROFILE", "TEMP"):
            assert env[key] == self.ENVIRON[key]

    def test_does_not_open_a_browser(self):
        assert first_launch.clean_env(self.ENVIRON)["AIT_LAUNCHER_NO_BROWSER"] == "1"

    def test_reads_the_windows_folder_whatever_the_case(self):
        env = first_launch.clean_env({"SystemRoot": r"D:\Win"})
        assert env["PATH"].split(";")[0] == r"D:\Win\system32"


class TestLauncherText:
    """認得的字要和啟動器印的相同：改了啟動器的訊息時，這裡會先失敗。"""

    def test_window_messages(self):
        assert f'Log.Info(" {first_launch.PROVISION_BANNER}' in LAUNCHER
        assert f'Log.Info("{first_launch.PROVISION_DONE}。");' in LAUNCHER
        assert 'Log.Info("伺服器已就緒：" + pageUrl);' in LAUNCHER
        assert 'return baseUrl + "/?v=" + Uri.EscapeDataString(version);' in LAUNCHER
        assert '"http://127.0.0.1:{0}", port' in LAUNCHER

    def test_log_details(self):
        assert '"伺服器在 {0:0} 秒後就緒"' in LAUNCHER
        assert '"uv 結束，代碼 {0}，花了 {1:0} 秒；可用空間：{2}"' in LAUNCHER

    def test_browser_switch(self):
        assert 'GetEnvironmentVariable("AIT_LAUNCHER_NO_BROWSER") == "1"' in LAUNCHER


class TestReadConsole:
    def test_first_start(self):
        launch = Launch("first")
        first_launch.read_console(launch, " 首次啟動：正在下載執行環境（約 3.5 GB，含 PyTorch）\nDownloading torch", 3)
        assert launch.provisioning and launch.provisioned_at is None and launch.url is None
        first_launch.read_console(launch, "…\n執行環境佈建完成。\n正在啟動 Mimiji 伺服器 (port 8000) ...", 117.06)
        assert launch.provisioned_at == 117.1
        first_launch.read_console(launch, "執行環境佈建完成。\n伺服器已就緒：http://127.0.0.1:8000\n", 131)
        # 佈建完成的時間記第一次看到的
        assert launch.provisioned_at == 117.1 and launch.url == "http://127.0.0.1:8000"

    def test_second_start_does_not_provision(self):
        launch = Launch("second")
        first_launch.read_console(launch, "正在啟動 Mimiji 伺服器 (port 8000) ...\n伺服器已就緒：http://127.0.0.1:8000", 5)
        assert not launch.provisioning and launch.provisioned_at is None and launch.url == "http://127.0.0.1:8000"

    def test_address_carries_the_version(self):
        # 平常在瀏覽器打開的是印出來的整個網址（#379），API 接在不帶版本號的後面問
        launch = Launch("first")
        first_launch.read_console(launch, f"伺服器已就緒：http://127.0.0.1:8001/?v={VERSION}\r\n關閉此視窗即停止 Mimiji。", 5)
        assert launch.url == "http://127.0.0.1:8001"
        assert launch.page_url == f"http://127.0.0.1:8001/?v={VERSION}"

    def test_launcher_log(self):
        text = ("[2026-12-07 12:00:01] uv 結束，代碼 0，花了 116 秒；可用空間：C:\\ 剩 18.2 GB\n"
                "[2026-12-07 12:00:15] 伺服器在 14 秒後就緒\n[2026-12-07 12:05:00] 伺服器在 5 秒後就緒\n")
        log = first_launch.read_launcher_log(text)
        assert log == {"uv": ["代碼 0，116 秒"], "ready": ["14 秒", "5 秒"]}
        assert first_launch.log_facts(log) == "uv 代碼 0，116 秒；伺服器 14 秒、5 秒就緒"

    def test_launcher_log_without_details(self):
        assert first_launch.log_facts({"uv": [], "ready": []}) == "uv 沒有紀錄；伺服器沒有就緒的紀錄"


class TestSums:
    def _files(self, tmp_path: Path, listed: str | None = None) -> tuple[Path, Path]:
        zip_path = tmp_path / ZIP
        zip_path.write_bytes(b"package")
        digest = hashlib.sha256(b"package").hexdigest()
        sums = tmp_path / "SHA256SUMS"
        sums.write_text(listed if listed is not None else f"{digest}  {ZIP}\n", encoding="ascii")
        return zip_path, sums

    def test_matches(self, tmp_path):
        check = first_launch.sums_check(*self._files(tmp_path))
        assert check.ok and check.detail == hashlib.sha256(b"package").hexdigest()

    def test_different(self, tmp_path):
        check = first_launch.sums_check(*self._files(tmp_path, f"{'0' * 64}  {ZIP}\n"))
        assert not check.ok and "SHA256SUMS 寫 " + "0" * 64 in check.detail

    def test_not_listed(self, tmp_path):
        check = first_launch.sums_check(*self._files(tmp_path, f"{'0' * 64}  other.zip\n"))
        assert not check.ok and check.detail == f"SHA256SUMS 沒有列出 {ZIP}"

    def test_malformed(self, tmp_path):
        assert not first_launch.sums_check(*self._files(tmp_path, "not a sums file\n")).ok


class TestLaunchChecks:
    def test_first_start_that_provisions_and_gets_ready(self):
        launch = Launch("first", seconds=131.0, provisioning=True, provisioned_at=117.1, url="http://127.0.0.1:8000")
        assert first_launch.first_launch_checks(launch, 1800) == [
            Check("第一次啟動：首次佈建", True, "117 秒佈建完成"),
            Check("第一次啟動：伺服器就緒", True, "131 秒就緒"),
        ]

    @pytest.mark.parametrize("page_url, ok", [
        (f"http://127.0.0.1:8000/?v={VERSION}", True),
        ("http://127.0.0.1:8000/?v=dev", False),  # 發布包裡的版本號讀不到
        ("http://127.0.0.1:8000", False),
    ])
    def test_address_of_the_page(self, page_url, ok):
        launch = Launch("first", seconds=131.0, url="http://127.0.0.1:8000", page_url=page_url)
        assert first_launch.page_url_check(launch, VERSION) == Check("第一次啟動：網址帶著版本號", ok, page_url)

    def test_first_start_that_times_out(self):
        launch = Launch("first", seconds=1801.0, provisioning=True, timed_out=True)
        checks = first_launch.first_launch_checks(launch, 1800)
        assert [check.ok for check in checks] == [False, False]
        assert checks[1].detail == "30 分鐘內沒有就緒，停掉了"

    def test_first_start_whose_launcher_exits(self):
        launch = Launch("first", seconds=42.0, provisioning=True, exit_code=2)
        checks = first_launch.first_launch_checks(launch, 1800)
        assert checks[0] == Check("第一次啟動：首次佈建", False, "啟動器在第 42 秒結束了（代碼 2），還沒就緒")

    def test_first_start_that_does_not_provision(self):
        # 發布包裡已經有佈建完成的標記之類：乾淨的電腦第一次啟動一定要佈建
        launch = Launch("first", seconds=5.0, url="http://127.0.0.1:8000")
        checks = first_launch.first_launch_checks(launch, 1800)
        assert checks[0] == Check("第一次啟動：首次佈建", False, "視窗沒有印出首次佈建的提示")
        assert checks[1].ok

    def test_second_start(self):
        launch = Launch("second", seconds=5.0, url="http://127.0.0.1:8000")
        checks = first_launch.second_launch_checks(launch, 300, Answer(200))
        assert checks == [
            Check("第二次啟動：沒有重新佈建", True, "沒有佈建"),
            Check("第二次啟動：伺服器就緒", True, "5 秒就緒，health 回 HTTP 200"),
        ]

    def test_second_start_that_provisions_again(self):
        launch = Launch("second", seconds=90.0, provisioning=True, provisioned_at=80.0, url="http://127.0.0.1:8000")
        assert not first_launch.second_launch_checks(launch, 300, Answer(200))[0].ok

    def test_second_start_whose_health_fails(self):
        launch = Launch("second", seconds=5.0, url="http://127.0.0.1:8000")
        assert not first_launch.second_launch_checks(launch, 300, Answer(None))[1].ok
        assert not first_launch.second_launch_checks(Launch("second", exit_code=1), 300, None)[1].ok


def _answers() -> dict[str, Answer]:
    return {
        "/api/v1/health": Answer(200, "application/json", b'{"status":"ok"}'),
        "/api/v1/version": Answer(200, "application/json", f'{{"version":"{VERSION}"}}'.encode()),
        "/api/v1/providers": Answer(200, "application/json", b'[{"id":"google"},{"id":"local"}]'),
        "/api/v1/setting/local-models/status": Answer(200, "application/json", b'{"standalone":true}'),
        "/api/v1/setting/local-models/readiness": Answer(
            200, "application/json",
            '{"checked":true,"ready":false,"reason":"missing_weights","message":"本機模型權重尚未下載完成",'
            '"devices":[{"id":"cpu","kind":"cpu","label":"CPU｜AMD EPYC 7763","available":true}],'
            '"default_device":"cpu"}'.encode()),
        "/api/v1/diagnostics": Answer(200, "application/json", f'{{"text":"- 版本：{VERSION}"}}'.encode()),
        "/": Answer(200, "text/html; charset=utf-8", b'<!DOCTYPE html><body><div id="root"></div></body>'),
    }


class TestEndpointChecks:
    def test_all_good(self):
        checks = first_launch.endpoint_checks(_answers(), VERSION, nvidia_driver=False)
        assert [check.name for check in checks] == [
            "health", "版本號是這一版", "供應商清單", "本機模型的狀態（免安裝模式）", "本機轉錄的 readiness", "診斷資訊", "首頁"]
        assert all(check.ok for check in checks), checks

    def _failed(self, answers: dict[str, Answer], nvidia_driver: bool = False) -> list[str]:
        return [check.name for check in first_launch.endpoint_checks(answers, VERSION, nvidia_driver) if not check.ok]

    def test_another_version(self):
        answers = _answers()
        answers["/api/v1/version"] = Answer(200, "application/json", b'{"version":"dev"}')
        assert self._failed(answers) == ["版本號是這一版"]

    def test_readiness_says_what_it_should_be_only_when_it_fails(self):
        passed = next(c for c in first_launch.endpoint_checks(_answers(), VERSION, False) if "readiness" in c.name)
        assert passed.detail == "HTTP 200，原因 missing_weights：本機模型權重尚未下載完成"

    @pytest.mark.parametrize("reason", ["torch_load_failed", "no_gpu"])
    def test_without_a_gpu_the_cpu_must_be_usable(self, reason):
        # 沒有顯卡的電腦也能用 CPU 轉錄（#406）：只差模型權重。PyTorch 載入失敗、或連 CPU 都不能用（例如記憶體
        # 總量低於門檻，原因照舊是 no_gpu）都不算過
        answers = _answers()
        answers["/api/v1/setting/local-models/readiness"] = Answer(
            200, "application/json", f'{{"checked":true,"ready":false,"reason":"{reason}","message":"x"}}'.encode())
        assert self._failed(answers) == ["本機轉錄的 readiness"]
        failed = next(c for c in first_launch.endpoint_checks(answers, VERSION, False) if "readiness" in c.name)
        assert failed.detail == f"HTTP 200，原因 {reason}：x（沒有 NVIDIA 驅動，應該是 missing_weights）"
        # 有 NVIDIA 驅動的機器：原因不固定，只要有查
        assert self._failed(answers, nvidia_driver=True) == []

    def test_not_standalone(self):
        answers = _answers()
        answers["/api/v1/setting/local-models/status"] = Answer(200, "application/json", b'{"standalone":false}')
        assert self._failed(answers) == ["本機模型的狀態（免安裝模式）"]

    def test_home_that_is_not_the_app(self):
        answers = _answers()
        answers["/"] = Answer(200, "application/json", b'{"detail":"Not Found"}')
        assert self._failed(answers) == ["首頁"]

    def test_server_errors_and_missing_answers(self):
        answers = _answers()
        answers["/api/v1/providers"] = Answer(500, "application/json", b'{"detail":"x"}')
        del answers["/api/v1/diagnostics"]
        assert self._failed(answers) == ["供應商清單", "診斷資訊"]
        diagnostics = next(c for c in first_launch.endpoint_checks(answers, VERSION, False) if c.name == "診斷資訊")
        assert diagnostics.detail.startswith("沒有問")


class TestProvisioningChecks:
    def _root(self, tmp_path: Path, *, sentinel: bool = True, leftovers: tuple[str, ...] = ()) -> Path:
        root = tmp_path / "Mimiji"
        torch_lib = root / "runtime" / "Lib" / "site-packages" / "torch" / "lib"
        torch_lib.mkdir(parents=True)
        (torch_lib / "torch_cpu.dll").write_bytes(b"dll")
        if sentinel:
            (root / "runtime" / ".provisioned").write_text("2026-12-07T12:00:00", encoding="utf-8")
        for leftover in leftovers:
            path = root / leftover
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix:
                path.write_bytes(b"x")
            else:
                path.mkdir()
        return root

    def test_clean(self, tmp_path):
        checks = first_launch.provisioning_checks(self._root(tmp_path), False, tmp_path / "uv" / "cache")
        assert [check.name for check in checks] == [
            "佈建完成的標記", "刪掉下載的 torch", "清掉 uv 的下載快取", "刪掉 torch 的靜態庫", "uv 沒有在 %LOCALAPPDATA% 留下快取"]
        assert all(check.ok for check in checks), checks

    def test_leftovers(self, tmp_path):
        root = self._root(tmp_path, sentinel=False, leftovers=(
            "runtime/downloads", "runtime/uv-cache", "runtime/Lib/site-packages/torch/lib/dnnl.lib"))
        uv_cache = tmp_path / "uv" / "cache"
        uv_cache.mkdir(parents=True)
        failed = [check for check in first_launch.provisioning_checks(root, False, uv_cache) if not check.ok]
        assert [check.name for check in failed] == [
            "佈建完成的標記", "刪掉下載的 torch", "清掉 uv 的下載快取", "刪掉 torch 的靜態庫", "uv 沒有在 %LOCALAPPDATA% 留下快取"]
        assert "dnnl.lib" in failed[3].detail

    def test_uv_cache_the_runner_already_had_is_not_checked(self, tmp_path):
        uv_cache = tmp_path / "uv" / "cache"
        uv_cache.mkdir(parents=True)
        names = [check.name for check in first_launch.provisioning_checks(self._root(tmp_path), True, uv_cache)]
        assert "uv 沒有在 %LOCALAPPDATA% 留下快取" not in names


class TestSummary:
    def test_all_passed(self):
        text = first_launch.summary_markdown(VERSION, [Check("health", True, "HTTP 200")], ["第二次啟動：5.0 秒就緒"])
        assert text.startswith(f"## 乾淨 Windows 首次啟動：Mimiji {VERSION}\n\n全部通過（1 項）\n")
        assert "| health | 通過 | HTTP 200 |" in text
        assert "- 第二次啟動：5.0 秒就緒" in text
        assert "這一步看不到的：runner 已經裝了 VC++ 可轉散發套件、即時防毒是關的、沒有顯卡" in text

    def test_failures_stand_out_and_details_do_not_break_the_table(self):
        checks = [Check("health", True), Check("首頁", False, "HTTP 500 | 壞了\n第二行")]
        text = first_launch.summary_markdown(VERSION, checks, [])
        assert "1 項沒過（共 2 項）" in text
        assert "| 首頁 | **沒過** | HTTP 500 \\| 壞了 第二行 |" in text


class TestCli:
    def test_rejects_versions_that_are_not_a_package(self, tmp_path, capsys):
        with pytest.raises(SystemExit) as exit_info:
            first_launch.main([str(tmp_path / "Mimiji-v0.2.0-win64.zip"), "v0.2.0", "--sums", "x", "--out", "y"])
        assert exit_info.value.code == 2
        assert "vA.B.C.N" in capsys.readouterr().err

    def test_rejects_a_zip_of_another_version(self, tmp_path, capsys):
        with pytest.raises(SystemExit):
            first_launch.main([str(tmp_path / "Mimiji-v0.2.1.314-win64.zip"), VERSION, "--sums", "x", "--out", "y"])
        assert f"不是 {VERSION} 的發布包（應該是 {ZIP}）" in capsys.readouterr().err

    @pytest.mark.skipif(first_launch.sys.platform == "win32", reason="Windows 上會真的去啟動")
    def test_needs_windows(self, tmp_path, capsys):
        with pytest.raises(SystemExit):
            first_launch.main([str(tmp_path / ZIP), VERSION, "--sums", "x", "--out", str(tmp_path / "out")])
        assert "要在 Windows 上執行" in capsys.readouterr().err
        assert not (tmp_path / "out").exists()
