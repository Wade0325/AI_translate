from pathlib import Path
from types import SimpleNamespace

import pytest

from app.provider.base import ProgressAndCancel, TranscribeRequest
from app.core.config import get_settings
from app.transcription.local import asr, device_menu, model_process, moss, weights
from app.transcription.local.device import Device, gpu
from app.transcription.local.provider import local_provider
from tests.support import fake_local_models as fake
from tests.support.run_here import RunHere
from tests.support.synthetic_audio import synthetic_audio

SECOND_GPU = Device("cuda:1", "bfloat16")


@pytest.fixture(autouse=True)
def models_run_here(monkeypatch):
    monkeypatch.setattr(model_process, "run", RunHere())


@pytest.fixture
def audio(monkeypatch, tmp_path) -> Path:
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
    monkeypatch.setattr(device_menu, "ensure_local_ready", lambda model, device=None: device_menu.DeviceOption(
        "GPU-test", "顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）", gpu(0)))
    return local_provider(weights.MOSS_ALIGN)


class TestTheAdapterUsesTheFirstCardInBf16:
    def test_moss_runs_on_the_first_card_in_bf16(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert (calls.moss.device, calls.moss.dtype) == ("cuda:0", fake.BFLOAT16)

    def test_with_one_card_the_aligner_is_loaded_as_before(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert calls.aligner_load == {"device_map": "auto", "dtype": fake.BFLOAT16}

    def test_moss_computes_under_bf16_autocast_on_the_first_card(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert (calls.prepared_under, calls.generated_under) == (("cuda", fake.BFLOAT16),) * 2
        assert (calls.features_on, calls.moss_inputs.device) == ("cuda:0", "cuda:0")

    def test_the_aligner_inputs_are_bf16_on_the_first_card(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert [(inputs.device, inputs.dtype) for inputs in calls.aligner_inputs] == [("cuda:0", fake.BFLOAT16)]

    def test_idle_vram_goes_back_to_the_driver_after_each_model(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert calls.cuda.count(("empty_cache", None)) == 2

    def test_single_pass_length_follows_the_memory_of_the_first_card(self, monkeypatch, adapter):
        calls = fake.install(monkeypatch, gpus=1, vram_gib=8.0)
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=4200.0))

        capabilities = adapter.capabilities()

        assert 1500 < capabilities[weights.MOSS_ALIGN].single_pass_seconds < 2000
        assert calls.cuda == [("get_device_properties", "cuda:0")] * 2


class TestTheGivenDeviceIsUsed:
    def test_moss_runs_on_the_given_card_in_the_given_precision(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=2)

        transcribe(audio, SECOND_GPU)

        assert (calls.moss.device, calls.moss.dtype) == ("cuda:1", fake.BFLOAT16)

    def test_moss_inputs_are_prepared_on_the_given_card(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=2)

        transcribe(audio, SECOND_GPU)

        assert (calls.features_on, calls.moss_inputs.device) == ("cuda:1", "cuda:1")

    def test_moss_reads_the_memory_of_the_given_card(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=2)

        transcribe(audio, SECOND_GPU)

        asked = {call for call in calls.cuda if call[0] != "empty_cache"}
        assert asked == {("memory_reserved", "cuda:1"), ("memory_allocated", "cuda:1"),
                         ("max_memory_allocated", "cuda:1"), ("max_memory_reserved", "cuda:1")}

    def test_aligner_may_only_use_the_given_card_and_the_cpu(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=2)

        transcribe(audio, SECOND_GPU)

        assert calls.aligner_load["device_map"] == "auto"
        assert set(calls.aligner_load["max_memory"]) == {1, "cpu"}


CPU = Device("cpu", "float32")


class TestOnTheCpu:
    def test_nothing_touches_the_gpu(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=0)

        result = transcribe(audio, CPU)

        assert calls.cuda == []
        assert result["segments"][0]["words"]

    def test_moss_computes_in_float32_without_autocast(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=0)

        transcribe(audio, CPU)

        assert (calls.moss.device, calls.moss.dtype) == ("cpu", fake.FLOAT32)
        assert (calls.prepared_under, calls.generated_under) == (None, None)

    def test_the_aligner_runs_on_the_cpu_in_float32(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=0)

        transcribe(audio, CPU)

        assert calls.aligner_load == {"device_map": "cpu", "dtype": fake.FLOAT32}
        assert [(inputs.device, inputs.dtype) for inputs in calls.aligner_inputs] == [("cpu", fake.FLOAT32)]


class TestTheAdapterUsesTheChosenDevice:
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
        monkeypatch.setattr(weights, "detect_gpus", lambda: (
            weights.Gpu("NVIDIA GeForce RTX 4090", 24.0, True, uuid="4090", index=0),
            weights.Gpu("NVIDIA GeForce RTX 3060", 12.0, True, uuid="3060", index=1)))
        calls = fake.install(monkeypatch, gpus=2)

        local_provider(weights.MOSS_ALIGN, device="GPU-3060").transcribe(
            audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert (calls.moss.device, calls.moss.dtype) == ("cuda:1", fake.BFLOAT16)
        assert set(calls.aligner_load["max_memory"]) == {1, "cpu"}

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

        assert calls.moss_inputs["input_features"].dtype == fake.FLOAT32

    def test_moss_features_are_left_as_they_are_on_the_gpu(self, monkeypatch, audio, adapter):
        calls = fake.install(monkeypatch, gpus=1)

        adapter.transcribe(audio, TranscribeRequest(model=weights.MOSS_ALIGN, source_lang="ja"), progress())

        assert calls.moss_inputs["input_features"].dtype == fake.FEATURES

    def test_on_the_cpu_the_single_pass_length_is_fixed(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpus", lambda: weights.NO_GPU)

        capabilities = local_provider(weights.MOSS_ALIGN, device="cpu").capabilities()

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
    @pytest.fixture(autouse=True)
    def _setting(self, monkeypatch):
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=4200.0))

    def test_reads_the_memory_of_the_given_card(self, monkeypatch):
        calls = fake.install(monkeypatch, gpus=2, vram_gib=8.0)

        assert 1500 < moss.max_single_pass_seconds(SECOND_GPU) < 2000
        assert calls.cuda == [("get_device_properties", "cuda:1")]

    def test_the_cpu_is_refused_instead_of_getting_the_setting(self, monkeypatch):
        fake.install(monkeypatch, gpus=0)

        with pytest.raises(ValueError, match="cpu"):
            moss.max_single_pass_seconds(CPU)
