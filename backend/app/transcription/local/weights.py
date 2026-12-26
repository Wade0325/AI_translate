from __future__ import annotations

import json
import os
import platform
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Callable, TypeVar

from app.core.config import get_settings
from app.transcription.local.displays import PciLocation
from app.utils.commands import command_output
from app.utils.logger import setup_logger

if TYPE_CHECKING:
    from app.transcription.local.packages import Package, PackageUnavailable

logger = setup_logger(__name__)
T = TypeVar("T")

os.environ.setdefault("HF_HOME", get_settings().hf_home)

MOSS_MODEL_ID = "OpenMOSS-Team/MOSS-Transcribe-Diarize"
DIARIZATION_MODEL_ID = "microsoft/VibeVoice-ASR-HF"
ASR_MODEL_ID = "Qwen/Qwen3-ASR-1.7B-hf"
ALIGNER_MODEL_ID = "Qwen/Qwen3-ForcedAligner-0.6B-hf"
CAMPPLUS_MODEL_ID = "funasr/campplus"

# MOSS 要與固定 commit 的 moss-transcribe-diarize 套件對齊
REPO_REVISIONS = {
    MOSS_MODEL_ID: "704aa4a9c304e8520be88901e0d1960158ef5b15",
    ALIGNER_MODEL_ID: "c07281df297b9905d24a508279258cccf987a064",
    ASR_MODEL_ID: "bcd2b5b7f32b480ab5790554cfa8347f246a14f3",
    DIARIZATION_MODEL_ID: "f22241c2062b3b25272bf117397e03d73381037a",
    CAMPPLUS_MODEL_ID: "e4b6ede7ce16997aff4ae69fbca1f0175e2afede",
}

MOSS_ALIGN = "moss-align"
MOSS_QWEN = "moss-qwen3-asr"
VIBEVOICE_QWEN = "vibevoice-qwen3-asr"
DEFAULT_LOCAL_MODEL = MOSS_ALIGN

MODEL_REPOS = {
    MOSS_ALIGN: (MOSS_MODEL_ID, ALIGNER_MODEL_ID, CAMPPLUS_MODEL_ID),
    MOSS_QWEN: (MOSS_MODEL_ID, ASR_MODEL_ID, ALIGNER_MODEL_ID, CAMPPLUS_MODEL_ID),
    VIBEVOICE_QWEN: (DIARIZATION_MODEL_ID, ASR_MODEL_ID, ALIGNER_MODEL_ID),
}

REQUIRED_REPOS = MODEL_REPOS[DEFAULT_LOCAL_MODEL]
ALL_REPOS = tuple(dict.fromkeys(r for repos in MODEL_REPOS.values() for r in repos))

DOWNLOAD_COMMAND = r".venv\Scripts\python.exe -m app.transcription.local.download_weights"

REPO_SIZE_GB = {
    MOSS_MODEL_ID: 1.8,
    ALIGNER_MODEL_ID: 1.9,
    ASR_MODEL_ID: 4.1,
    DIARIZATION_MODEL_ID: 16.7,
    CAMPPLUS_MODEL_ID: 0.03,
}


def size_gb(repos) -> float:
    return round(sum(REPO_SIZE_GB.get(r, 2.0) for r in repos), 1)


def normalize_model(model: str | None) -> str:
    return model if model in MODEL_REPOS else DEFAULT_LOCAL_MODEL


def is_moss_model(model: str | None) -> bool:
    return normalize_model(model) in (MOSS_ALIGN, MOSS_QWEN)


def repos_for_model(model: str | None) -> tuple[str, ...]:
    return MODEL_REPOS[normalize_model(model)]


WEIGHTS_FILES = {CAMPPLUS_MODEL_ID: "campplus_cn_common.bin"}


def _weights_complete(folder: Path, repo_id: str = "") -> bool:
    """huggingface_hub 的離線檢查只在快取過檔案清單時才有效；舊版程式以 from_pretrained
    逐檔下載中斷留下的快照沒有清單。
    """
    if repo_id in WEIGHTS_FILES:
        return (folder / WEIGHTS_FILES[repo_id]).is_file()
    if not (folder / "config.json").is_file():
        return False
    index = folder / "model.safetensors.index.json"
    if index.is_file():
        try:
            shards = set(json.loads(index.read_text(encoding="utf-8"))["weight_map"].values())
        except (OSError, ValueError, KeyError, TypeError):
            return False
        return bool(shards) and all((folder / name).is_file() for name in shards)
    return any(folder.glob("*.safetensors"))


