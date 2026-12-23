"""Local ASR 模型權重的單一事實來源：repo 清單、就緒檢查、顯卡偵測與裝置選單（#406）。

asr.py（推論）與 api/local_models.py（下載管理）都從此模組取常數與檢查，
避免兩處清單漂移。
"""

from __future__ import annotations

import json
import os
import platform
import re
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Callable, Sequence, TypeVar

from app.core.config import get_settings
from app.transcription.local import cpu as cpu_detection
from app.transcription.local import displays as display_detection
from app.transcription.local.cpu import CPU_MEMORY_REQUIREMENT_GB, Cpu
from app.transcription.local.device import CPU, Device
from app.transcription.local.device import gpu as gpu_device
from app.transcription.local.displays import DisplayAdapter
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
"""說話者嵌入 CAM++（:mod:`app.transcription.local.campplus`）：分段轉錄時對齊各段的說話者編號（#93）。和
ModelScope 的 ``iic/speech_campplus_sv_zh-cn_16k-common`` 是同一個權重檔（SHA-256 相同）。"""

# 全部釘住 revision：上游更新不會在使用者端悄悄換掉行為，首次核對也不會在任務中途
# 觸發大型下載。MOSS 要與固定 commit 的 moss-transcribe-diarize 套件對齊；其餘釘在
# 2026-10 實測使用中的版本
REPO_REVISIONS = {
    MOSS_MODEL_ID: "704aa4a9c304e8520be88901e0d1960158ef5b15",
    ALIGNER_MODEL_ID: "c07281df297b9905d24a508279258cccf987a064",
    ASR_MODEL_ID: "bcd2b5b7f32b480ab5790554cfa8347f246a14f3",
    DIARIZATION_MODEL_ID: "f22241c2062b3b25272bf117397e03d73381037a",
    CAMPPLUS_MODEL_ID: "e4b6ede7ce16997aff4ae69fbca1f0175e2afede",  # 2026-11-05
}

# 本機的模型（第一個是預設；畫面照這裡的順序列出 provider.HIDDEN_MODELS 以外的，見 GET /providers）→ 需要的權重
MOSS_ALIGN = "moss-align"
MOSS_QWEN = "moss-qwen3-asr"
VIBEVOICE_QWEN = "vibevoice-qwen3-asr"
DEFAULT_LOCAL_MODEL = MOSS_ALIGN

# MOSS 的模型另外要 CAM++：分段轉錄時對齊各段的說話者編號（#93）。舊版的 VibeVoice 不對齊
MODEL_REPOS = {
    MOSS_ALIGN: (MOSS_MODEL_ID, ALIGNER_MODEL_ID, CAMPPLUS_MODEL_ID),
    MOSS_QWEN: (MOSS_MODEL_ID, ASR_MODEL_ID, ALIGNER_MODEL_ID, CAMPPLUS_MODEL_ID),
    VIBEVOICE_QWEN: (DIARIZATION_MODEL_ID, ASR_MODEL_ID, ALIGNER_MODEL_ID),
}

# 預設模型所需：Settings 頁「下載」預設只抓這些
REQUIRED_REPOS = MODEL_REPOS[DEFAULT_LOCAL_MODEL]
# 所有本機模型用得到的 repo（去重、保持順序），供狀態頁列出選用權重
ALL_REPOS = tuple(dict.fromkeys(r for repos in MODEL_REPOS.values() for r in repos))

# 在主機下載權重的指令（app/transcription/local/download_weights.py），從 backend 資料夾執行
DOWNLOAD_COMMAND = r".venv\Scripts\python.exe -m app.transcription.local.download_weights"

# 各 repo 的約略大小（GB）：下載前的磁碟空間檢查與 Settings 頁按鈕標示
REPO_SIZE_GB = {  # 各釘住版本快照的實測大小
    MOSS_MODEL_ID: 1.8,
    ALIGNER_MODEL_ID: 1.9,
    ASR_MODEL_ID: 4.1,
    DIARIZATION_MODEL_ID: 16.7,
    CAMPPLUS_MODEL_ID: 0.03,
}


def size_gb(repos) -> float:
    return round(sum(REPO_SIZE_GB.get(r, 2.0) for r in repos), 1)


def normalize_model(model: str | None) -> str:
    """未知或未指定的模型名稱一律視為預設模型——分流、切段門檻、權重檢查都經過這裡。"""
    return model if model in MODEL_REPOS else DEFAULT_LOCAL_MODEL


def is_moss_model(model: str | None) -> bool:
    return normalize_model(model) in (MOSS_ALIGN, MOSS_QWEN)


def repos_for_model(model: str | None) -> tuple[str, ...]:
    return MODEL_REPOS[normalize_model(model)]


WEIGHTS_FILES = {CAMPPLUS_MODEL_ID: "campplus_cn_common.bin"}
"""不是 transformers 格式（config.json 加 safetensors）的權重：repo → 權重檔的檔名。"""


