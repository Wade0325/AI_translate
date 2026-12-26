import re
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from app.core.config import Settings
from tools import portable_zip

ROOT = Path(__file__).resolve().parents[2]

RUNTIME_DIR_FIELDS = ("temp_uploads_dir", "vad_artifacts_dir", "audio_store_dir")


def _runtime_dirs() -> list[str]:
    return [Settings.model_fields[name].default for name in RUNTIME_DIR_FIELDS]


def _dockerignore_patterns() -> list[str]:
    text = (ROOT / "backend" / ".dockerignore").read_text(encoding="utf-8-sig")
    lines = (line.strip() for line in text.splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def _build_script() -> str:
    return (ROOT / "build_release.ps1").read_text(encoding="utf-8-sig")


def _release_backend_files() -> list[str]:
    paths = portable_zip.backend_paths(_build_script())
    listed = subprocess.run(["git", "ls-files", "-z", "--", *paths], cwd=ROOT,
                            capture_output=True, check=True).stdout
    files = [name for name in listed.decode("utf-8").split("\0") if name]
    assert files, f"後端白名單在 git 裡沒有任何檔案：{paths}"
    return files


def test_runtime_dir_names_come_from_config():
    assert _runtime_dirs() == ["temp_uploads", "vad_artifacts", "audio_store"]


@pytest.mark.parametrize("field", RUNTIME_DIR_FIELDS)
def test_backend_dockerignore_excludes_runtime_dir(field):
    name = Settings.model_fields[field].default
    patterns = _dockerignore_patterns()
    accepted = {name, f"{name}/", f"/{name}", f"/{name}/", f"**/{name}", f"**/{name}/"}
    assert accepted & set(patterns), f"backend/.dockerignore 沒有排除 {name}/"
    reincluded = [p for p in patterns if p.startswith("!") and name in p]
    assert not reincluded, f"backend/.dockerignore 又把 {name} 加回來：{reincluded}"


@pytest.mark.parametrize("field", RUNTIME_DIR_FIELDS)
def test_release_package_takes_nothing_from_runtime_dir(field):
    name = Settings.model_fields[field].default
    inside = [f for f in _release_backend_files() if name in PurePosixPath(f).parts]
    assert not inside, f"build_release.ps1 的後端白名單會把 {name} 裡的檔案打包：{inside}"


def test_release_backend_files_have_no_runtime_data():
    leaked = {f: reason for f in _release_backend_files()
              if (reason := portable_zip.runtime_data(f))}
    assert not leaked, f"build_release.ps1 的後端白名單會打包這些執行期資料：{leaked}"


def test_release_backend_comes_from_git_archive_of_the_whitelist():
    script = _build_script()
    assert re.search(r"^git -C \$Root archive .* HEAD -- \$BackendPaths$", script, re.M), (
        "build_release.ps1 的後端要用 git archive 取 $BackendPaths 已 commit 的版本")
    assert not re.search(r'Join-Path \$Root "backend"', script), (
        "build_release.ps1 又從工作目錄取 backend/：後端只能從 git archive 取")


@pytest.mark.parametrize("field", RUNTIME_DIR_FIELDS)
def test_portable_zip_check_rejects_runtime_dir(field):
    name = Settings.model_fields[field].default
    assert name in portable_zip.RUNTIME_DIRS, (
        f"tools/portable_zip.py 的 RUNTIME_DIRS 沒有 {name}：CI 檢查 zip 時認不出來")


@pytest.mark.parametrize("field", RUNTIME_DIR_FIELDS)
def test_ci_plants_runtime_dir_before_building(field):
    name = Settings.model_fields[field].default
    planted = [p for p in portable_zip.PLANTED if p.startswith(f"backend/{name}/")]
    assert planted, (
        f"tools/portable_zip.py 的 PLANTED 沒有 backend/{name}/ 底下的檔案：CI 建置前沒放，"
        "排除清單漏掉它也不會紅燈")
