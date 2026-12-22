"""裝置選單怎麼列、預選哪一個、什麼時候停用（#406）：照偵測的結果決定的純函式 :func:`weights.menu_for`。

偵測本身（torch、Windows 的登錄檔與記憶體）不在這裡測：顯卡的偵測見 tests/unit/test_gpu_detection.py。
"""
import sys

import pytest

from app.transcription.local import cpu, weights
from app.transcription.local.cpu import Cpu

REAL_DETECT = cpu.detect
"""真的偵測：tests/conftest.py 的 ``test_cpu`` 在每個測試把 ``cpu.detect`` 換成假的，這裡在換之前先留著。"""

RTX_4080 = weights.Gpu("NVIDIA GeForce RTX 4080 SUPER", 16.0, True,
                       uuid="c4a26d6e-f99e-efda-2728-7682d6d22d21")
RTX_4080_ID = "GPU-c4a26d6e-f99e-efda-2728-7682d6d22d21"
DESKTOP = Cpu("Intel Core i7-12700K", memory_gb=64.0)


def menu_for(gpu, cpu, *, model=weights.MOSS_ALIGN, standalone=True) -> weights.DeviceMenu:
    return weights.menu_for(gpu, cpu, model=model, standalone=standalone)


def rows(menu: weights.DeviceMenu) -> list[tuple[str, str, bool]]:
    return [(option.id, option.label, option.available) for option in menu.options]


class TestWithAGpu:
    def test_lists_the_gpu_then_the_cpu_and_preselects_the_gpu(self):
        menu = menu_for(RTX_4080, DESKTOP)

        assert rows(menu) == [(RTX_4080_ID, "顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）", True),
                              ("cpu", "CPU｜Intel Core i7-12700K", True)]
        assert menu.default is not None and menu.default.id == RTX_4080_ID

    def test_with_too_little_memory_the_cpu_is_listed_but_disabled(self):
        menu = menu_for(RTX_4080, Cpu("Intel Core i5-8250U", memory_gb=8.0))

        assert [(option.id, option.problem) for option in menu.options] == [
            (RTX_4080_ID, None), ("cpu", "記憶體不夠：需要約 16 GB，這台電腦有 8 GB")]
        assert menu.default is not None and menu.default.id == RTX_4080_ID


class TestWithoutAGpu:
    """目標機種：只有 Intel 內顯的文書筆電（PyTorch 看不到 NVIDIA 顯卡）。"""

    def test_lists_only_the_cpu_and_preselects_it(self):
        menu = menu_for(weights.NO_GPU, Cpu("Intel Core i5-1135G7", memory_gb=16.0))

        assert rows(menu) == [("cpu", "CPU｜Intel Core i5-1135G7", True)]
        assert menu.default is not None and menu.default.id == "cpu"

    def test_a_16_gb_laptop_that_reports_less_is_not_blocked(self):
        # Windows 讀不到實際裝了多少時，看得到的總量會扣掉硬體保留的部分：16 GB 的筆電可能只有約 15.7 GB
        menu = menu_for(weights.NO_GPU, Cpu("Intel Core i5-1135G7", memory_gb=15.7))

        assert menu.default is not None and menu.default.id == "cpu"

    def test_a_12_gb_laptop_cannot_use_the_cpu(self):
        menu = menu_for(weights.NO_GPU, Cpu("Intel Core i5-1135G7", memory_gb=11.7))

        assert [(option.id, option.problem) for option in menu.options] == [
            ("cpu", "記憶體不夠：需要約 16 GB，這台電腦有 12 GB")]
        assert menu.default is None


def not_ready(menu: weights.DeviceMenu, device: str | None = None) -> weights.LocalNotReady:
    with pytest.raises(weights.LocalNotReady) as caught:
        menu.pick(device)
    return caught.value


class TestNeitherTheGpuNorTheCpu:
    """顯卡和 CPU 都用不了：本機不能用，照現在的提示改用 Gemini（#11 Q1、Q17）。"""

    def test_without_a_gpu_and_with_too_little_memory(self):
        error = not_ready(menu_for(weights.NO_GPU, Cpu("Intel Core i5-8250U", memory_gb=8.0)))

        # 原因照舊是顯卡的（錯誤碼不變），訊息另外寫出 CPU 為什麼也不行
        assert error.reason == "no_gpu"
        assert str(error) == ("這台電腦沒有可用的 NVIDIA 顯卡，記憶體也不夠用 CPU 轉錄（需要約 16 GB，"
                              "這台電腦有 8 GB），本機轉錄不能用，可以改用 Gemini")

    def test_when_pytorch_does_not_load_the_cpu_cannot_run_either(self):
        torch_failed = weights.GpuUnavailable(
            "torch_load_failed", "PyTorch 載入失敗",
            "重新開機後再試；還是一樣的話，請回報問題並附上診斷資訊，或改用 Gemini", torch_loaded=False)

        menu = menu_for(torch_failed, DESKTOP)

        assert [(option.id, option.problem) for option in menu.options] == [("cpu", "PyTorch 載入失敗")]
        error = not_ready(menu)
        assert (error.reason, str(error)) == ("torch_load_failed", torch_failed.message)


