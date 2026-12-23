"""轉錄環境的描述：同一段音檔換了環境可能轉出不同的結果，比較轉錄結果之前要先知道環境一不一樣。

記下主要套件的版本、這次用的裝置（顯卡與 NVIDIA 驅動，或 CPU 的型號、執行緒數與精度，#406）、本機模型權重釘住
的 revision，以及去靜音與分段轉錄的設定。評測指令（``python -m tools.eval transcribe``，#37）把它寫進 manifest，
``summary`` 拿基準與 PR 兩邊的 manifest 逐項比對（#276）；任務開始轉錄時也把它記進任務紀錄（:func:`for_task`，
#343），兩邊是同一份描述，不另外寫一份。

用顯卡時記 ``gpu``，和加上裝置之前的寫法完全相同（舊的顯卡基準照樣能比）；用 CPU 時 ``gpu`` 是 None，另外記 ``cpu``。

只讀已安裝套件的中繼資料與設定，不建立供應商轉接器、不載入模型；本機的模型才問裝置（會 import torch）與驅動
（nvidia-smi）。
"""

from __future__ import annotations

import functools
import json
import os
from importlib import metadata
from typing import TYPE_CHECKING, Any, Dict, Optional, Sequence

from app.core import version
from app.core.config import get_settings
from app.provider.base import LOCAL_QUEUE
from app.provider.registry import model_capabilities

if TYPE_CHECKING:
    from app.transcription.local.device_menu import DeviceOption

PACKAGES = ("torch", "transformers", "moss-transcribe-diarize")
"""轉錄結果會隨版本改變的套件（以安裝時的名稱）。"""


def describe(provider: str, model: str, device: Optional[str] = None) -> Dict[str, Any]:
    """這個供應商的這個模型在目前環境裡的描述，可以直接寫成 JSON。``device`` 是使用者選的裝置（GLOSSARY「裝置」），
    None 是沒選、照偵測的結果。

    Raises:
        UnsupportedModelError: 供應商不存在，或模型不屬於它。
    """
    capabilities = model_capabilities(provider, model)
    settings = get_settings()
    return {
        "packages": {name: package(name) for name in PACKAGES},
        **(_device(model, device) if capabilities.queue == LOCAL_QUEUE else {"gpu": None}),
        "model_revisions": model_revisions(model),
        "settings": {
            "remove_silence": capabilities.remove_silence,
            "speech_ratio_skip_threshold": settings.vad_speech_ratio_skip_threshold,
            # 模型能力列出的上限；本機轉接器實際轉錄時可能切得更短（用顯卡時依顯卡容量收斂，用 CPU 時固定 5 分鐘，
            # 記在 cpu.single_pass_seconds）
            "single_pass_seconds": capabilities.single_pass_seconds,
            "long_audio_split_threshold_seconds": settings.long_audio_split_threshold_seconds,
            "local_moss_single_pass_max_seconds": settings.local_moss_single_pass_max_seconds,
            "split_retry_min_seconds": settings.transcription_max_duration_seconds,
        },
    }


def for_task(provider: str, model: str, device: Optional[str] = None) -> Dict[str, Any]:
    """任務開始轉錄時記進任務紀錄的轉錄環境（#343）：:func:`describe` 的內容，加上 app 版本、供應商與
    模型名稱。雲端的模型沒有可以釘住的 revision，``model_revisions`` 是空的，靠模型名稱分辨。

    裝置只有本機的任務（在本機的佇列上轉錄的模型）記，其他的 ``gpu`` 是 None：Gemini 的任務不 import torch、
    不初始化 CUDA。同一個行程只問一次驅動，之後的任務沿用（nvidia-smi 是子行程，見 :func:`forget_driver_version`）。

    Raises:
        UnsupportedModelError: 供應商不存在，或模型不屬於它。
    """
    return {
        "app_version": version.APP_VERSION,
        "provider": provider,
        "model": model,
        **describe(provider, model, device),
    }


def with_model_versions(environment: Dict[str, Any], versions: Sequence[str]) -> Dict[str, Any]:
    """轉錄環境補上回應寫明的模型版本（Gemini 回應的 ``model_version``）：任務完成時才知道（#343）。"""
    return {**environment, "model_versions": list(versions)}


def to_record(environment: Optional[Dict[str, Any]]) -> Optional[str]:
    """轉錄環境寫進任務紀錄的 JSON；沒有時是 None。"""
    return None if environment is None else json.dumps(environment, ensure_ascii=False)


