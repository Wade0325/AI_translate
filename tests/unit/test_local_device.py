"""本機的模型用呼叫端給的裝置與精度跑（#405）：本機的轉接器決定裝置與精度，MOSS 與強制對齊照用。

torch、transformers、accelerate 與 MOSS 套件換成 tests/support/fake_local_models.py 的假模組，其餘跑真的程式：看模型與
輸入放到哪個裝置、用什麼精度運算，以及用 CPU 時有沒有碰顯卡專用的 ``torch.cuda``。顯卡上的輸出是不是逐位元組不變，
照 ADR 0009 跑顯卡評測。
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.provider.base import ProgressAndCancel, TranscribeRequest
from app.core.config import get_settings
from app.transcription.local import asr, device_menu, model_process, moss, weights
from app.transcription.local.device import FIRST_GPU, Device
from app.transcription.local.provider import local_provider
from tests.support import fake_local_models as fake
from tests.support.run_here import RunHere
from tests.support.synthetic_audio import synthetic_audio

SECOND_GPU = Device("cuda:1", "bfloat16")


@pytest.fixture(autouse=True)
def models_run_here(monkeypatch):
    """用 CPU 時 MOSS 與強制對齊各在獨立的行程裡跑（#408）：這裡換成在同一個行程裡執行，假模組才看得到模型放在哪、
    用什麼精度。跑模型的行程本身在 tests/integration/test_model_process.py 測。"""
    monkeypatch.setattr(model_process, "run", RunHere())


@pytest.fixture
def audio(monkeypatch, tmp_path) -> Path:
    """要轉錄的音檔：轉成的 16 kHz wav 直接給（不跑 ffmpeg），模型權重當成都在。"""
    wav = tmp_path / "in_mono16k.wav"
    wav.write_bytes(synthetic_audio(voiced=[(0.0, 3.0)]))
    monkeypatch.setattr(asr, "_to_mono", lambda path, rate: wav)
    monkeypatch.setattr(weights, "repo_is_ready", lambda repo: True)
    monkeypatch.setattr(weights, "resolve_repo", lambda repo: str(tmp_path / repo))
    return tmp_path / "in.m4a"


def progress() -> ProgressAndCancel:
    return ProgressAndCancel(report=lambda text: None, cancel_requested=lambda: False)


def transcribe(audio: Path, device: Device) -> dict:
    return asr.transcribe_with_local_models(audio, "ja", progress(), model=weights.MOSS_ALIGN, device=device)


@pytest.fixture
def adapter(monkeypatch):
    """本機的轉接器（moss-align），用第一張顯卡；轉錄前的檢查當成都過了（tests/unit/test_gpu_detection.py 測它）。"""
    monkeypatch.setattr(device_menu, "ensure_local_ready", lambda model, device=None: device_menu.DeviceOption(
        "GPU-test", "顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）", FIRST_GPU))
    return local_provider(weights.MOSS_ALIGN)


class TestTheAdapterUsesTheFirstCardInBf16:
    """本機的轉接器現在傳的是第一張顯卡、bf16，和改動前寫死的相同。"""

    def test_moss_runs_on_the_first_card_in_bf16(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert (calls.moss.device, calls.moss.dtype) == ("cuda:0", fake.BFLOAT16)

    def test_with_one_card_the_aligner_is_loaded_as_before(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        # 只給 device_map="auto"，和改動前一樣。給了 max_memory，transformers 就不在顯卡與 CPU 各留一成的緩衝，
        # 顯卡快滿時放法會和改動前不同
        assert calls.aligner_load == {"device_map": "auto", "dtype": fake.BFLOAT16}

    def test_moss_computes_under_bf16_autocast_on_the_first_card(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        # 算音訊特徵與生成都在顯卡的 bf16 autocast 裡，和改動前一樣；特徵與輸入在第一張顯卡上
        assert (calls.prepared_under, calls.generated_under) == (("cuda", fake.BFLOAT16),) * 2
        assert (calls.features_on, calls.moss_inputs.device) == ("cuda:0", "cuda:0")

    def test_the_aligner_inputs_are_bf16_on_the_first_card(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert [(inputs.device, inputs.dtype) for inputs in calls.aligner_inputs] == [("cuda:0", fake.BFLOAT16)]

    def test_idle_vram_goes_back_to_the_driver_after_each_model(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        # MOSS 用完、強制對齊用完各還一次（假的顯存沒有閒置到要在生成中還）
        assert calls.cuda.count(("empty_cache", None)) == 2

    def test_single_pass_length_follows_the_memory_of_the_first_card(self, monkeypatch, adapter):
        calls = fake.install(monkeypatch, gpus=1, vram_gib=8.0)
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=4200.0))

        capabilities = adapter.capabilities()

        # 8 GB 的卡約 26 分鐘一段（設定的上限是 70 分鐘）；問的是第一張顯卡的記憶體
        assert 1500 < capabilities[weights.MOSS_ALIGN].single_pass_seconds < 2000
        assert calls.cuda == [("get_device_properties", "cuda:0")] * 2  # moss-align 與 moss-qwen3-asr


class TestTheGivenDeviceIsUsed:
    """moss-align 的路上（MOSS、強制對齊）照傳入的裝置與精度跑，沒有寫死第一張顯卡或 bf16。"""

    def test_moss_runs_on_the_given_card_in_the_given_precision(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=2)

        transcribe(audio, SECOND_GPU)

        assert (calls.moss.device, calls.moss.dtype) == ("cuda:1", fake.BFLOAT16)

    def test_moss_inputs_are_prepared_on_the_given_card(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=2)

        transcribe(audio, SECOND_GPU)

        # 音訊特徵在那張顯卡上算，輸入也搬到那張顯卡
        assert (calls.features_on, calls.moss_inputs.device) == ("cuda:1", "cuda:1")

    def test_moss_reads_the_memory_of_the_given_card(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=2)

        transcribe(audio, SECOND_GPU)

        # 生成中看閒置的顯存（#326）、log 寫的顯存峰值，問的都是那張顯卡，不是目前的那張（第一張）
        asked = {call for call in calls.cuda if call[0] != "empty_cache"}
        assert asked == {("memory_reserved", "cuda:1"), ("memory_allocated", "cuda:1"),
                         ("max_memory_allocated", "cuda:1"), ("max_memory_reserved", "cuda:1")}

    def test_aligner_may_only_use_the_given_card_and_the_cpu(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=2)

        transcribe(audio, SECOND_GPU)

        # 照舊交給 transformers 放：顯卡快滿時把一部分放到 CPU，照樣有逐字時間。但只能用那張顯卡與 CPU，
        # 不會分到第一張顯卡
        assert calls.aligner_load["device_map"] == "auto"
        assert set(calls.aligner_load["max_memory"]) == {1, "cpu"}


CPU = Device("cpu", "float32")


class TestOnTheCpu:
    """用 CPU（float32）時，MOSS 與強制對齊都在 CPU 上用 float32 跑，不跑顯卡專用的事：把閒置的顯存還給驅動、
    生成中看閒置的顯存、記顯存峰值。"""

    def test_nothing_touches_the_gpu(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=0)

        result = transcribe(audio, CPU)

        assert calls.cuda == []
        # 一路跑完：強制對齊出錯時會退回片段時間戳、不往外丟，所以也看逐字時間有沒有對出來
        assert result["segments"][0]["words"]

    def test_moss_computes_in_float32_without_autocast(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=0)

        transcribe(audio, CPU)

        assert (calls.moss.device, calls.moss.dtype) == ("cpu", fake.FLOAT32)
        # 算音訊特徵與生成都不開 autocast：精度已經是 float32（CPU 的 autocast 也不收 float32，會警告後自己關掉）
        assert (calls.prepared_under, calls.generated_under) == (None, None)

    def test_the_aligner_runs_on_the_cpu_in_float32(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=0)

        transcribe(audio, CPU)

        assert calls.aligner_load == {"device_map": "cpu", "dtype": fake.FLOAT32}
        assert [(inputs.device, inputs.dtype) for inputs in calls.aligner_inputs] == [("cpu", fake.FLOAT32)]


class TestTheAdapterUsesTheChosenDevice:
    """本機的轉接器照使用者選的裝置跑（#406）：選 CPU 時 MOSS 與強制對齊在 CPU 上用 float32 跑，單次長度用 CPU 固定的
    長度；沒選時照偵測的結果。偵測換成假的（tests/unit/test_local_devices.py 測選單的規則）。"""

    @pytest.fixture(autouse=True)
    def _standalone_without_gpu_problems(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "app_mode", "standalone")
        monkeypatch.setattr(weights, "repo_is_ready", lambda repo: True)

    def test_choosing_the_cpu_runs_both_models_on_the_cpu_in_float32(self, monkeypatch, audio):
        monkeypatch.setattr(weights, "detect_gpus", lambda: (weights.Gpu("NVIDIA GeForce RTX 4080 SUPER", 16.0, True,
                                                                         uuid="c4a26d6e"),))
        calls = fake.install(monkeypatch, gpus=0)

        local_provider(weights.MOSS_ALIGN, device="cpu").transcribe(
            audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert (calls.moss.device, calls.moss.dtype) == ("cpu", fake.FLOAT32)
        assert calls.aligner_load == {"device_map": "cpu", "dtype": fake.FLOAT32}
        assert calls.cuda == []

    def test_choosing_the_second_card_runs_both_models_on_it(self, monkeypatch, audio):
        # 第一張的顯卡記憶體比較大、是預設；使用者改選第二張（#407）
        monkeypatch.setattr(weights, "detect_gpus", lambda: (
            weights.Gpu("NVIDIA GeForce RTX 4090", 24.0, True, uuid="4090", index=0),
            weights.Gpu("NVIDIA GeForce RTX 3060", 12.0, True, uuid="3060", index=1)))
        calls = fake.install(monkeypatch, gpus=2)

        local_provider(weights.MOSS_ALIGN, device="GPU-3060").transcribe(
            audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert (calls.moss.device, calls.moss.dtype) == ("cuda:1", fake.BFLOAT16)
        assert set(calls.aligner_load["max_memory"]) == {1, "cpu"}  # 強制對齊只用那張顯卡與 CPU

    def test_without_a_choice_the_card_with_the_most_memory_is_used(self, monkeypatch, audio):
        monkeypatch.setattr(weights, "detect_gpus", lambda: (
            weights.Gpu("NVIDIA GeForce RTX 3060", 12.0, True, uuid="3060", index=0),
            weights.Gpu("NVIDIA GeForce RTX 4090", 24.0, True, uuid="4090", index=1)))
        calls = fake.install(monkeypatch, gpus=2)

        local_provider(weights.MOSS_ALIGN).transcribe(
            audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert calls.moss.device == "cuda:1"

    def test_moss_features_are_float32_on_the_cpu(self, monkeypatch, audio):
        monkeypatch.setattr(weights, "detect_gpus", lambda: weights.NO_GPU)
        calls = fake.install(monkeypatch, gpus=0)

        local_provider(weights.MOSS_ALIGN, device="cpu").transcribe(
            audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        # 不開 autocast，輸入特徵要和模型同一個精度
        assert calls.moss_inputs["input_features"].dtype == fake.FLOAT32

    def test_moss_features_are_left_as_they_are_on_the_gpu(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        # 顯卡在 bf16 的 autocast 裡算，特徵照處理器給的（和改動前一樣，顯卡的輸出才不變）
        assert calls.moss_inputs["input_features"].dtype == fake.FEATURES

    def test_on_the_cpu_the_single_pass_length_is_fixed(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpus", lambda: weights.NO_GPU)

        capabilities = local_provider(weights.MOSS_ALIGN, device="cpu").capabilities()

        # 5 分鐘（#404 的實測、#402 Q28）：每台用 CPU 的電腦切法都一樣（Q6）
        assert capabilities[weights.MOSS_ALIGN].single_pass_seconds == 300

    def test_without_a_choice_it_uses_what_was_detected(self, monkeypatch, audio):
        monkeypatch.setattr(weights, "detect_gpus", lambda: weights.NO_GPU)
        calls = fake.install(monkeypatch, gpus=0)

        local_provider(weights.MOSS_ALIGN).transcribe(
            audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert calls.moss.device == "cpu"

    def test_a_hidden_model_on_the_cpu_is_refused(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpus", lambda: weights.NO_GPU)

        with pytest.raises(weights.LocalNotReady) as caught:
            local_provider(weights.MOSS_QWEN, device="cpu")

        assert caught.value.reason == "unsupported_device"


class TestSinglePassLength:
    """MOSS 的單次長度照傳入那張顯卡的記憶體算；CPU 沒有顯卡記憶體可以算。"""

    @pytest.fixture(autouse=True)
    def _setting(self, monkeypatch):
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=4200.0))

    def test_reads_the_memory_of_the_given_card(self, monkeypatch):
        calls = fake.install(monkeypatch, gpus=2, vram_gib=8.0)

        assert 1500 < moss.max_single_pass_seconds(SECOND_GPU) < 2000
        assert calls.cuda == [("get_device_properties", "cuda:1")]

    def test_the_cpu_is_refused_instead_of_getting_the_setting(self, monkeypatch):
        # 查不到顯卡記憶體時不收斂，拿到設定的上限（70 分鐘）：CPU 一次放不下（整檔推算要 20 GB 以上），
        # 所以不讓 CPU 悄悄走這條，CPU 的單次長度另外定（#406）
        fake.install(monkeypatch, gpus=0)

        with pytest.raises(ValueError, match="cpu"):
            moss.max_single_pass_seconds(CPU)
