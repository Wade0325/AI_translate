"""-langversion:5 擋下內建 csc 不支援的語法"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from tools import portable_zip

ROOT = Path(__file__).resolve().parents[2]
BUILD_SCRIPT = ROOT / "build_release.ps1"
LAUNCHER_SOURCE = ROOT / "tools" / "launcher.cs"
ICON = ROOT / "tools" / "portable" / "mimiji.ico"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
WINDOWS = sys.platform == "win32"

# 輸出都寫成 UTF-8 的檔案：Windows PowerShell 5.1 印到 stdout 時用系統碼頁，中文的錯誤訊息會變亂碼
HARNESS = r"""
param($BuildScript, $InputFile, $OutputFile, $SourceVersion, $SourceFile)
$ErrorActionPreference = "Stop"
$ast = [System.Management.Automation.Language.Parser]::ParseFile($BuildScript, [ref]$null, [ref]$null)
$isFunction = { param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }
foreach ($fn in $ast.FindAll($isFunction, $true)) {
    if (@("ConvertTo-FileVersion", "New-VersionInfoSource") -contains $fn.Name) {
        . ([scriptblock]::Create($fn.Extent.Text))
    }
}
$utf8 = New-Object Text.UTF8Encoding $false
$lines = foreach ($version in [IO.File]::ReadAllLines($InputFile, $utf8)) {
    try { ConvertTo-FileVersion $version } catch { "ERROR " + $_.Exception.Message }
}
[IO.File]::WriteAllLines($OutputFile, [string[]]@($lines), $utf8)
[IO.File]::WriteAllText($SourceFile, (New-VersionInfoSource $SourceVersion), (New-Object Text.UTF8Encoding $true))
"""

FILE_VERSIONS = [
    ("v0.2.1.315", "0.2.1.315"),
    ("v0.2.0.65534", "0.2.0.65534"),
    ("v1.2.3.4", "1.2.3.4"),
    ("v0.1.0", "0.1.0.0"),
    ("v0.1.0-rc.1", "0.1.0.0"),
    ("v0.1.0-beta.1", "0.1.0.0"),
    ("v1.2.3+build.5", "1.2.3.0"),
    ("0.2.3", "0.2.3.0"),
    ("V1.2.3", "1.2.3.0"),
    ("v01.002.0003", "1.2.3.0"),
    ("v65534.0.1", "65534.0.1.0"),
    ("dev", "0.0.0.0"),
    ("ci", "0.0.0.0"),
    ("v1.2", "0.0.0.0"),
    ("v1.2.3.4.5", "0.0.0.0"),
    ("v1.2.3rc1", "0.0.0.0"),
    ("v１.2.3", "0.0.0.0"),
]
TOO_LARGE = ["v65535.0.0", "v1.2.9999999999", "v0.2.1.65535"]


def _powershell() -> str | None:
    # Windows 先找 powershell.exe（5.1）：發版建置用的是它，不是 pwsh
    return shutil.which("powershell") or shutil.which("pwsh")


def _run_harness(tmp_path: Path, versions: list[str], source_version: str) -> tuple[list[str], Path]:
    shell = _powershell()
    if shell is None:
        pytest.skip("沒有 PowerShell")
    harness = tmp_path / "harness.ps1"
    harness.write_text(HARNESS, encoding="utf-8-sig")
    inputs, outputs, source = tmp_path / "versions.txt", tmp_path / "file-versions.txt", tmp_path / "version.cs"
    inputs.write_text("\n".join(versions) + "\n", encoding="utf-8")
    cmd = [shell, "-NoProfile", "-NonInteractive"]
    if os.name == "nt":
        cmd += ["-ExecutionPolicy", "Bypass"]
    cmd += ["-File", str(harness), str(BUILD_SCRIPT), str(inputs), str(outputs), source_version, str(source)]
    # 不沿用 PSModulePath：見 test_build_release_download.py
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    result = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace",
                            env=env, timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return outputs.read_text(encoding="utf-8").splitlines(), source


class TestFileVersion:
    def test_versions_become_four_numbers(self, tmp_path):
        found, _ = _run_harness(tmp_path, [v for v, _ in FILE_VERSIONS], "dev")

        assert list(zip([v for v, _ in FILE_VERSIONS], found, strict=True)) == FILE_VERSIONS

    @pytest.mark.parametrize("version", TOO_LARGE)
    def test_numbers_too_large_stop_the_build(self, tmp_path, version):
        (found,), _ = _run_harness(tmp_path, [version], "dev")

        assert found.startswith("ERROR ")
        assert "65534" in found

    def test_source_has_the_numbers_and_the_whole_version(self, tmp_path):
        _, source = _run_harness(tmp_path, ["dev"], "v0.2.1.315")

        text = source.read_text(encoding="utf-8-sig")
        assert '[assembly: System.Reflection.AssemblyVersion("0.2.1.315")]' in text
        assert '[assembly: System.Reflection.AssemblyFileVersion("0.2.1.315")]' in text
        assert '[assembly: System.Reflection.AssemblyInformationalVersion(@"v0.2.1.315")]' in text

    def test_quote_in_version_stays_inside_the_string(self, tmp_path):
        _, source = _run_harness(tmp_path, ["dev"], 'v1"x')

        assert '(@"v1""x")]' in source.read_text(encoding="utf-8-sig")


def _icon_sizes(data: bytes) -> list[int]:
    """寬度寫 0 的是 256"""
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind) == (0, 1), "不是 ICO 檔"
    sizes = []
    for i in range(count):
        width, height, _, _, _, _, size, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
        assert width == height
        assert offset + size <= len(data)
        sizes.append(width or 256)
    return sizes


def test_icon_has_the_sizes_windows_uses():
    assert {16, 32, 48, 256} <= set(_icon_sizes(ICON.read_bytes()))


def _has_compiler() -> bool:
    if WINDOWS:
        return CSC.is_file()
    return shutil.which("mcs") is not None


@pytest.mark.skipif(not _has_compiler(), reason="沒有 C# 編譯器（Windows 內建 csc，或 Mono）")
def test_compiled_launcher_shows_name_version_and_icon(tmp_path):
    _, source = _run_harness(tmp_path, ["dev"], "v0.1.0-rc.1")
    exe = tmp_path / "Mimiji.exe"
    if WINDOWS:
        cmd = [str(CSC), "/nologo", "/optimize", f"/win32icon:{ICON}", f"/out:{exe}", str(LAUNCHER_SOURCE),
               str(source)]
    else:
        cmd = ["mcs", "-langversion:5", "-optimize", f"-win32icon:{ICON}", f"-out:{exe}", str(LAUNCHER_SOURCE),
               str(source)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    if not WINDOWS:
        return

    info = portable_zip.read_exe_info(exe)

    assert info is not None
    assert info.strings["ProductName"] == "Mimiji"
    assert info.strings["FileDescription"] == "Mimiji"
    assert info.strings["ProductVersion"] == "v0.1.0-rc.1"
    assert info.strings["FileVersion"] == info.file_version == "0.1.0.0"
    assert info.strings["LegalCopyright"] in (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert info.strings["OriginalFilename"] == "Mimiji.exe"
    assert info.icons >= 1
    assert portable_zip.exe_problems(info, "Mimiji/Mimiji.exe", "v0.1.0-rc.1") == []