def _local_snapshot(repo_id: str) -> str | None:
    from huggingface_hub import snapshot_download
    try:
        path = snapshot_download(repo_id, revision=REPO_REVISIONS.get(repo_id),
                                 local_files_only=True)
    except Exception:
        return None
    return path if _weights_complete(Path(path), repo_id) else None


def repo_is_ready(repo_id: str) -> bool:
    return _local_snapshot(repo_id) is not None


def download_snapshot(repo_id: str, **kwargs) -> str:
    from huggingface_hub import snapshot_download
    return snapshot_download(repo_id, revision=REPO_REVISIONS.get(repo_id), **kwargs)


def resolve_repo(repo_id: str) -> str:
    """以 repo id 載入時 transformers 每次都會向 Hub 探查設定檔（實測曾卡 90 秒以上）。
    不退回 from_pretrained(repo_id)，那會載入未釘住的最新版。
    """
    local = _local_snapshot(repo_id)
    if local:
        return local
    logger.info(f"本機沒有完整的 {repo_id} 權重，開始下載")
    return download_snapshot(repo_id)


def load_pretrained(repo_id: str, loader: Callable[[str], T]) -> T:
    path = resolve_repo(repo_id)
    try:
        return loader(path)
    except (OSError, ValueError) as first:
        logger.warning(f"{repo_id} 載入失敗，嘗試向 Hub 補齊缺檔後重試一次: {first}")
        try:
            repaired = download_snapshot(repo_id)
        except Exception as e:
            logger.warning(f"{repo_id} 補齊失敗: {e}")
            raise first from e
        return loader(repaired)


def notice_if_missing(repo_id: str, label: str, status_callback=None) -> None:
    if status_callback and not repo_is_ready(repo_id):
        status_callback(f"下載 {label} 中（約 {size_gb([repo_id])} GB）")


def missing_repos(model: str | None = None) -> list[str]:
    return [r for r in repos_for_model(model) if not repo_is_ready(r)]


def download_targets(model: str | None) -> tuple[str, ...]:
    if model is None:
        return REQUIRED_REPOS
    if model == "all":
        return ALL_REPOS
    if model in MODEL_REPOS:
        return MODEL_REPOS[model]
    raise ValueError(f"不支援的本機模型: {model}")


VRAM_MINIMUM_GB = 12
VRAM_UNVERIFIED_GB = 8


@dataclass(frozen=True)
class Gpu:
    name: str
    vram_gb: float
    supported: bool
    uuid: str = ""
    """插拔別的顯卡、改 ``CUDA_VISIBLE_DEVICES`` 都不變"""
    index: int = 0
    """照 torch 的順序（預設是最快的在前），和 nvidia-smi 的順序不一定相同。"""
    pci: PciLocation | None = None


class LocalNotReady(ValueError):
    """``reason`` 讓轉錄頁決定下一步：``missing_weights`` 到設定頁下載模型權重就能用；其餘是這台電腦現在跑不了。"""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


CARD_NOT_SEEN = "PyTorch 看不到這張顯卡"


@dataclass(frozen=True)
class GpuUnavailable:
    reason: str
    problem: str
    next_step: str
    detail: str = ""
    torch_loaded: bool = True
    fix_enables_only_the_cpu: bool = False
    card_problem: str = CARD_NOT_SEEN

    @property
    def message(self) -> str:
        return f"{self.problem}，本機轉錄不能用，{self.next_step}"


NO_GPU = GpuUnavailable("no_gpu", "這台電腦沒有可用的 NVIDIA 顯卡", "可以改用 Gemini")

WINDOWS_DRIVER_FOR_CUDA = {"12.8": "572.61"}
"""照 NVIDIA CUDA Toolkit Release Notes（https://docs.nvidia.com/cuda/cuda-toolkit-release-notes/）
的 Table 3「CUDA Toolkit and Corresponding Driver Versions」：免安裝版的 torch 2.8.0+cu128（Windows）
帶的 ``cudart64_12.dll`` 是 12.8.90，也就是 CUDA 12.8 Update 1，要 572.61 以上。
"""
DRIVER_TABLE_TORCH = "2.8.0+cu128"