class TestOnlyTheDefaultModelRunsOnTheCpu:
    """另外兩個隱藏的本機模型照舊只在顯卡上跑（Q14）：Qwen3-ASR 與 VibeVoice 的階段寫死顯卡。"""

    def test_the_cpu_is_disabled_for_a_hidden_model(self):
        menu = menu_for(RTX_4080, DESKTOP, model=weights.MOSS_QWEN)

        assert [(option.id, option.problem) for option in menu.options] == [
            (RTX_4080_ID, None), ("cpu", "這個模型（moss-qwen3-asr）只能用顯卡轉錄")]
        assert menu.default is not None and menu.default.id == RTX_4080_ID

    def test_choosing_the_cpu_for_a_hidden_model_is_refused_not_moved_to_the_gpu(self):
        error = not_ready(menu_for(RTX_4080, DESKTOP, model=weights.VIBEVOICE_QWEN), "cpu")

        assert error.reason == "unsupported_device"
        assert "vibevoice-qwen3-asr" in str(error) and "只能用顯卡" in str(error)

    def test_without_a_gpu_a_hidden_model_says_why_the_gpu_is_missing(self):
        error = not_ready(menu_for(weights.NO_GPU, DESKTOP, model=weights.MOSS_QWEN))

        assert (error.reason, str(error)) == ("no_gpu", weights.NO_GPU.message)


class TestDockerMode:
    """Docker 模式照舊只用顯卡、不顯示裝置選單（Q14）：主機的 GPU worker 不會自己落到 CPU。評測指令
    （``python -m tools.eval transcribe``）用預設的設定跑，也是 Docker 模式，所以明確選了 CPU 時照用。"""

    def test_the_cpu_is_never_the_default(self):
        error = not_ready(menu_for(weights.NO_GPU, DESKTOP, standalone=False))

        assert (error.reason, str(error)) == ("no_gpu", weights.NO_GPU.message)

    def test_an_explicit_cpu_is_used(self):
        assert menu_for(RTX_4080, DESKTOP, standalone=False).pick("cpu").id == "cpu"


class TestPickingTheChosenDevice:
    """送出任務時帶了裝置：用得了就用它；用不了時任務失敗並寫原因，不悄悄換成別的裝置（Q13）。"""

    def test_the_chosen_device_is_used(self):
        menu = menu_for(RTX_4080, DESKTOP)

        assert menu.pick("cpu").runs_on.name == "cpu"
        assert menu.pick(RTX_4080_ID).runs_on.name == "cuda:0"

    def test_a_cpu_without_enough_memory_is_refused(self):
        error = not_ready(menu_for(RTX_4080, Cpu("Intel Core i5-8250U", memory_gb=8.0)), "cpu")

        assert error.reason == "not_enough_memory"
        assert "需要約 16 GB，這台電腦有 8 GB" in str(error)

    def test_a_device_this_computer_does_not_have_is_refused(self):
        error = not_ready(menu_for(RTX_4080, DESKTOP), "GPU-00000000-0000-0000-0000-000000000000")

        assert error.reason == "unsupported_device"
        assert "GPU-00000000-0000-0000-0000-000000000000" in str(error)


class TestCpuName:
    """CPU 那一列只寫型號（Q23）：Windows 登錄檔的 ProcessorNameString 拿掉商標符號、世代與時脈。"""

    @pytest.mark.parametrize("reported, shown", [
        ("12th Gen Intel(R) Core(TM) i7-12700K", "Intel Core i7-12700K"),
        ("11th Gen Intel(R) Core(TM) i5-1135G7 @ 2.40GHz", "Intel Core i5-1135G7"),
        ("Intel(R) Core(TM) i7-8700 CPU @ 3.20GHz", "Intel Core i7-8700"),
        ("Intel(R) Core(TM) Ultra 7 155H", "Intel Core Ultra 7 155H"),
        ("AMD Ryzen 7 5800H with Radeon Graphics         ", "AMD Ryzen 7 5800H with Radeon Graphics"),
        ("", "CPU"),
    ])
    def test_shows_the_model_name(self, reported, shown):
        assert cpu.clean_name(reported) == shown

    @pytest.mark.skipif(sys.platform != "win32", reason="讀 Windows 的登錄檔與記憶體")
    def test_this_windows_computer_reports_a_name_and_its_memory(self):
        found = REAL_DETECT()

        assert found.name and found.name != "CPU" and "(R)" not in found.name
        assert found.memory_gb is not None and found.memory_gb >= 2