def _weights_complete(folder: Path, repo_id: str = "") -> bool:
    """快照內 config 與每個權重分片是否都在。不是 transformers 格式的權重（:data:`WEIGHTS_FILES`）看
    那個權重檔在不在。

    huggingface_hub 的離線檢查只在快取過檔案清單時才有效（本程式一律經
    snapshot_download 下載，會先寫入清單）；舊版程式以 from_pretrained 逐檔下載中斷
    留下的快照沒有清單，至少確認最大、最可能缺的權重檔齊全。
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
    """本機快取中完整快照的路徑；沒有或不完整時回傳 None（不觸發網路請求）。"""
    from huggingface_hub import snapshot_download
    try:
        path = snapshot_download(repo_id, revision=REPO_REVISIONS.get(repo_id),
                                 local_files_only=True)
    except Exception:
        return None
    return path if _weights_complete(Path(path), repo_id) else None


def repo_is_ready(repo_id: str) -> bool:
    """權重是否已完整存在本機快取（不觸發任何網路請求）。"""
    return _local_snapshot(repo_id) is not None


def download_snapshot(repo_id: str, **kwargs) -> str:
    """線上 snapshot_download 釘住的版本：補齊缺檔、已有的跳過，並先快取檔案清單，
    之後就算中斷，離線檢查也認得出不完整。"""
    from huggingface_hub import snapshot_download
    return snapshot_download(repo_id, revision=REPO_REVISIONS.get(repo_id), **kwargs)


def resolve_repo(repo_id: str) -> str:
    """供 from_pretrained 使用的本機快照路徑，缺檔時先補齊。

    以 repo id 載入時 transformers 每次都會向 Hub 探查設定檔（實測曾卡 90 秒以上），
    逐檔下載中斷還會留下半套快照，所以一律改給快照路徑：本機完整就完全離線；
    否則整包下載釘住的版本。下載失敗直接拋出——不退回 from_pretrained(repo_id)，
    那會載入未釘住的最新版。
    """
    local = _local_snapshot(repo_id)
    if local:
        return local
    logger.info(f"本機沒有完整的 {repo_id} 權重，開始下載")
    return download_snapshot(repo_id)


def load_pretrained(repo_id: str, loader: Callable[[str], T]) -> T:
    """resolve_repo + loader(路徑)。本機快照缺小檔（tokenizer、處理器設定等，
    權重檢查看不到）導致載入失敗時，向 Hub 補齊缺檔後重試一次。

    補不了的情況（離線、檔案存在但損毀、與缺檔無關的錯誤）一律拋出原本的錯誤，
    不讓網路錯誤蓋掉真正的原因。
    """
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
    """首次使用時權重下載在任務內進行（無法取消），先告知使用者不是卡住。"""
    if status_callback and not repo_is_ready(repo_id):
        status_callback(f"本機模型：首次使用，下載 {label} 權重（約 {size_gb([repo_id])} GB）...")


def missing_repos(model: str | None = None) -> list[str]:
    return [r for r in repos_for_model(model) if not repo_is_ready(r)]


def download_targets(model: str | None) -> tuple[str, ...]:
    """要下載的權重：省略＝預設模型所需；``all``＝所有本機模型；或指定模型用到的。
    設定頁的權重卡與下載指令共用。"""
    if model is None:
        return REQUIRED_REPOS
    if model == "all":
        return ALL_REPOS
    if model in MODEL_REPOS:
        return MODEL_REPOS[model]
    raise ValueError(f"不支援的本機模型: {model}")


# 顯卡記憶體的門檻（ADR 0003：12 GB 以上，建議 16 GB）。低於最低需求只提示、不擋（#11 Q2）：
# 8–12 GB 沒有測過；8 GB 以下另外警告可能很慢
VRAM_MINIMUM_GB = 12
VRAM_UNVERIFIED_GB = 8


@dataclass(frozen=True)
class Gpu:
    """這個行程的 PyTorch 看得到的一張 NVIDIA 顯卡；裝置選單每張卡一列（#407）。"""
    name: str
    vram_gb: float
    """顯卡記憶體（GiB，取到小數一位）：標示 16 GB 的卡約 16.0，12 GB 的卡約 12.0。"""
    supported: bool
    """這版 torch 跑得動這張卡；它的架構不在 torch 支援的清單裡時是 False（#11 Q4）。"""
    uuid: str = ""
    """torch 回報的 UUID（``get_device_properties(i).uuid``）：插拔別的顯卡、改 ``CUDA_VISIBLE_DEVICES`` 都不變，
    裝置的識別用它（:attr:`DeviceOption.id`），不用會變的編號。"""
    index: int = 0
    """torch 的編號：轉錄時用 ``cuda:<index>``。照 torch 的順序（預設是最快的在前），和 nvidia-smi 的順序不一定相同。"""
    pci_bus: int | None = None
    """PCI 匯流排的編號（``pci_bus_id``）：和 Windows 的顯示卡清單對出同一張卡；查不到時是 None。"""
    pci_device: int | None = None
    """PCI 裝置的編號（``pci_device_id``）。"""


class LocalNotReady(ValueError):
    """本機現在不能轉錄；訊息可直接顯示給使用者。``reason`` 讓轉錄頁決定下一步（#11 Q1）：
    ``missing_weights`` 到設定頁下載模型權重就能用；其餘是這台電腦現在跑不了，訊息寫出原因與
    下一步，轉錄頁另外建議改用別的供應商：

    - ``no_gpu``、``driver_too_old``、``cuda_init_failed``、``torch_load_failed``：PyTorch 用不了
      顯卡，見 :class:`GpuUnavailable`（#262）。顯卡和 CPU 都用不了時也用顯卡的原因（#406，見 :func:`menu_for`）
    - ``unsupported_gpu``：目前的 PyTorch 不支援這張顯卡的架構（#11 Q4）；有好幾張卡時是選了這一張，或照舊只看的第一張
      （Docker 模式、隱藏的模型）是它（#407）
    - ``missing_package``、``package_load_failed``：所選模型要用的套件沒裝，或裝了卻載入失敗，見
      :class:`app.transcription.local.packages.PackageUnavailable`（#311）
    - ``not_enough_memory``：選了 CPU，這台電腦的記憶體總量卻不夠（#406）
    - ``unsupported_device``：選的裝置這個請求用不了：隱藏的模型只能用顯卡、這台電腦沒有那個裝置（#406），或選了 Windows
      的顯示卡清單列出、不能拿來轉錄的顯卡（#407）
    """

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