VC_REDIST_URL = "https://aka.ms/vc14/vc_redist.x64.exe"
"""https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist"""

VC_RUNTIME_DLLS = ("msvcp140.dll", "vcomp140.dll")
"""免安裝版只附 Python 本來就帶的 vcruntime140.dll 與 vcruntime140_1.dll。
torch 等 50 個檔案 import msvcp140.dll，torchaudio 的 libtorchaudio.pyd 等 21 個 import vcomp140.dll。
msvcp140_1.dll 只有 onnxruntime 用，本機轉錄不會載入。
"""
VC_RUNTIME_MIN_VERSION = (14, 38)
"""Microsoft 規定電腦上的可轉散發套件「must be the same or later than the version of the MSVC Build Tools used to
create your application」。torch 與 torchaudio 2.8.0+cu128（Windows）的 DLL 都由 linker 14.38 連結。
"""
VC_RUNTIME_TABLE_TORCH = "2.8.0+cu128"

DETAIL_MAX_CHARS = 500


def detect_gpus() -> tuple[Gpu, ...] | GpuUnavailable:
    try:
        import torch
    except Exception as e:
        return _noted(_torch_load_failed(e))
    cuda = getattr(torch.version, "cuda", None)
    try:
        if torch.cuda.is_available():
            count = torch.cuda.device_count()
            if count == 0:
                # CUDA_VISIBLE_DEVICES 設成空字串（藏起所有顯卡）時，torch 2.8 的 is_available() 照樣是 True，
                # 卻一張卡也看不到，問第 0 張卡會丟 AssertionError
                return _noted(NO_GPU)
            arch_list = torch.cuda.get_arch_list()
            return tuple(_card(torch, index, arch_list) for index in range(count))
        if cuda is None:
            problem = f"PyTorch 載入失敗：裝的版本（{torch.__version__}）不支援 CUDA"
            return _noted(GpuUnavailable("torch_load_failed", problem, "請回報問題並附上診斷資訊，或改用 Gemini",
                                         card_problem=problem))
        # is_available() 把 CUDA 的錯誤吞掉、只回 False；再初始化一次，拿 PyTorch 的錯誤訊息來分
        torch.cuda.init()
    except Exception as e:
        return _noted(_cuda_failed(e, cuda))
    return _noted(NO_GPU)


def _card(torch: ModuleType, index: int, arch_list: list[str]) -> Gpu:
    card = torch.cuda.get_device_properties(index)
    return Gpu(name=str(card.name), vram_gb=round(card.total_memory / 2**30, 1),
               supported=arch_supported(torch.cuda.get_device_capability(index), arch_list),
               uuid=str(getattr(card, "uuid", "") or ""), index=index, pci=_pci_location(card))


def _pci_location(card: object) -> PciLocation | None:
    bus, device = getattr(card, "pci_bus_id", None), getattr(card, "pci_device_id", None)
    return PciLocation(bus, device) if isinstance(bus, int) and isinstance(device, int) else None


def _cuda_failed(error: BaseException, cuda: str | None) -> GpuUnavailable:
    """訊息是 c10/cuda/CUDAFunctions.cpp 的 ``device_count_impl`` 與 ``device_count_ensure_non_zero`` 寫的"""
    detail = error_summary(error)
    text = str(error)
    if "Found no NVIDIA driver" in text:
        return GpuUnavailable(
            "no_gpu", "這台電腦沒有可用的 NVIDIA 顯卡（找不到 NVIDIA 驅動）",
            "可以改用 Gemini；有 NVIDIA 顯卡的話，裝好驅動後重新開啟 Mimiji", detail,
            card_problem="找不到 NVIDIA 驅動，裝好驅動後重新開啟 Mimiji")
    if "No CUDA GPUs are available" in text:
        return replace(NO_GPU, detail=detail)
    too_old = re.search(r"driver on your system is too old \(found version (\d+)\)", text)
    if too_old:
        versions = "，".join(filter(None, (_current_driver(too_old.group(1)), _required_driver(cuda))))
        return GpuUnavailable(
            "driver_too_old", f"NVIDIA 顯卡驅動太舊（{versions}）",
            "更新驅動後重新開啟 Mimiji，或改用 Gemini", detail,
            card_problem=f"NVIDIA 顯卡驅動太舊（{versions}），更新驅動後重新開啟 Mimiji")
    return GpuUnavailable(
        "cuda_init_failed", "顯卡的 CUDA 初始化失敗",
        "重新開機後再試；還是一樣的話，重新安裝最新的 NVIDIA 驅動，或改用 Gemini", detail,
        card_problem="顯卡的 CUDA 初始化失敗，重新開機後再試；還是一樣的話，重新安裝最新的 NVIDIA 驅動")


