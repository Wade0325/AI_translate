from __future__ import annotations

import platform
import shutil
from collections.abc import Iterator
from pathlib import Path

from app.core.config import get_settings
from app.core.version import APP_VERSION
from app.transcription.local import device_menu, packages, weights
from app.transcription.local.cpu import Cpu
from app.transcription.local.provider import vram_notice
from app.services.environment_manifest import PACKAGES, package
from app.utils.binaries import ffmpeg_bin
from app.utils.commands import command_output

TITLE = "診斷資訊"

DIAGNOSED_PACKAGES = (*PACKAGES, "google-genai")

Line = tuple[str, str]


def report() -> str:
    return "\n".join([TITLE, *(f"- {label}：{value}" for label, value in lines())]) + "\n"


def lines() -> Iterator[Line]:
    settings = get_settings()
    yield "版本", APP_VERSION
    yield "執行模式", "免安裝模式" if settings.is_standalone else "Docker 模式"
    yield "作業系統", operating_system()
    yield "Python", platform.python_version()
    yield "套件", "、".join(f"{name} {package(name)['version'] or '未安裝'}"
                          for name in DIAGNOSED_PACKAGES)
    if settings.is_standalone:
        yield from local_transcription()
    else:
        yield "本機轉錄", "Docker 模式在主機的 GPU worker 轉錄，這裡看不到它的顯卡與模型權重"
    yield "ffmpeg", ffmpeg_version() or "找不到"
    if settings.is_standalone:
        yield "data 資料夾所在磁碟的剩餘空間", free_space(settings.data_path)


def free_space(folder: Path) -> str:
    try:
        return f"{shutil.disk_usage(folder).free / 1024 ** 3:.1f} GB"
    except OSError:
        return "讀不到"


def operating_system() -> str:
    system, version = platform.system(), platform.version()
    return f"{system} {release(system, platform.release(), version)}（{version}，{platform.machine()}）"


WINDOWS_11_FIRST_BUILD = 22000


def release(system: str, reported: str, version: str) -> str:
    """免安裝版的 Python 3.11 在 Windows 11 上回報 10（3.12 才修）。"""
    if system == "Windows" and reported == "10":
        build = version.split(".")[2:3]
        if build and build[0].isdigit() and int(build[0]) >= WINDOWS_11_FIRST_BUILD:
            return "11"
    return reported


def local_transcription() -> Iterator[Line]:
    yield "NVIDIA 驅動", weights.nvidia_driver_version() or "找不到 nvidia-smi"
    menu = device_menu.detect(None)
    if menu.gpu_problem is not None:
        yield "顯卡", menu.gpu_problem.problem
        if menu.gpu_problem.detail:
            yield "PyTorch 的錯誤", menu.gpu_problem.detail
    for option in menu.options:
        yield "裝置", option.label + (f"（{option.problem}）" if option.problem else "")
        notice = vram_notice(None, option.gpu) if option.gpu is not None and option.available else None
        if notice:
            yield "顯卡記憶體", notice
    yield "CPU", _cpu(menu.cpu)
    yield "預設裝置", menu.default.label if menu.default is not None else "沒有能用的裝置"
    if menu.default is not None:
        yield from local_packages()

    ready = {repo: weights.repo_is_ready(repo) for repo in weights.ALL_REPOS}
    for model, repos in weights.MODEL_REPOS.items():
        missing = [repo for repo in repos if not ready[repo]]
        label = f"模型權重 {model}" + ("（預設）" if model == weights.DEFAULT_LOCAL_MODEL else "（選用）")
        yield label, "已下載" if not missing else "缺少 " + "、".join(missing)


def _cpu(cpu: Cpu) -> str:
    memory = "記憶體查不到" if cpu.shown_memory_gb is None else f"Windows 看得到的記憶體 {cpu.shown_memory_gb:.1f} GB"
    return f"{cpu.name}，{memory}"


def local_packages() -> Iterator[Line]:
    every_package = dict.fromkeys(p for found in packages.MODEL_PACKAGES.values() for p in found)
    unavailable = [result for result in map(packages.check, every_package)
                   if isinstance(result, packages.PackageUnavailable)]
    problems = dict.fromkeys(map(weights.package_problem, unavailable))
    yield "本機模型的套件", "；".join(problems) or "都載入得了"
    for name, detail in dict.fromkeys((u.package, u.detail) for u in unavailable if u.detail):
        yield f"{name} 的錯誤", detail


def ffmpeg_version() -> str | None:
    output = command_output(ffmpeg_bin(), "-version")
    words = output.split(maxsplit=3) if output else []
    if words[:2] != ["ffmpeg", "version"] or len(words) < 3:
        return None
    return words[2]