CARD_NOT_SEEN = "PyTorch 看不到這張顯卡"
"""Windows 的顯示卡清單上有、PyTorch 卻看不到的 NVIDIA 顯卡，在裝置選單上停用時寫的原因（#407）：CUDA 正常，卻沒有這一張
（例如 ``CUDA_VISIBLE_DEVICES`` 沒選它、在裝置管理員停用了），或驅動在、CUDA 卻一張卡也看不到。"""


@dataclass(frozen=True)
class GpuUnavailable:
    """PyTorch 用不了顯卡（:func:`detect_gpus`）：為什麼，以及下一步（#262）。

    ``reason`` 是 :class:`LocalNotReady` 的 ``reason`` 之一：

    - ``no_gpu``：沒有 NVIDIA 顯卡，或沒有裝 NVIDIA 驅動
    - ``driver_too_old``：驅動比 PyTorch 帶的 CUDA 舊
    - ``cuda_init_failed``：驅動在，CUDA 卻初始化失敗
    - ``torch_load_failed``：PyTorch 本身載入失敗，或裝到不支援 CUDA 的版本
    """
    reason: str
    problem: str
    """原因，例如「NVIDIA 顯卡驅動太舊（目前 472.12，需要 572.61 以上）」；診斷資訊也寫這句。"""
    next_step: str
    """下一步，例如「更新驅動後重新開啟 Mimiji，或改用 Gemini」。"""
    detail: str = ""
    """PyTorch 回報的原始錯誤（見 :func:`error_summary`），寫進診斷資訊與日誌，不上轉錄頁。"""
    torch_loaded: bool = True
    """PyTorch 本身載入得了，只是用不了顯卡；載入失敗時是 False，CPU 也跑不了（#406）。"""
    fix_enables_only_the_cpu: bool = False
    """照 :attr:`next_step` 修好之後只有 CPU 能用：PyTorch 載入失敗、缺 Microsoft Visual C++ 可轉散發套件，又沒有 NVIDIA
    驅動（#406）。CPU 的記憶體也不夠時修了也沒用，:func:`_nothing_usable` 不叫使用者去修。"""
    card_problem: str = CARD_NOT_SEEN
    """Windows 的顯示卡清單上的 NVIDIA 顯卡在裝置選單上停用時寫的原因與怎麼修（#402 Q1、#407），例如「NVIDIA 顯卡驅動太舊
    （目前 472.12，需要 572.61 以上），更新驅動後重新開啟 Mimiji」。不寫「改用 Gemini」：選單上就有 CPU。"""

    @property
    def message(self) -> str:
        """給使用者看的一句話：轉錄頁的就緒提示、設定頁的本機卡片與任務失敗的細節都用它。"""
        return f"{self.problem}，本機轉錄不能用，{self.next_step}"


NO_GPU = GpuUnavailable("no_gpu", "這台電腦沒有可用的 NVIDIA 顯卡", "可以改用 Gemini")
"""驅動在、卻看不到 NVIDIA 顯卡。"""

WINDOWS_DRIVER_FOR_CUDA = {"12.8": "572.61"}
"""PyTorch 帶的 CUDA（``torch.version.cuda``）→ 要裝的 Windows 顯卡驅動版本。

照 NVIDIA CUDA Toolkit Release Notes（https://docs.nvidia.com/cuda/cuda-toolkit-release-notes/）的
Table 3「CUDA Toolkit and Corresponding Driver Versions」，2026-10-31 查：免安裝版的 torch
2.8.0+cu128（Windows）帶的 ``cudart64_12.dll`` 是 12.8.90，也就是 CUDA 12.8 Update 1，要 572.61 以上。

同一頁的 Table 2 寫 CUDA 12.x 在相容模式（minor version compatibility）下最低是 528.33。告訴
使用者的是 Table 3 的版本：NVIDIA 列給 CUDA 12.8 Update 1 的驅動，不必靠相容模式。
"""
DRIVER_TABLE_TORCH = "2.8.0+cu128"
"""上表是照這版 torch 查的。``requirements-standalone.txt`` 換了 torch，測試會要求重查。"""

VC_REDIST_URL = "https://aka.ms/vc14/vc_redist.x64.exe"
"""Microsoft Visual C++ 可轉散發套件（x64）的固定連結，見
https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist 。"""

VC_RUNTIME_DLLS = ("msvcp140.dll", "vcomp140.dll")
"""本機轉錄要從 System32 載入的 Microsoft Visual C++ 可轉散發套件 DLL（#304）。

免安裝版的 ``runtime\\`` 只附 Python 本來就帶的 vcruntime140.dll 與 vcruntime140_1.dll。#35 試發布
讀了佈建後每個 exe、dll、pyd 的 import 表：torch 等 50 個檔案 import msvcp140.dll，torchaudio 的
libtorchaudio.pyd 等 21 個 import vcomp140.dll。msvcp140_1.dll 只有 onnxruntime 用，本機轉錄不會
載入（Silero 用 torch 版，不用 ONNX 版），不查。``tools/launcher.cs`` 與 ``tools/portable/start.py``
查同一份清單（測試比對）。
"""
VC_RUNTIME_MIN_VERSION = (14, 38)
"""msvcp140.dll 至少要這一版（主、次版號）。

Microsoft 規定電腦上的可轉散發套件「must be the same or later than the version of the MSVC Build
Tools used to create your application」（同上的網頁）。2026-11-01 讀 PE 標頭：torch 與 torchaudio
2.8.0+cu128（Windows）的 DLL 都由 linker 14.38 連結，隨包 Python 3.11.9 的 vcruntime140.dll 是
14.38.33126.1。``tools/launcher.cs`` 與 ``tools/portable/start.py`` 用同一個版本（測試比對）。
"""
VC_RUNTIME_TABLE_TORCH = "2.8.0+cu128"
"""上面的版本是照這版 torch 查的。``requirements-standalone.txt`` 換了 torch，測試會要求重查。"""