def _current_driver(cuda_driver_version: str) -> str:
    """``cuDriverGetVersion``，1000 × 主版號 + 10 × 次版號，例如 11040 是 11.4"""
    version = nvidia_driver_version()
    if version:
        return f"目前 {version}"
    number = int(cuda_driver_version)
    return f"目前的驅動支援到 CUDA {number // 1000}.{number % 1000 // 10}"


def _required_driver(cuda: str | None) -> str:
    version = WINDOWS_DRIVER_FOR_CUDA.get(cuda or "") if platform.system() == "Windows" else None
    if version:
        return f"需要 {version} 以上"
    return f"需要支援 CUDA {cuda} 的驅動" if cuda else "需要更新驅動"


def _torch_load_failed(error: BaseException) -> GpuUnavailable:
    detail = error_summary(error)
    vc_runtime = _vc_runtime_problem()
    problem = f"PyTorch 載入失敗：{vc_runtime}" if vc_runtime else "PyTorch 載入失敗"
    only_the_cpu = bool(vc_runtime) and not _has_nvidia_driver()
    if only_the_cpu:
        next_step = f"從 {VC_REDIST_URL} 下載安裝後重新開啟 Mimiji，就能用 CPU 轉錄；或改用 Gemini"
    elif vc_runtime:
        next_step = f"從 {VC_REDIST_URL} 下載安裝後重新開啟 Mimiji，或改用 Gemini"
    else:
        next_step = "重新開機後再試；還是一樣的話，請回報問題並附上診斷資訊，或改用 Gemini"
    return GpuUnavailable("torch_load_failed", problem, next_step, detail, torch_loaded=False,
                          fix_enables_only_the_cpu=only_the_cpu, card_problem=problem)


def _vc_runtime_problem() -> str | None:
    """只看 System32：torch 用 ``LOAD_LIBRARY_SEARCH_DEFAULT_DIRS`` 載入自己的 DLL，只找程式資料夾、
    torch 加進來的資料夾與 System32，不找 PATH。
    """
    if platform.system() != "Windows":
        return None
    system32 = _system32()
    if not all((system32 / dll).is_file() for dll in VC_RUNTIME_DLLS):
        return "這台電腦沒有 Microsoft Visual C++ 可轉散發套件"
    version = _file_version(system32 / VC_RUNTIME_DLLS[0])
    if version is not None and version < VC_RUNTIME_MIN_VERSION:
        return ("這台電腦的 Microsoft Visual C++ 可轉散發套件太舊"
                f"（目前 {_dotted(version)}，需要 {_dotted(VC_RUNTIME_MIN_VERSION)} 以上）")
    return None


def _has_nvidia_driver() -> bool:
    return (_system32() / "nvcuda.dll").is_file()


def _system32() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"


def _dotted(version: tuple[int, int]) -> str:
    return f"{version[0]}.{version[1]}"


def _file_version(path: Path) -> tuple[int, int] | None:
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


def nvidia_driver_version() -> str | None:
    output = command_output("nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader")
    lines = output.strip().splitlines() if output else []
    return (lines[0].strip() or None) if lines else None


_QUOTED_PATH = re.compile(r"""(["'])([^"'\n]*[\\/][^"'\n]*)\1""")
_WINDOWS_PATH = re.compile(r"""(?:\b[A-Za-z]:[\\/]|\\\\)[^"'\n]*""")
_POSIX_PATH = re.compile(r"""(?<![\w:/.~-])/[^\s"']+""")


def _basename(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("\\/"))[-1]


def error_summary(error: BaseException) -> str:
    lines = str(error).strip().splitlines()
    text = type(error).__name__
    if lines:
        first = _QUOTED_PATH.sub(lambda m: m.group(1) + _basename(m.group(2)) + m.group(1), lines[0])
        first = _POSIX_PATH.sub(lambda m: _basename(m.group(0)), _WINDOWS_PATH.sub(
            lambda m: _basename(m.group(0)), first))
        text = f"{text}: {first}"
    return text if len(text) <= DETAIL_MAX_CHARS else text[:DETAIL_MAX_CHARS] + "…"