def from_record(recorded: Optional[str]) -> Optional[Dict[str, Any]]:
    """任務紀錄裡的轉錄環境（:func:`to_record` 寫的）；沒有記、或讀不懂時是 None。"""
    if not recorded:
        return None
    try:
        environment = json.loads(recorded)
    except ValueError:
        return None
    return environment if isinstance(environment, dict) else None


@functools.cache
def _driver_of_this_process() -> Optional[str]:
    # 問到 None 也沿用到行程結束：換了驅動要重開程式才看得到
    from app.transcription.local import weights

    return weights.nvidia_driver_version()


def forget_driver_version() -> None:
    """忘掉這個行程問過的 NVIDIA 驅動版本，下一個本機的任務重新問。只給測試用：每個測試換一個假的 nvidia-smi。"""
    _driver_of_this_process.cache_clear()


def package(name: str) -> Dict[str, Optional[str]]:
    """已安裝套件的版本，沒安裝時是 None；``source`` 是從網址（例如固定 commit 的壓縮檔）安裝時的
    網址（pip 記在 direct_url.json，PEP 610），從 PyPI 安裝時是 None。"""
    try:
        distribution = metadata.distribution(name)
    except metadata.PackageNotFoundError:
        return {"version": None, "source": None}
    source = None
    direct_url = distribution.read_text("direct_url.json")
    if direct_url:
        try:
            source = json.loads(direct_url).get("url")
        except ValueError:
            pass
    return {"version": distribution.version, "source": source}


def _device(model: str, device: Optional[str]) -> Dict[str, Any]:
    """這次用的裝置（:meth:`app.transcription.local.device_menu.DeviceMenu.pick`，和轉接器同一套判斷）。

    顯卡：``gpu`` 記名稱、顯存（GB）、NVIDIA 驅動的版本與 ``CUDA_VISIBLE_DEVICES``。驅動是 nvidia-smi 回報的版本
    （例如 ``576.02``），問不到時是 None；換了驅動，同一段音檔可能轉出不同的結果（docs/adr/0009），所以和顯卡一起記。

    CPU：``gpu`` 是 None，``cpu`` 記型號、執行緒數、精度與單次長度：換了其中一樣，同一段音檔都可能轉出不同的結果，
    比較 CPU 和顯卡、或比較兩次用 CPU 的評測時要分得出來。

    挑不出裝置時（沒有 torch、torch 載入失敗、選的裝置用不了）只記 ``gpu`` 是 None：任務接著會失敗，轉錄環境照樣記
    其他項目。
    """
    from app.transcription.local import device_menu

    try:
        option = device_menu.detect(model).pick(device)
    except Exception:  # 沒有 torch、DLL 載入失敗、選的裝置用不了……：不讓整份轉錄環境記不下
        return {"gpu": None}
    if option.gpu is not None:
        return {"gpu": {"name": option.gpu.name, "vram_gb": option.gpu.vram_gb, "driver": _driver_of_this_process(),
                        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES")}}
    return {"gpu": None, "cpu": _cpu(option)}


def _cpu(option: DeviceOption) -> Dict[str, Any]:
    from app.transcription.local.cpu import CPU_SINGLE_PASS_SECONDS, transcription_plan

    # 挑得出來、又不是 PyTorch 看得到的顯卡的，只有 CPU 那一列（Windows 的顯示卡清單列出的顯卡選了會被拒）
    assert option.cpu is not None and option.runs_on is not None
    return {"name": option.cpu.name,
            # 跑模型的行程開的執行緒數（#408）：它照同一個函式設定。不讀這個行程的 torch：伺服器的行程裡 Silero 把
            # 它設成 1 條，評測工具是 torch 的預設
            "threads": transcription_plan().threads,
            "dtype": option.runs_on.dtype,
            "single_pass_seconds": CPU_SINGLE_PASS_SECONDS}


def model_revisions(model: str) -> Dict[str, str]:
    """模型權重釘住的 revision（Hugging Face 的 repo → commit）；只有本機的模型有（權重的清單
    在 :mod:`app.transcription.local.weights`），雲端模型的版本由供應商決定，這裡記不到。"""
    from app.transcription.local import weights

    # 不經 repos_for_model：它把不認得的模型當成預設模型
    return {repo: weights.REPO_REVISIONS[repo] for repo in weights.MODEL_REPOS.get(model, ())}
