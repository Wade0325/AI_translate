"""套件裝了、匯入時卻出錯時，transformers 5.13.0 的延遲載入把原本的 RuntimeError 包成
ModuleNotFoundError（ImportError 的子類別）。這裡改看模組找不找得到（``importlib.util.find_spec``）。
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import threading
from dataclasses import dataclass
from types import ModuleType

from app.transcription.local import weights
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


@dataclass(frozen=True)
class Package:
    name: str
    module: str
    classes: tuple[str, ...]
    """transformers 的類別要取出來才真的匯入（延遲載入）。"""


MOSS = Package("moss-transcribe-diarize", "moss_transcribe_diarize",
               ("MossTranscribeDiarizeForConditionalGeneration", "MossTranscribeDiarizeProcessor"))
QWEN3_ASR = Package("transformers", "transformers", ("Qwen3ASRForConditionalGeneration",))
VIBEVOICE = Package("transformers", "transformers", ("VibeVoiceAsrForConditionalGeneration",))

MODEL_PACKAGES = {
    weights.MOSS_ALIGN: (MOSS,),
    weights.MOSS_QWEN: (MOSS, QWEN3_ASR),
    weights.VIBEVOICE_QWEN: (VIBEVOICE, QWEN3_ASR),
}
"""只列匯入不了就會讓任務失敗的：強制對齊整段失敗時退回片段時間戳、任務照樣完成（``asr._align_with_fallback``），
所以不列對齊器。
"""


@dataclass(frozen=True)
class PackageUnavailable:
    reason: str
    package: str
    missing: str = ""
    detail: str = ""


_results: dict[Package, ModuleType | PackageUnavailable] = {}
_lock = threading.Lock()


def problem(model: str | None) -> PackageUnavailable | None:
    for package in MODEL_PACKAGES[weights.normalize_model(model)]:
        result = check(package)
        if isinstance(result, PackageUnavailable):
            return result
    return None


def check(package: Package) -> ModuleType | PackageUnavailable:
    with _lock:
        if package not in _results:
            _results[package] = _import(package)
        return _results[package]


def quiet_transformers() -> None:
    """transformers 第一次匯入時才讀 ``TRANSFORMERS_VERBOSITY``，之後再設就沒有用，所以要在第一次匯入它之前呼叫。"""
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")


def _import(package: Package) -> ModuleType | PackageUnavailable:
    if not _installed(package.module):
        return _noted(PackageUnavailable("missing_package", package.name, missing=package.name))
    quiet_transformers()
    try:
        module = importlib.import_module(package.module)
        for name in package.classes:
            getattr(module, name)
    except Exception as e:
        root = _root_cause(e)
        missing = _missing_module(root)
        if missing:
            return _noted(PackageUnavailable("missing_package", package.name, missing=missing), e)
        return _noted(PackageUnavailable(
            "package_load_failed", package.name, detail=weights.error_summary(root)), e)
    return module


def _installed(module: str) -> bool:
    if module in sys.modules:
        return True
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return True


def _root_cause(error: BaseException) -> BaseException:
    seen = {id(error)}
    while error.__cause__ is not None and id(error.__cause__) not in seen:
        error = error.__cause__
        seen.add(id(error))
    return error


def _missing_module(error: BaseException) -> str | None:
    if not isinstance(error, ModuleNotFoundError) or not error.name:
        return None
    top = error.name.partition(".")[0]
    return None if _installed(top) else top


def _noted(unavailable: PackageUnavailable,
           error: BaseException | None = None) -> PackageUnavailable:
    if unavailable.reason == "missing_package":
        what = f"沒裝 {unavailable.missing}"
    else:
        what = f"載入失敗（{unavailable.detail}）"
    logger.warning(f"本機轉錄不能用：{unavailable.package} 套件{what}", exc_info=error)
    return unavailable
