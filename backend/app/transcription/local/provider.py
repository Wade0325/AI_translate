"""本機轉接器：在使用者自己的電腦上轉錄，用使用者選的裝置（這台電腦的顯卡或 CPU，#406）。

推論本體在 :mod:`app.transcription.local.asr`，第一次轉錄時才 import：Docker 模式的
容器 worker 與 API 不裝 transformers／CUDA，也要能列出模型能力與驗證模型。

registry 認得的是 :data:`local_provider`：列模型能力不建立轉接器、不碰顯卡。
轉接器（:class:`LocalProvider`）只在真的要轉錄的行程建立（Docker 模式的 GPU worker、
免安裝模式），單次長度在那裡才依裝置決定：顯卡照顯卡記憶體收斂，CPU 用固定的長度。
"""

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
"""模型的名稱；畫面列出的模型與順序依 ``weights.MODEL_REPOS``（:data:`HIDDEN_MODELS` 除外），
第一個是預設。"""

HIDDEN_MODELS = frozenset({weights.MOSS_QWEN, weights.VIBEVOICE_QWEN})
"""畫面上不列出的本機模型（#20）：選單只留預設的 moss-align，設定頁也不提供這兩個模型的權重下載。
後端照樣接受，留給評測（例如 tools/eval 的第二假設）與之後的版本（校正介面的分歧標示要它們的
``text_alt``）；權重用 ``download_weights`` 指令下載。"""


def _single_pass_limit_seconds(model: str) -> float:
    """不查顯卡就知道的單次長度上限。MOSS 整檔一次分離說話者，編號才會一致，上限取
    設定值與上下文上限；VibeVoice 是依全域切段設定設計的。"""
    if weights.is_moss_model(model):
        from app.transcription.local import moss
        return moss.single_pass_limit_seconds()
    return get_settings().long_audio_split_threshold_seconds


def _single_pass_seconds_on(model: str, device: Device) -> float:
    """在 ``device`` 上的單次長度：CPU 每台電腦都用同一個固定的長度，5 分鐘（#402 Q6、Q28，見
    :data:`app.transcription.local.cpu.CPU_SINGLE_PASS_SECONDS`）；顯卡上的 MOSS 再依那張顯卡的顯存收斂（會 import torch）。"""
    if not device.is_gpu:
        return CPU_SINGLE_PASS_SECONDS
    if weights.is_moss_model(model):
        from app.transcription.local import moss
        return moss.max_single_pass_seconds(device)
    return _single_pass_limit_seconds(model)


def vram_notice(model: str | None, gpu: weights.Gpu) -> str | None:
    """用這張顯卡轉錄這個模型時，顯卡記憶體低於最低需求的提示（#11 Q2，見
    :func:`weights.vram_notice`）；記憶體夠時是 None。單次長度和轉錄時一樣依這張顯卡收斂。
    """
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
        # Docker 模式的 GPU worker 是 solo pool，送 terminate 會在 worker 端拋
        # NotImplementedError；執行中的任務靠取消旗標在數秒內自行停下
        can_terminate=False,
        # 各段說話者分離互相獨立，拼接後 [S0]/[S1] 會指向不同人
        split_retry_on_failure=False,
        # MOSS 轉長音檔時可能約輸出 16k token 就自己停下（#94），從停下的地方附近接續；接續段的
        # 說話者編號靠重疊區配對回來。舊版的 VibeVoice 不接續
        continuation=weights.is_moss_model(model),
        # MOSS 只在單次輸入內編號說話者：分段轉錄合併時用 CAM++ 把各段的編號對齊（#93）。舊版的
        # VibeVoice 不對齊
        align_speakers_across_chunks=weights.is_moss_model(model),
        # MOSS 不能指定說話者人數（寫進提示詞會讓輸出不帶時間戳），又常多分：使用者選了 2 到 8 人時，用 CAM++
        # 照聲音收斂到所選人數（#377）
        converge_to_speaker_count=weights.is_moss_model(model),
        accepts_prompt=False,
        accepts_user_text=False,
        supports_batch=False,
        supports_flex=False,
        pricing="free",
        # 不剪靜音（#95）：剪掉靜音之後 MOSS 的說話者分離變差，同一位旁白 47% 的行被拆成兩位，
        # 處理時間只省 5%。照樣找出靜音當分段轉錄的切點
        remove_silence=False,
    )


def _declared_capabilities() -> Dict[str, ModelCapabilities]:
    """每個本機模型不碰顯卡就知道的模型能力；單次長度是上限。"""
    return {model: _capabilities(model) for model in weights.MODEL_REPOS}


class LocalProvider:
    def __init__(self, model: str, api_key: str = "", device: str | None = None):
        # 先確認選的裝置用得了、所選模型的套件與權重齊備，缺什麼直接以明確訊息失敗（ValueError），
        # 不在任務裡默默下載好幾 GB。device 是使用者選的裝置，None 是沒選、照偵測的結果
        option = device_menu.ensure_local_ready(model, device)
        assert option.runs_on is not None  # 挑得出來的都是能用的裝置
        # 本機的模型用哪個裝置、什麼精度跑，由轉接器決定、傳給 MOSS 與強制對齊
        self._device = option.runs_on

    def capabilities(self) -> Dict[str, ModelCapabilities]:
        """這台機器上的模型能力：分段轉錄照這裡的單次長度切（顯卡依它的顯存收斂過，CPU 用固定的長度）。"""
        return {model: replace(capabilities,
                               single_pass_seconds=_single_pass_seconds_on(model, self._device))
                for model, capabilities in _declared_capabilities().items()}

    def transcribe(
        self, audio_path: Path, request: TranscribeRequest, progress: ProgressAndCancel,
    ) -> TranscriptionTaskResult:
        # 延遲 import：見模組說明
        from app.transcription.local.asr import transcribe_with_local_models

        return TranscriptionTaskResult.model_validate(transcribe_with_local_models(
            audio_path, request.source_lang, progress, model=request.model, device=self._device))

    def release(self) -> None:
        # 模型與暫存 wav 在每次轉錄結束時就已釋放
        pass


class _LocalProviderFactory:
    """registry 認得的本機供應商：列模型能力不建立轉接器、不碰顯卡（API 行程與模型能力
    端點都會列，Docker 模式的 API 容器沒有顯卡）；呼叫它建立一個任務專用的轉接器。"""

    # 在使用者自己的電腦上轉錄，不用 API 金鑰；設定頁的「測試」查轉錄那台機器的裝置與權重
    info = ProviderInfo(label="本機", requires_api_key=False, model_labels=MODEL_LABELS,
                        checks_transcribing_machine=True, hidden_models=HIDDEN_MODELS)

    @staticmethod
    def capabilities() -> Dict[str, ModelCapabilities]:
        return _declared_capabilities()

    def __call__(self, model: str, api_key: str = "", *, device: str | None = None) -> LocalProvider:
        return LocalProvider(model, api_key, device)

    @staticmethod
    def check_ready(model: str, api_key: str = "", *, device: str | None = None) -> str:
        """設定頁的「測試」：和轉錄前的檢查相同，查這個行程看得到的裝置與這個模型的模型權重，
        不載入模型，寫出會用哪個裝置。``device`` 是轉錄頁選的裝置，設定頁不帶（照偵測的結果）。
        查的是轉錄那台機器（``checks_transcribing_machine``），哪個行程能問由呼叫端依執行模式決定。"""
        option = device_menu.ensure_local_ready(model, device)
        return f"本機已就緒：{option.label}，{MODEL_LABELS.get(model, model)} 的模型權重都已下載"


local_provider = _LocalProviderFactory()
