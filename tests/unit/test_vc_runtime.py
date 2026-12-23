"""沒裝 Microsoft Visual C++ 可轉散發套件（或太舊）的 Windows 電腦，本機轉錄說清楚原因與下一步（#304）。

免安裝版只附 vcruntime140*.dll，torch 要的 msvcp140.dll、vcomp140.dll 從 System32 載入。從
:func:`weights.detect_gpus` 觀察：torch 換成載入失敗的假 torch，System32 換成測試的資料夾。
啟動器（tools/launcher.cs）與 start.bat（tools/portable/start.py）在啟動伺服器前做同一個檢查：
三邊的清單、版本與連結要相同。
"""
import platform
import re
import sys
from pathlib import Path

import pytest

from app.core.error_codes import ErrorCode, describe
from app.transcription.local import device_menu, weights
from tests.support.fake_torch import DLL_LOAD_FAILED, torch_import_fails
from tools.portable import start

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "tools" / "launcher.cs"
STANDALONE_REQUIREMENTS = ROOT / "backend" / "requirements-standalone.txt"

MISSING = "PyTorch 載入失敗：這台電腦沒有 Microsoft Visual C++ 可轉散發套件"
INSTALL = "從 https://aka.ms/vc14/vc_redist.x64.exe 下載安裝後重新開啟 Mimiji，或改用 Gemini"


@pytest.fixture
def system32(monkeypatch, tmp_path) -> Path:
    """一台有 NVIDIA 驅動的 Windows 電腦，System32 一開始沒有 VC++ 可轉散發套件；torch 載入失敗。"""
    folder = tmp_path / "System32"
    folder.mkdir()
    (folder / "nvcuda.dll").write_bytes(b"")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(weights, "_system32", lambda: folder)
    monkeypatch.setattr(weights, "command_output", lambda *command: None)
    torch_import_fails(monkeypatch, DLL_LOAD_FAILED)
    return folder


def install(folder: Path, version: tuple[int, int] | None, monkeypatch) -> None:
    for dll in weights.VC_RUNTIME_DLLS:
        (folder / dll).write_bytes(b"")
    monkeypatch.setattr(weights, "_file_version", lambda path: (
        version if path == folder / "msvcp140.dll" else None))


class TestMissing:
    def test_missing_runtime_says_where_to_download_it(self, system32):
        gpu = weights.detect_gpus()

        assert gpu.reason == "torch_load_failed"
        assert gpu.message == f"{MISSING}，本機轉錄不能用，{INSTALL}"
        assert gpu.detail.startswith("OSError:")
        with pytest.raises(weights.LocalNotReady) as caught:
            device_menu.ensure_local_ready()
        assert describe(caught.value).code == ErrorCode.LOCAL_TORCH_LOAD_FAILED

    @pytest.mark.parametrize("dll", weights.VC_RUNTIME_DLLS)
    def test_each_dll_is_required(self, system32, monkeypatch, dll):
        install(system32, (14, 44), monkeypatch)
        (system32 / dll).unlink()

        assert weights.detect_gpus().problem == MISSING

    def test_without_nvidia_driver_it_says_what_is_missing_and_that_the_cpu_will_work(self, system32):
        # 沒有顯卡的電腦裝好 VC++ 之後就能用 CPU 轉錄（#406）：寫缺什麼，不再先說沒有顯卡
        (system32 / "nvcuda.dll").unlink()

        gpu = weights.detect_gpus()

        assert gpu.reason == "torch_load_failed"
        assert gpu.message == (
            f"{MISSING}，本機轉錄不能用，從 https://aka.ms/vc14/vc_redist.x64.exe 下載安裝後重新開啟 Mimiji，"
            "就能用 CPU 轉錄；或改用 Gemini")
        assert gpu.detail.startswith("OSError:")


class TestVersion:
    def test_old_runtime_says_both_versions(self, system32, monkeypatch):
        install(system32, (14, 29), monkeypatch)

        gpu = weights.detect_gpus()

        assert gpu.reason == "torch_load_failed"
        assert gpu.message == (
            "PyTorch 載入失敗：這台電腦的 Microsoft Visual C++ 可轉散發套件太舊（目前 14.29，"
            f"需要 14.38 以上），本機轉錄不能用，{INSTALL}")

    @pytest.mark.parametrize("version", [(14, 38), (14, 51), (15, 0)])
    def test_recent_runtime_is_not_blamed(self, system32, monkeypatch, version):
        install(system32, version, monkeypatch)

        assert weights.detect_gpus().problem == "PyTorch 載入失敗"

    def test_unreadable_version_is_not_called_old(self, system32, monkeypatch):
        install(system32, None, monkeypatch)

        assert weights.detect_gpus().problem == "PyTorch 載入失敗"

    def test_the_minimum_was_checked_for_the_shipped_torch(self):
        # 最低版本是照 torch 2.8.0+cu128（Windows）的 DLL 由 linker 14.38 連結查的：
        # 免安裝版換了 torch，就要重讀新版 DLL 的 PE 標頭，重訂 VC_RUNTIME_MIN_VERSION
        pinned = re.search(r"^torch==(\S+)", STANDALONE_REQUIREMENTS.read_text(encoding="utf-8"),
                           re.MULTILINE)
        assert pinned and pinned.group(1) == weights.VC_RUNTIME_TABLE_TORCH