DETAIL_MAX_CHARS = 500
"""原始錯誤最長幾個字，和任務失敗的細節（``error_codes.MAX_DETAIL_CHARS``）一樣。"""


def detect_gpus() -> tuple[Gpu, ...] | GpuUnavailable:
    """這個行程的 PyTorch 看得到的每張顯卡，照 torch 的順序（#407）；PyTorch 用不了顯卡時是原因與下一步。

    驅動、CUDA 初始化與 PyTorch 本身是整台電腦的事，用不了就一張也用不了；架構支不支援是每張卡各自的事
    （:attr:`Gpu.supported`）。看得到顯卡時和 #262 之前走同一段程式：只在用不了時才多問原因。
    """
    try:
        import torch
    except Exception as e:  # DLL 載入失敗是 OSError，套件壞掉時什麼例外都有可能
        return _noted(_torch_load_failed(e))
    cuda = getattr(torch.version, "cuda", None)
    try:
        if torch.cuda.is_available():
            count = torch.cuda.device_count()
            if count == 0:
                # CUDA_VISIBLE_DEVICES 設成空字串（藏起所有顯卡）時，torch 2.8 的 is_available() 照樣是 True，卻一張卡
                # 也看不到，問第 0 張卡會丟 AssertionError（#406 實測）：照沒有可用的顯卡說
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
    return _noted(NO_GPU)  # 初始化成功卻沒有顯卡


def _card(torch: ModuleType, index: int, arch_list: list[str]) -> Gpu:
    """torch 的第 ``index`` 張顯卡。"""
    card = torch.cuda.get_device_properties(index)
    return Gpu(name=str(card.name), vram_gb=round(card.total_memory / 2**30, 1),
               supported=arch_supported(torch.cuda.get_device_capability(index), arch_list),
               uuid=str(getattr(card, "uuid", "") or ""), index=index,
               pci_bus=_number(getattr(card, "pci_bus_id", None)),
               pci_device=_number(getattr(card, "pci_device_id", None)))


