from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Dict

from app.core.config import get_settings
from app.provider.base import (
    LOCAL_QUEUE,
    ModelCapabilities,
    ProgressAndCancel,
    ProviderInfo,
    TranscribeRequest,
)
from app.transcription.local import device_menu, weights
from app.transcription.local.cpu import CPU_SINGLE_PASS_SECONDS
from app.transcription.local.device import Device
from app.services.transcription.models import TranscriptionTaskResult


MODEL_LABELS = {
    weights.MOSS_ALIGN: "MOSS-Transcribe-Diarize",
    weights.MOSS_QWEN: "MOSS + Qwen3-ASR",
    weights.VIBEVOICE_QWEN: "VibeVoice + Qwen3-ASR（舊版）",
}

HIDDEN_MODELS = frozenset({weights.MOSS_QWEN, weights.VIBEVOICE_QWEN})


def _single_pass_limit_seconds(model: str) -> float:
    if weights.is_moss_model(model):
        from app.transcription.local import moss
        return moss.single_pass_limit_seconds()
    return get_settings().long_audio_split_threshold_seconds


def _single_pass_seconds_on(model: str, device: Device) -> float:
    if not device.is_gpu:
        return CPU_SINGLE_PASS_SECONDS
    if weights.is_moss_model(model):
        from app.transcription.local import moss
        return moss.max_single_pass_seconds(device)
    return _single_pass_limit_seconds(model)


def vram_notice(model: str | None, gpu: weights.Gpu) -> str | None:
    if weights.is_moss_model(model):
        from app.transcription.local import moss
        seconds = moss.single_pass_seconds_for_vram(gpu.vram_gb)
    else:
        seconds = _single_pass_limit_seconds(weights.normalize_model(model))
    return weights.vram_notice(gpu.vram_gb, seconds)


def _capabilities(model: str) -> ModelCapabilities:
    return ModelCapabilities(
        single_pass_seconds=_single_pass_limit_seconds(model),
        queue=LOCAL_QUEUE,
        # Docker 模式的 GPU worker 是 solo pool，送 terminate 會在 worker 端拋 NotImplementedError
        can_terminate=False,
        split_retry_on_failure=False,
        continuation=weights.is_moss_model(model),
        # MOSS 只在單次輸入內編號說話者
        align_speakers_across_chunks=weights.is_moss_model(model),
        # MOSS 不能指定說話者人數（寫進提示詞會讓輸出不帶時間戳），又常多分
        converge_to_speaker_count=weights.is_moss_model(model),
        accepts_prompt=False,
        accepts_user_text=False,
        supports_batch=False,
        supports_flex=False,
        pricing="free",
        # 剪掉靜音之後 MOSS 的說話者分離變差，同一位旁白 47% 的行被拆成兩位，處理時間只省 5%
        remove_silence=False,
    )


def _declared_capabilities() -> Dict[str, ModelCapabilities]:
    return {model: _capabilities(model) for model in weights.MODEL_REPOS}


class LocalProvider:
    def __init__(self, model: str, api_key: str = "", device: str | None = None):
        option = device_menu.ensure_local_ready(model, device)
        assert option.runs_on is not None
        self._device = option.runs_on

    def capabilities(self) -> Dict[str, ModelCapabilities]:
        return {model: replace(capabilities,
                               single_pass_seconds=_single_pass_seconds_on(model, self._device))
                for model, capabilities in _declared_capabilities().items()}

    def transcribe(
        self, audio_path: Path, request: TranscribeRequest, progress: ProgressAndCancel,
    ) -> TranscriptionTaskResult:
        from app.transcription.local.asr import transcribe_with_local_models

        return TranscriptionTaskResult.model_validate(transcribe_with_local_models(
            audio_path, request.source_lang, progress, model=request.model, device=self._device))

    def release(self) -> None:
        pass


class _LocalProviderFactory:
    info = ProviderInfo(label="本機", requires_api_key=False, model_labels=MODEL_LABELS,
                        checks_transcribing_machine=True, hidden_models=HIDDEN_MODELS)

    @staticmethod
    def capabilities() -> Dict[str, ModelCapabilities]:
        return _declared_capabilities()

    def __call__(self, model: str, api_key: str = "", *, device: str | None = None) -> LocalProvider:
        return LocalProvider(model, api_key, device)

    @staticmethod
    def check_ready(model: str, api_key: str = "", *, device: str | None = None) -> str:
        option = device_menu.ensure_local_ready(model, device)
        return f"本機已就緒：{option.label}，{MODEL_LABELS.get(model, model)} 的模型權重都已下載"


local_provider = _LocalProviderFactory()