class TestFileVersion:
    @pytest.mark.skipif(sys.platform != "win32", reason="要 Windows 的 version.dll")
    def test_reads_the_file_version_of_a_windows_executable(self):
        python = Path(sys.base_prefix) / "python.exe"

        assert weights._file_version(python) == sys.version_info[:2]

    @pytest.mark.skipif(sys.platform != "win32", reason="要 Windows 的 version.dll")
    def test_a_file_without_version_information_is_none(self, tmp_path):
        plain = tmp_path / "msvcp140.dll"
        plain.write_bytes(b"not a PE file")

        assert weights._file_version(plain) is None

    def test_other_platforms_do_not_read_it(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "linux")

        assert weights._file_version(tmp_path / "msvcp140.dll") is None


def test_other_platforms_never_blame_the_runtime(monkeypatch, tmp_path):
    # Docker 模式的 GPU worker 是 Linux
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(weights, "_system32", lambda: tmp_path)

    assert weights._vc_runtime_problem() is None


class TestLauncherAgrees:
    """啟動器在伺服器啟動前提示，轉錄頁在 torch 載入失敗後說明：兩邊看的東西要一樣。"""

    source = LAUNCHER.read_text(encoding="utf-8")

    def test_same_dlls(self):
        listed = re.search(r"VcRuntimeDlls = \{([^}]*)\}", self.source)
        assert listed
        assert tuple(re.findall(r'"([^"]+)"', listed.group(1))) == weights.VC_RUNTIME_DLLS

    def test_same_minimum_version(self):
        major = re.search(r"const int VcRuntimeMinMajor = (\d+);", self.source)
        minor = re.search(r"const int VcRuntimeMinMinor = (\d+);", self.source)
        assert major and minor
        assert (int(major.group(1)), int(minor.group(1))) == weights.VC_RUNTIME_MIN_VERSION

    def test_same_download_link(self):
        assert f'const string VcRedistUrl = "{weights.VC_REDIST_URL}";' in self.source


class TestStartBatAgrees:
    """start.bat（bin\\start.py）在佈建前做和啟動器一樣的提示。它只用標準函式庫（這時還沒佈建，
    不能 import 後端），所以自己寫一份：清單、版本、連結與給使用者看的原因都要和這裡相同。"""

    def test_same_dlls_minimum_and_link(self):
        assert start.VC_RUNTIME_DLLS == weights.VC_RUNTIME_DLLS
        assert start.VC_RUNTIME_MIN_VERSION == weights.VC_RUNTIME_MIN_VERSION
        assert start.VC_REDIST_URL == weights.VC_REDIST_URL

    def test_same_system32(self, monkeypatch):
        monkeypatch.setenv("SystemRoot", r"D:\Windows")

        assert start.system_folder() == weights._system32()

    @pytest.mark.parametrize("nvidia", [True, False], ids=["nvidia_driver", "no_nvidia_driver"])
    @pytest.mark.parametrize("installed, version", [
        ((), None),
        (("msvcp140.dll",), (14, 44)),
        (("msvcp140.dll", "vcomp140.dll"), (14, 29)),
        (("msvcp140.dll", "vcomp140.dll"), (14, 38)),
        (("msvcp140.dll", "vcomp140.dll"), None),
    ])
    def test_same_reason(self, system32, monkeypatch, installed, version, nvidia):
        # 有沒有 NVIDIA 驅動都一樣：用 CPU 轉錄也要這些 DLL（#412）
        if not nvidia:
            (system32 / "nvcuda.dll").unlink()
        for dll in installed:
            (system32 / dll).write_bytes(b"")

        def file_version(path: Path) -> tuple[int, int] | None:
            return version if path == system32 / "msvcp140.dll" else None
        monkeypatch.setattr(weights, "_file_version", file_version)

        assert start.vc_runtime_problem(system32, file_version) == weights._vc_runtime_problem()

    @pytest.mark.skipif(sys.platform != "win32", reason="要 Windows 的 version.dll")
    def test_same_file_version(self, tmp_path):
        python = Path(sys.base_prefix) / "python.exe"
        plain = tmp_path / "msvcp140.dll"
        plain.write_bytes(b"not a PE file")

        assert start.file_version(python) == weights._file_version(python) == sys.version_info[:2]
        assert start.file_version(plain) is None
