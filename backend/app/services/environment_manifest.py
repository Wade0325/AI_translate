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


def describe(provider: str, model: str, device: Optional[str] = None) -> Dict[str, Any]:
    capabilities = model_capabilities(provider, model)
    settings = get_settings()
    return {
        "packages": {name: package(name) for name in PACKAGES},
        **(_device(model, device) if capabilities.queue == LOCAL_QUEUE else {"gpu": None}),
        "model_revisions": model_revisions(model),
        "settings": {
            "remove_silence": capabilities.remove_silence,
            "speech_ratio_skip_threshold": settings.vad_speech_ratio_skip_threshold,
            "single_pass_seconds": capabilities.single_pass_seconds,
            "long_audio_split_threshold_seconds": settings.long_audio_split_threshold_seconds,
            "local_moss_single_pass_max_seconds": settings.local_moss_single_pass_max_seconds,
            "split_retry_min_seconds": settings.transcription_max_duration_seconds,
        },
    }


def for_task(provider: str, model: str, device: Optional[str] = None) -> Dict[str, Any]:
    return {
        "app_version": version.APP_VERSION,
        "provider": provider,
        "model": model,
        **describe(provider, model, device),
    }


def with_model_versions(environment: Dict[str, Any], versions: Sequence[str]) -> Dict[str, Any]:
    return {**environment, "model_versions": list(versions)}


def to_record(environment: Optional[Dict[str, Any]]) -> Optional[str]:
    return None if environment is None else json.dumps(environment, ensure_ascii=False)


def from_record(recorded: Optional[str]) -> Optional[Dict[str, Any]]:
    if not recorded:
        return None
    try:
        environment = json.loads(recorded)
    except ValueError:
        return None
    return environment if isinstance(environment, dict) else None


@functools.cache
def _driver_of_this_process() -> Optional[str]:
    from app.transcription.local import weights

    return weights.nvidia_driver_version()


def forget_driver_version() -> None:
    _driver_of_this_process.cache_clear()


def package(name: str) -> Dict[str, Optional[str]]:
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
    from app.transcription.local import device_menu

    try:
        option = device_menu.detect(model).pick(device)
    except Exception:
        return {"gpu": None}
    if option.gpu is not None:
        return {"gpu": {"name": option.gpu.name, "vram_gb": option.gpu.vram_gb, "driver": _driver_of_this_process(),
                        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES")}}
    return {"gpu": None, "cpu": _cpu(option)}


def _cpu(option: DeviceOption) -> Dict[str, Any]:
    from app.transcription.local.cpu import CPU_SINGLE_PASS_SECONDS, transcription_plan

    assert option.cpu is not None and option.runs_on is not None
    return {"name": option.cpu.name,
            # 不讀這個行程的 torch：伺服器的行程裡 Silero 把它設成 1 條
            "threads": transcription_plan().threads,
            "dtype": option.runs_on.dtype,
            "single_pass_seconds": CPU_SINGLE_PASS_SECONDS}


def model_revisions(model: str) -> Dict[str, str]:
    from app.transcription.local import weights

    return {repo: weights.REPO_REVISIONS[repo] for repo in weights.MODEL_REPOS.get(model, ())}