def _number(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _cuda_failed(error: BaseException, cuda: str | None) -> GpuUnavailable:
    """照 PyTorch 初始化 CUDA 的錯誤訊息分原因。訊息是 c10/cuda/CUDAFunctions.cpp 的
    ``device_count_impl`` 與 ``device_count_ensure_non_zero`` 寫的（torch 2.8.0 的 c10_cuda.dll 裡
    逐字相同）；認不得的都算初始化失敗。"""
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
    """目前的驅動：nvidia-smi 回報的版本；問不到時寫 PyTorch 訊息裡的版本，那是驅動支援到哪一版
    CUDA（``cuDriverGetVersion``，1000 × 主版號 + 10 × 次版號，例如 11040 是 11.4）。"""
    version = nvidia_driver_version()
    if version:
        return f"目前 {version}"
    number = int(cuda_driver_version)
    return f"目前的驅動支援到 CUDA {number // 1000}.{number % 1000 // 10}"


def _required_driver(cuda: str | None) -> str:
    """要裝的驅動。Windows 上照 :data:`WINDOWS_DRIVER_FOR_CUDA` 寫版本；表上沒有的 CUDA，或不是
    Windows（Docker 模式的 GPU worker），寫要支援哪一版 CUDA。"""
    version = WINDOWS_DRIVER_FOR_CUDA.get(cuda or "") if platform.system() == "Windows" else None
    if version:
        return f"需要 {version} 以上"
    return f"需要支援 CUDA {cuda} 的驅動" if cuda else "需要更新驅動"


def _torch_load_failed(error: BaseException) -> GpuUnavailable:
    """PyTorch 本身載入失敗：CPU 也跑不了。選單上的每一列（CPU 與 NVIDIA 顯卡）都只寫原因，怎麼修寫在就緒提示。"""
    detail = error_summary(error)
    vc_runtime = _vc_runtime_problem()
    problem = f"PyTorch 載入失敗：{vc_runtime}" if vc_runtime else "PyTorch 載入失敗"
    only_the_cpu = bool(vc_runtime) and not _has_nvidia_driver()
    if only_the_cpu:
        # 沒有 NVIDIA 驅動的電腦，裝好 VC++ 可轉散發套件就能用 CPU 轉錄（#406；以前說本機不能用、先說顯卡，#304）。CPU 的
        # 記憶體也不夠時不這樣寫，見 _nothing_usable
        next_step = f"從 {VC_REDIST_URL} 下載安裝後重新開啟 Mimiji，就能用 CPU 轉錄；或改用 Gemini"
    elif vc_runtime:
        next_step = f"從 {VC_REDIST_URL} 下載安裝後重新開啟 Mimiji，或改用 Gemini"
    else:
        next_step = "重新開機後再試；還是一樣的話，請回報問題並附上診斷資訊，或改用 Gemini"
    return GpuUnavailable("torch_load_failed", problem, next_step, detail, torch_loaded=False,
                          fix_enables_only_the_cpu=only_the_cpu, card_problem=problem)


def _vc_runtime_problem() -> str | None:
    """Windows 上 System32 缺 :data:`VC_RUNTIME_DLLS`，或 msvcp140.dll 比 :data:`VC_RUNTIME_MIN_VERSION`
    舊時，是給使用者看的原因；不是 Windows，或都沒問題時是 None。

    只看 System32：torch 用 ``LOAD_LIBRARY_SEARCH_DEFAULT_DIRS`` 載入自己的 DLL，只找程式資料夾
    （``runtime\\``，沒有這兩個）、torch 加進來的資料夾與 System32，不找 PATH。讀不到版本時不當成
    太舊。``tools/launcher.cs`` 與 ``tools/portable/start.py`` 在啟動伺服器前做同一個檢查（#304）。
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
    """NVIDIA 顯卡驅動會把 CUDA 的驅動程式介面 nvcuda.dll 裝進 System32，torch 用顯卡時載入它。"""
    return (_system32() / "nvcuda.dll").is_file()


def _system32() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"


def _dotted(version: tuple[int, int]) -> str:
    return f"{version[0]}.{version[1]}"


def _file_version(path: Path) -> tuple[int, int] | None:
    """Windows 檔案的「檔案版本」（檔案總管的內容 →「詳細資料」）的主、次版號；讀不到時是 None。"""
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
    """nvidia-smi 回報的驅動版本（例如 ``576.02``）；沒裝 NVIDIA 驅動或問不到時是 None。"""
    output = command_output("nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader")
    lines = output.strip().splitlines() if output else []
    return (lines[0].strip() or None) if lines else None  # 兩張卡時每張一行，驅動是同一個


# 引號裡有斜線的字串、磁碟機代號或 UNC 開頭的路徑（可能有空白，到引號或行尾為止）、/ 開頭的路徑。
# 網址的 // 與路徑段不算：前面是 : 或 / 或文字
_QUOTED_PATH = re.compile(r"""(["'])([^"'\n]*[\\/][^"'\n]*)\1""")
_WINDOWS_PATH = re.compile(r"""(?:\b[A-Za-z]:[\\/]|\\\\)[^"'\n]*""")
_POSIX_PATH = re.compile(r"""(?<![\w:/.~-])/[^\s"']+""")


def _basename(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("\\/"))[-1]


def error_summary(error: BaseException) -> str:
    """原始錯誤的摘要：例外類型與訊息的第一行，路徑只留檔名（診斷資訊會貼進公開的 Issue，路徑常帶
    著帳號名稱），太長的只留開頭。"""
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
    """每種原因在日誌寫一次（設定頁與轉錄頁每次問都會偵測一次）。只是顯卡用不了時寫「顯卡用不了」：本機照樣能用 CPU
    轉錄（#406）；PyTorch 本身載入失敗時 CPU 也跑不了，才寫「本機轉錄不能用」。寫 info 不寫 warning：沒有 NVIDIA 顯卡
    的電腦本來就用不了顯卡，Docker 模式的 API 容器也本來就沒裝 torch。"""
    if problem not in _noted_problems:
        _noted_problems.add(problem)
        unusable = "顯卡用不了" if problem.torch_loaded else "本機轉錄不能用"
        logger.info(f"{unusable}：{problem.problem}" + (f"（{problem.detail}）" if problem.detail else ""))
    return problem


def arch_supported(capability: tuple[int, int], arch_list: list[str]) -> bool:
    """torch 帶的 CUDA 程式碼（``arch_list``，例如 ``sm_86``、``compute_120``）跑不跑得動這個
    運算能力（``capability``，例如 RTX 3060 是 (8, 6)）的顯卡。

    同一代（主版號相同）、次版號不高於它的 ``sm_XY`` 可以直接跑；版號不高於它的 ``compute_XY``
    （PTX）可以在較新的卡上即時編譯。免安裝版的 torch 2.8.0+cu128（Windows）列出 ``sm_61`` 到
    ``sm_120``、沒有 PTX：GTX 900 系列（Maxwell）以前的卡、比 ``sm_120`` 新一代的卡都對不上。
    各版 torch 的清單不同（Docker 模式用的是另一版），所以照清單判斷，不寫死型號。清單是空的時
    看不出來，當成跑得動，交給轉錄時的錯誤。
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


def _unsupported(card: Gpu) -> GpuUnavailable:
    """這版 torch 跑不動 ``card`` 時，本機轉錄不能用的原因與下一步（沒有別的裝置能用時，見 :func:`menu_for`）。"""
    # 不在清單裡的通常是太舊的卡，也可能是比這版 torch 新一代的卡，所以不說「太舊」
    return GpuUnavailable("unsupported_gpu", f"目前的 PyTorch 不支援這張顯卡（{card.name}）", "可以改用 Gemini")


def vram_notice(vram_gb: float, single_pass_seconds: float) -> str | None:
    """顯卡記憶體低於最低需求時給使用者的提示，只提示、不擋（#11 Q2）；夠的時候是 None。

    ``single_pass_seconds`` 是這張顯卡上單次能轉錄的長度（0 是不分段）：記憶體越小切得越短，
    長音檔切成越多段，各段各自分離說話者，靠說話者嵌入對齊的地方越多，說話者編號越容易配錯（#93）。
    """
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


# ─── 裝置（#406）───────────────────────────────────────────────────────────

CPU_ID = "cpu"
"""CPU 那一列的識別（:attr:`DeviceOption.id`）。"""


@dataclass(frozen=True)
class DeviceOption:
    """裝置選單的一列（GLOSSARY「裝置」）：這台電腦的一張顯卡或 CPU，以及用它轉錄時模型用的裝置與精度。"""
    id: str
    """識別：PyTorch 看得到的顯卡是 ``GPU-`` 加 torch 的 UUID（和 nvidia-smi 的寫法相同），CPU 是 :data:`CPU_ID`，
    Windows 的顯示卡清單列出的顯卡是 ``display-<n>``（#407）。轉錄頁記住的、送出任務帶的都是它；畫面只當字串，不解析。"""
    label: str
    """選單上的一列，例如「顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）」「CPU｜Intel Core i7-12700K」。"""
    runs_on: Device | None
    """用它轉錄時，MOSS 與強制對齊用的裝置與精度；Windows 的顯示卡清單列出的顯卡（不能拿來轉錄，#407）是 None。"""
    problem: str | None = None
    """用不了的原因（選單上停用並寫出）；能用時是 None。"""
    refusal: LocalNotReady | None = field(default=None, compare=False)
    """用不了卻被選來轉錄時拋的錯（:meth:`DeviceMenu.pick`）；能用時是 None。"""
    gpu: Gpu | None = None
    """PyTorch 看得到的顯卡時，偵測到的那張卡（顯卡記憶體的提示照它的記憶體算，轉錄環境記它的名稱）；CPU 與 Windows 的
    顯示卡清單列出的顯卡是 None。"""
    cpu: Cpu | None = None
    """是 CPU 時，偵測到的 CPU（轉錄環境記它的型號）；顯卡是 None。"""

    @property
    def available(self) -> bool:
        return self.problem is None

    @property
    def kind(self) -> str:
        """``cpu`` 或 ``gpu``：Intel、AMD 顯卡也是 ``gpu``。"""
        return "cpu" if self.id == CPU_ID else "gpu"


@dataclass(frozen=True)
class DeviceMenu:
    """這台電腦的裝置選單：``options`` 照畫面的順序（能用的顯卡 → CPU → 停用的）。"""
    options: tuple[DeviceOption, ...]
    default: DeviceOption | None
    """偵測的結果，使用者沒改過時預選它：能用的顯卡裡顯卡記憶體最大的那張，沒有就 CPU（Docker 模式與隱藏的模型照舊是
    torch 的 0 號，見 :func:`menu_for`）；都用不了時是 None。"""
    problem: LocalNotReady | None = field(default=None, compare=False)
    """沒有預設時，本機不能轉錄的原因與下一步；有預設時是 None。"""

    def pick(self, device: str | None = None) -> DeviceOption:
        """轉錄要用的裝置：``device`` 是使用者選的識別（:attr:`DeviceOption.id`），None 是沒選、用偵測的結果。

        選的裝置用不了、或這台電腦沒有它時拋 :class:`LocalNotReady`，不悄悄換成別的裝置（#402 Q13 的精神：
        換裝置會換掉速度與轉錄環境）；沒選、又都用不了時也拋。
        """
        if device is None:
            if self.default is None:
                assert self.problem is not None
                raise _copy(self.problem)
            return self.default
        option = next((option for option in self.options if option.id == device), None)
        if option is None:
            # 原始的識別（例如 GPU-<UUID>）不放進給使用者看的訊息，寫進日誌
            logger.info(f"這台電腦沒有所選的裝置：{device}")
            raise LocalNotReady("unsupported_device", "這台電腦沒有所選的裝置，請重新選擇裝置")
        if option.refusal is not None:
            raise _copy(option.refusal)
        return option


def _copy(error: LocalNotReady) -> LocalNotReady:
    """同一個錯每次拋一個新的，traceback 才不會越疊越長。"""
    return LocalNotReady(error.reason, str(error))


def menu_for(gpus: Sequence[Gpu] | GpuUnavailable, cpu: Cpu, displays: Sequence[DisplayAdapter] = (), *,
             model: str | None, standalone: bool) -> DeviceMenu:
    """照偵測的結果（:func:`detect_gpus`、:func:`app.transcription.local.cpu.detect`、Windows 的顯示卡清單
    :func:`app.transcription.local.displays.detect`）列出 ``model`` 的裝置選單；純函式，不碰 torch 與 Windows。

    順序是能用的顯卡、CPU、停用的（Q23）。能用的顯卡照顯卡記憶體從大到小排（比四捨五入的 GB，和選單上寫的相同；一樣大時
    照 torch 的順序），預設是第一張。Windows 的顯示卡清單上的 Intel、AMD 顯卡停用：本機只能用 NVIDIA 顯卡。

    ``standalone`` 是免安裝模式。Docker 模式照舊只用顯卡、不顯示裝置選單（#402 Q14）：CPU 從來不是預設，主機的
    GPU worker 沒有顯卡時照舊說明原因。但明確選了 CPU 時照用：評測指令（``python -m tools.eval transcribe``）用
    預設的設定跑，``app_mode`` 預設是 docker，不這樣的話評測選不了 CPU（#413 的 CPU 基準）。
    """
    model = normalize_model(model)
    cards = () if isinstance(gpus, GpuUnavailable) else tuple(gpus)
    first = cards[0] if cards else None  # torch 的 0 號：Docker 模式與隱藏的模型照舊只看它
    # 整台電腦用不了顯卡的原因（驅動、CUDA、PyTorch 本身）；一張也沒有時照沒有可用的顯卡說
    machine_problem = gpus if isinstance(gpus, GpuUnavailable) else (None if first is not None else NO_GPU)
    usable = sorted((card for card in cards if card.supported), key=lambda card: (-round(card.vram_gb), card.index))
    gpu_options = [_gpu_option(card) for card in usable]
    cpu_problem = _cpu_unusable(machine_problem, cpu, model)
    cpu_option = (DeviceOption(CPU_ID, f"CPU｜{cpu.name}", CPU, cpu=cpu) if cpu_problem is None
                  else DeviceOption(CPU_ID, f"CPU｜{cpu.name}", CPU, *cpu_problem, cpu=cpu))
    unsupported = [_gpu_option(card, problem=UNSUPPORTED_CARD) for card in cards if not card.supported]
    unseen_problem = machine_problem.card_problem if machine_problem is not None else CARD_NOT_SEEN
    options = (*gpu_options, cpu_option, *unsupported, *_display_options(displays, cards, unseen_problem))
    cpu_is_a_default = standalone and model == MOSS_ALIGN
    if cpu_is_a_default:
        default = next((option for option in (*gpu_options, cpu_option) if option.available), None)
    else:
        # Docker 模式（Q14）與兩個隱藏的模型照舊只看 torch 的 0 號：隱藏的模型的 VibeVoice 寫死 0 號、Qwen3-ASR 用
        # device_map="auto"，換到別張會兩張卡混用
        default = next((option for option in gpu_options if option.gpu == first), None)
    if default is not None:
        return DeviceMenu(options, default)
    # 沒有能用的裝置，或照舊只看的那一張用不了：原因照舊是顯卡的
    if machine_problem is not None:
        problem = machine_problem
    else:
        assert first is not None  # 看得到顯卡才沒有整台電腦的原因
        problem = _unsupported(first)
    return DeviceMenu(options, None, _nothing_usable(problem, cpu, cpu_is_a_default))


UNSUPPORTED_CARD = "目前的 PyTorch 不支援這張顯卡"
"""架構不在這版 torch 支援的清單裡的顯卡（#11 Q4），在選單上停用時寫的原因。太舊或比這版 torch 新一代都有可能，所以不說
「太舊」；使用者沒有辦法修，只寫原因。"""


def _gpu_option(card: Gpu, problem: str | None = None) -> DeviceOption:
    """PyTorch 看得到的一張顯卡那一列：轉錄用 torch 的編號（``cuda:N``）；``problem`` 是停用時寫的原因。"""
    refusal = None if problem is None else LocalNotReady(
        "unsupported_gpu", f"{problem}（{card.name}），請改選其他裝置或改用 Gemini")
    return DeviceOption(f"GPU-{card.uuid}", f"顯卡｜{card.name}（{round(card.vram_gb)} GB）", gpu_device(card.index),
                        problem, refusal, gpu=card)


NOT_NVIDIA = "不支援：本機只能用 NVIDIA 顯卡"
"""Intel、AMD 顯卡在選單上停用時寫的原因（Q23）。"""


def _display_options(displays: Sequence[DisplayAdapter], cards: Sequence[Gpu],
                     unseen_problem: str) -> list[DeviceOption]:
    """Windows 的顯示卡清單列出的顯卡那幾列，一律停用：PyTorch 看不到的 NVIDIA 顯卡寫 ``unseen_problem``（PyTorch 看得到
    的那幾張已經列過，不重複），Intel、AMD 顯卡寫 :data:`NOT_NVIDIA`；NVIDIA 的在前（修得好）。

    識別是 ``display-<n>``（n 是在清單上的順序，從 0 數），不會和 ``GPU-…``、``cpu`` 撞；停用的不會被選，也就不會被記住。
    """
    unmatched = list(cards)
    nvidia, others = [], []
    for number, adapter in enumerate(displays):
        if adapter.vendor == "nvidia":
            same = next((card for card in unmatched if _same_card(adapter, card)), None)
            if same is not None:
                unmatched.remove(same)
                continue
            nvidia.append(_display_option(number, adapter, unseen_problem))
        else:
            others.append(_display_option(number, adapter, NOT_NVIDIA))
    return [*nvidia, *others]


def _same_card(adapter: DisplayAdapter, card: Gpu) -> bool:
    """Windows 的清單上的這張顯卡就是 PyTorch 看得到的 ``card``：照 PCI 的匯流排與裝置編號對（兩邊的順序不一定相同）；
    有一邊查不到 PCI 位置時照名稱對。"""
    if None in (adapter.pci_bus, adapter.pci_device, card.pci_bus, card.pci_device):
        return adapter.name == card.name
    return (adapter.pci_bus, adapter.pci_device) == (card.pci_bus, card.pci_device)


def _display_option(number: int, adapter: DisplayAdapter, problem: str) -> DeviceOption:
    refusal = LocalNotReady("unsupported_device",
                            f"所選的顯卡（{adapter.name}）不能用來轉錄（{problem}），請改選其他裝置或改用 Gemini")
    return DeviceOption(f"display-{number}", f"顯卡｜{adapter.name}", None, problem, refusal)


def _cpu_unusable(gpu_problem: GpuUnavailable | None, cpu: Cpu, model: str) -> tuple[str, LocalNotReady] | None:
    """CPU 用不了時：選單上寫的原因，以及被選來轉錄時拋的錯；用得了時是 None。"""
    if gpu_problem is not None and not gpu_problem.torch_loaded:
        # PyTorch 本身載入失敗：CPU 也跑不了，原因與下一步和顯卡的相同
        return gpu_problem.problem, LocalNotReady(gpu_problem.reason, gpu_problem.message)
    if model != MOSS_ALIGN:
        # 另外兩個隱藏的模型照舊只在顯卡上跑（Q14）：Qwen3-ASR 與 VibeVoice 的階段寫死顯卡
        problem = f"這個模型（{model}）只能用顯卡轉錄"
        return problem, LocalNotReady("unsupported_device", f"{problem}，不能選 CPU")
    if not cpu.has_enough_memory:
        return (f"記憶體不夠：{_memory_needed(cpu)}",
                LocalNotReady("not_enough_memory",
                              f"記憶體不夠用 CPU 轉錄（{_memory_needed(cpu)}），請改選其他裝置或改用 Gemini"))
    return None


def _memory_needed(cpu: Cpu) -> str:
    """CPU 的記憶體不夠時寫的：大約要多少、這台有多少（Q2）。要多少寫給人看的規格（標示 16 GB 的電腦）；這台有多少寫
    Windows 看得到的總量，不寫實際裝了多少：內顯在 BIOS 保留很多記憶體的 16 GB 電腦，使用者才看得懂為什麼不能用。"""
    shown = cpu.shown_memory_gb
    assert shown is not None  # 查不到記憶體時不擋，走不到這裡
    return f"需要約 {CPU_MEMORY_REQUIREMENT_GB} GB，Windows 看得到的只有 {shown:.1f} GB"


def _nothing_usable(gpu: GpuUnavailable, cpu: Cpu, cpu_is_a_default: bool) -> LocalNotReady:
    """沒有預設的裝置：原因照舊是顯卡的（錯誤碼不變）；CPU 本來可以接手、卻因為記憶體不夠才不行時，訊息另外寫出來。

    PyTorch 載入失敗、照下一步修好也只有 CPU 能用時（:attr:`GpuUnavailable.fix_enables_only_the_cpu`），記憶體不夠的 CPU
    修了也沒用：同樣寫出兩個原因，下一步改用 Gemini。"""
    if cpu_is_a_default and not cpu.has_enough_memory and (gpu.torch_loaded or gpu.fix_enables_only_the_cpu):
        next_step = gpu.next_step if gpu.torch_loaded else "可以改用 Gemini"
        return LocalNotReady(gpu.reason, (
            f"{gpu.problem}，記憶體也不夠用 CPU 轉錄（{_memory_needed(cpu)}），本機轉錄不能用，{next_step}"))
    return LocalNotReady(gpu.reason, gpu.message)


def device_menu(model: str | None = None) -> DeviceMenu:
    """這台電腦這個模型的裝置選單：偵測顯卡（會 import torch）、CPU 與 Windows 的顯示卡清單，交給 :func:`menu_for`。"""
    return menu_for(detect_gpus(), cpu_detection.detect(), display_detection.detect(), model=model,
                    standalone=get_settings().is_standalone)


def ensure_local_ready(model: str | None = None, device: str | None = None) -> DeviceOption:
    """本機轉錄前的前置檢查（由本機轉接器呼叫）；不符合直接拋 :class:`LocalNotReady`，符合時回傳要用的裝置。
    ``device`` 是使用者選的裝置（:attr:`DeviceOption.id`），None 是沒選、用偵測的結果（:meth:`DeviceMenu.pick`）。
    顯卡記憶體不足不在這裡擋（#11 Q2）。

    依序查裝置、所選模型要用的套件（#311）與模型權重（:func:`ensure_installed`）。
    """
    option = device_menu(model).pick(device)
    ensure_installed(model)
    return option


def ensure_installed(model: str | None = None) -> None:
    """所選模型要用的套件（#311）與模型權重都在；缺了拋 :class:`LocalNotReady`。套件排在模型權重前面：套件載入
    不了時，下載好幾 GB 的模型權重也轉錄不了。和用哪個裝置無關。"""
    from app.transcription.local import packages  # 它用到這個模組的模型名稱，在這裡才匯入，免得互相匯入
    unavailable = packages.problem(model)
    if unavailable:
        raise _package_not_ready(unavailable)
    missing = missing_repos(model)
    if missing:
        raise LocalNotReady("missing_weights", _missing_weights_message(model, missing))


def require_package(package: Package) -> ModuleType:
    """匯入本機模型要用的套件（:func:`packages.check`）；匯入不了時拋 :class:`LocalNotReady`，寫明是
    沒裝還是載入失敗（#311）。轉錄前的檢查已經查過一次（結果記住了），直接呼叫推論的地方（例如評測
    工具）也照樣說對原因。"""
    from app.transcription.local import packages
    result = packages.check(package)
    if isinstance(result, packages.PackageUnavailable):
        raise _package_not_ready(result)
    return result


def package_problem(unavailable: PackageUnavailable) -> str:
    """本機模型要用的套件匯入不了的原因，例如「moss-transcribe-diarize 套件載入失敗」；轉錄頁的就緒
    提示、設定頁的「測試」、任務失敗的細節與診斷資訊都寫這句。

    原始錯誤（``detail``）和 PyTorch 的一樣不放進這句，只寫進診斷資訊與日誌（#262）。
    """
    if unavailable.reason == "missing_package":
        if unavailable.missing == unavailable.package:
            return f"缺少 {unavailable.package} 套件"
        return f"缺少 {unavailable.missing} 套件（{unavailable.package} 要用）"
    return f"{unavailable.package} 套件載入失敗"


def _package_not_ready(unavailable: PackageUnavailable) -> LocalNotReady:
    if get_settings().is_standalone:
        next_step = "請回報問題並附上診斷資訊，或改用 Gemini"
    elif unavailable.reason == "missing_package":
        # Docker 模式的本機轉錄在主機的 GPU worker，執行環境是 backend\.venv（README「本機 GPU worker」）
        next_step = ("請依 backend/requirements-standalone.txt 裝進主機的 backend\\.venv，"
                     "再重新啟動 local_worker.bat")
    else:
        next_step = "原始錯誤寫在主機 GPU worker 的日誌，修好後重新啟動 local_worker.bat，或改用 Gemini"
    return LocalNotReady(unavailable.reason,
                         f"{package_problem(unavailable)}，本機轉錄不能用，{next_step}")


def _missing_weights_message(model: str | None, missing: list[str]) -> str:
    listed = ", ".join(missing)
    # 權重卡只在免安裝模式的設定頁（api/local_models.py 回報的 standalone）。Docker 模式在
    # 主機的 GPU worker 轉錄，權重也要下載到主機，改指向在主機執行的下載指令（#123）
    if get_settings().is_standalone:
        return f"本機模型權重尚未下載完成，請至 Settings 頁面下載（缺少: {listed}）"
    return (f"本機模型權重尚未下載完成（缺少: {listed}）。請在主機的 backend 資料夾執行 "
            f"{DOWNLOAD_COMMAND} {normalize_model(model)}")