_noted_problems: set[GpuUnavailable] = set()


def _noted(problem: GpuUnavailable) -> GpuUnavailable:
    if problem not in _noted_problems:
        _noted_problems.add(problem)
        unusable = "顯卡用不了" if problem.torch_loaded else "本機轉錄不能用"
        logger.info(f"{unusable}：{problem.problem}" + (f"（{problem.detail}）" if problem.detail else ""))
    return problem


def arch_supported(capability: tuple[int, int], arch_list: list[str]) -> bool:
    """同一代（主版號相同）、次版號不高於它的 ``sm_XY`` 可以直接跑；版號不高於它的 ``compute_XY``（PTX）
    可以在較新的卡上即時編譯。
    """
    if not arch_list:
        return True
    major, minor = capability
    for arch in arch_list:
        kind, _, digits = arch.partition("_")
        if not digits.isdigit():
            continue  # sm_90a 之類只給特定一代的變體，同一代的 sm_90 也會在清單裡
        arch_major, arch_minor = divmod(int(digits), 10)
        if kind == "sm" and arch_major == major and arch_minor <= minor:
            return True
        if kind == "compute" and (arch_major, arch_minor) <= (major, minor):
            return True
    return False


def vram_notice(vram_gb: float, single_pass_seconds: float) -> str | None:
    nominal = round(vram_gb)  # 標示 12 GB 的卡回報約 11.99 GiB
    if nominal >= VRAM_MINIMUM_GB:
        return None
    chunks = (f"長音檔會切成約 {single_pass_seconds / 60:.0f} 分鐘一段，"
              if single_pass_seconds > 0 else "")
    if nominal >= VRAM_UNVERIFIED_GB:
        return (f"顯卡記憶體 {nominal} GB 沒有測過（建議 16 GB、至少 12 GB）。"
                f"{chunks}各段的說話者編號比較容易對不上")
    return (f"顯卡記憶體 {nominal} GB，低於 8 GB，沒有測過，可能很慢。"
            f"{chunks}各段的說話者編號容易對不上；多人或很長的音檔建議改用 Gemini")


def ensure_installed(model: str | None = None) -> None:
    from app.transcription.local import packages
    unavailable = packages.problem(model)
    if unavailable:
        raise _package_not_ready(unavailable)
    missing = missing_repos(model)
    if missing:
        raise LocalNotReady("missing_weights", _missing_weights_message(model, missing))


def require_package(package: Package) -> ModuleType:
    from app.transcription.local import packages
    result = packages.check(package)
    if isinstance(result, packages.PackageUnavailable):
        raise _package_not_ready(result)
    return result


def package_problem(unavailable: PackageUnavailable) -> str:
    if unavailable.reason == "missing_package":
        if unavailable.missing == unavailable.package:
            return f"缺少 {unavailable.package} 套件"
        return f"缺少 {unavailable.missing} 套件（{unavailable.package} 要用）"
    return f"{unavailable.package} 套件載入失敗"


def _package_not_ready(unavailable: PackageUnavailable) -> LocalNotReady:
    if get_settings().is_standalone:
        next_step = "請回報問題並附上診斷資訊，或改用 Gemini"
    elif unavailable.reason == "missing_package":
        next_step = ("請依 backend/requirements-standalone.txt 裝進主機的 backend\\.venv，"
                     "再重新啟動 local_worker.bat")
    else:
        next_step = "原始錯誤寫在主機 GPU worker 的日誌，修好後重新啟動 local_worker.bat，或改用 Gemini"
    return LocalNotReady(unavailable.reason,
                         f"{package_problem(unavailable)}，本機轉錄不能用，{next_step}")


def _missing_weights_message(model: str | None, missing: list[str]) -> str:
    listed = ", ".join(missing)
    if get_settings().is_standalone:
        return f"本機模型權重尚未下載完成，請至 Settings 頁面下載（缺少: {listed}）"
    return (f"本機模型權重尚未下載完成（缺少: {listed}）。請在主機的 backend 資料夾執行 "
            f"{DOWNLOAD_COMMAND} {normalize_model(model)}")
