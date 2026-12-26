import sys

import pytest

from app.transcription.local import cpu, device_menu, weights
from app.transcription.local.cpu import Cpu
from app.transcription.local.device import Device
from app.transcription.local.displays import DisplayAdapter, PciLocation

REAL_DETECT = cpu.detect

RTX_4080 = weights.Gpu("NVIDIA GeForce RTX 4080 SUPER", 16.0, True,
                       uuid="c4a26d6e-f99e-efda-2728-7682d6d22d21")
RTX_4080_ID = "GPU-c4a26d6e-f99e-efda-2728-7682d6d22d21"
RTX_4090 = weights.Gpu("NVIDIA GeForce RTX 4090", 24.0, True, uuid="5e1c0e6c-8d2b-4a51-9f0e-2b6f2a7c4d10", index=1)
RTX_4090_ID = "GPU-5e1c0e6c-8d2b-4a51-9f0e-2b6f2a7c4d10"
DESKTOP = Cpu("Intel Core i7-12700K", memory_gb=64.0)
LAPTOP = Cpu("Intel Core i5-1135G7", memory_gb=16.0)

UHD_770 = DisplayAdapter("Intel UHD Graphics 770", "intel", pci=PciLocation(0, 2))
IRIS_XE = DisplayAdapter("Intel Iris Xe Graphics", "intel", pci=PciLocation(0, 2))
RADEON = DisplayAdapter("AMD Radeon Graphics", "amd", pci=PciLocation(4, 0))
WINDOWS_4080 = DisplayAdapter("NVIDIA GeForce RTX 4080 SUPER", "nvidia", pci=PciLocation(1, 0))
GTX_1060 = DisplayAdapter("NVIDIA GeForce GTX 1060 6GB", "nvidia", pci=PciLocation(2, 0))


def menu_for(gpus, cpu, *, displays=(), model=weights.MOSS_ALIGN, standalone=True) -> device_menu.DeviceMenu:
    return device_menu.menu_for(gpus, cpu, displays, model=model, standalone=standalone)


def rows(menu: device_menu.DeviceMenu) -> list[tuple[str, str, bool]]:
    return [(option.id, option.label, option.available) for option in menu.options]


class TestWithAGpu:
    def test_lists_the_gpu_then_the_cpu_and_preselects_the_gpu(self):
        menu = menu_for((RTX_4080,), DESKTOP)

        assert rows(menu) == [(RTX_4080_ID, "顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）", True),
                              ("cpu", "CPU｜Intel Core i7-12700K", True)]
        assert menu.default is not None and menu.default.id == RTX_4080_ID

    def test_with_too_little_memory_the_cpu_is_listed_but_disabled(self):
        menu = menu_for((RTX_4080,), Cpu("Intel Core i5-8250U", memory_gb=7.8))

        assert [(option.id, option.problem) for option in menu.options] == [
            (RTX_4080_ID, None), ("cpu", "記憶體不夠：需要約 16 GB，Windows 看得到的只有 7.8 GB")]
        assert menu.default is not None and menu.default.id == RTX_4080_ID


class TestSeveralGpus:
    def test_every_card_is_listed_and_the_one_with_the_most_memory_is_preselected(self):
        menu = menu_for((RTX_4080, RTX_4090), DESKTOP)

        assert rows(menu) == [(RTX_4090_ID, "顯卡｜NVIDIA GeForce RTX 4090（24 GB）", True),
                              (RTX_4080_ID, "顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）", True),
                              ("cpu", "CPU｜Intel Core i7-12700K", True)]
        assert menu.default is not None and menu.default.id == RTX_4090_ID

    def test_the_chosen_card_is_the_one_that_transcribes(self):
        menu = menu_for((RTX_4080, RTX_4090), DESKTOP)

        assert menu.pick(RTX_4090_ID).runs_on == Device("cuda:1", "bfloat16")
        assert menu.pick(RTX_4080_ID).runs_on == Device("cuda:0", "bfloat16")

    def test_cards_of_the_same_size_follow_the_pytorch_order(self):
        first = weights.Gpu("NVIDIA GeForce RTX 4080 SUPER", 15.99, True, uuid="aaaa", index=0)
        second = weights.Gpu("NVIDIA RTX A4000", 16.0, True, uuid="bbbb", index=1)

        menu = menu_for((first, second), DESKTOP)

        assert [option.id for option in menu.options] == ["GPU-aaaa", "GPU-bbbb", "cpu"]
        assert menu.default is not None and menu.default.id == "GPU-aaaa"

    def test_a_card_pytorch_does_not_support_is_disabled_and_the_other_one_is_used(self):
        old = weights.Gpu("NVIDIA GeForce GTX 980", 4.0, False, uuid="0f6e9a51", index=0)

        menu = menu_for((old, RTX_4090), DESKTOP)

        assert [(option.id, option.label, option.problem) for option in menu.options] == [
            (RTX_4090_ID, "顯卡｜NVIDIA GeForce RTX 4090（24 GB）", None),
            ("cpu", "CPU｜Intel Core i7-12700K", None),
            ("GPU-0f6e9a51", "顯卡｜NVIDIA GeForce GTX 980（4 GB）", "目前的 PyTorch 不支援這張顯卡")]
        assert menu.default is not None and menu.default.id == RTX_4090_ID

    def test_a_card_with_less_than_12_gb_can_still_be_chosen(self):
        small = weights.Gpu("NVIDIA GeForce RTX 4060", 8.0, True, uuid="4060", index=0)

        assert menu_for((small,), DESKTOP).default.id == "GPU-4060"
        assert menu_for((small, RTX_4090), DESKTOP).default.id == RTX_4090_ID


class TestOtherGraphicsCards:
    def test_a_laptop_with_only_intel_graphics_preselects_the_cpu(self):
        menu = menu_for(weights.NO_GPU, LAPTOP, displays=(IRIS_XE,))

        assert [(option.id, option.label, option.problem) for option in menu.options] == [
            ("cpu", "CPU｜Intel Core i5-1135G7", None),
            ("display-0", "顯卡｜Intel Iris Xe Graphics", "不支援：本機只能用 NVIDIA 顯卡")]
        assert menu.default is not None and menu.default.id == "cpu"

    def test_intel_and_amd_cards_come_after_the_cpu(self):
        menu = menu_for((RTX_4080,), DESKTOP, displays=(UHD_770, RADEON))

        assert [(option.id, option.available) for option in menu.options] == [
            (RTX_4080_ID, True), ("cpu", True), ("display-0", False), ("display-1", False)]
        assert [option.label for option in menu.options[2:]] == ["顯卡｜Intel UHD Graphics 770", "顯卡｜AMD Radeon Graphics"]

    def test_an_intel_card_cannot_be_chosen_to_transcribe(self):
        error = not_ready(menu_for(weights.NO_GPU, LAPTOP, displays=(IRIS_XE,)), "display-0")

        assert error.reason == "unsupported_device"
        assert "Intel Iris Xe Graphics" in str(error) and "本機只能用 NVIDIA 顯卡" in str(error)


class TestNvidiaCardsPytorchCannotUse:
    DRIVER_TOO_OLD = weights.GpuUnavailable(
        "driver_too_old", "NVIDIA 顯卡驅動太舊（目前 472.12，需要 572.61 以上）",
        "更新驅動後重新開啟 Mimiji，或改用 Gemini",
        card_problem="NVIDIA 顯卡驅動太舊（目前 472.12，需要 572.61 以上），更新驅動後重新開啟 Mimiji")

    def test_with_a_driver_too_old_the_card_is_disabled_and_the_cpu_is_preselected(self):
        menu = menu_for(self.DRIVER_TOO_OLD, DESKTOP, displays=(UHD_770, GTX_1060))

        assert [(option.id, option.label, option.problem) for option in menu.options] == [
            ("cpu", "CPU｜Intel Core i7-12700K", None),
            ("display-1", "顯卡｜NVIDIA GeForce GTX 1060 6GB",
             "NVIDIA 顯卡驅動太舊（目前 472.12，需要 572.61 以上），更新驅動後重新開啟 Mimiji"),
            ("display-0", "顯卡｜Intel UHD Graphics 770", "不支援：本機只能用 NVIDIA 顯卡")]
        assert menu.default is not None and menu.default.id == "cpu"

    def test_when_pytorch_sees_no_card_the_row_says_so_not_that_the_driver_is_missing(self):
        menu = menu_for(weights.NO_GPU, DESKTOP, displays=(WINDOWS_4080,))

        assert [(option.id, option.problem) for option in menu.options] == [
            ("cpu", None), ("display-0", "PyTorch 看不到這張顯卡")]

    def test_a_second_card_pytorch_does_not_see_is_listed_disabled(self):
        seen = weights.Gpu("NVIDIA GeForce RTX 4080 SUPER", 16.0, True, uuid="c4a26d6e", pci=PciLocation(1, 0))

        menu = menu_for((seen,), DESKTOP, displays=(WINDOWS_4080, GTX_1060))

        assert [(option.id, option.problem) for option in menu.options] == [
            ("GPU-c4a26d6e", None), ("cpu", None), ("display-1", "PyTorch 看不到這張顯卡")]


class TestTheSameCardIsListedOnce:
    def test_matched_by_the_pci_location(self):
        seen = weights.Gpu("NVIDIA GeForce RTX 4080 SUPER", 16.0, True, uuid="c4a26d6e", pci=PciLocation(1, 0))

        menu = menu_for((seen,), DESKTOP, displays=(UHD_770, WINDOWS_4080))

        assert [option.id for option in menu.options] == ["GPU-c4a26d6e", "cpu", "display-0"]

    def test_without_a_pci_location_the_same_name_is_the_same_card(self):
        assert [option.id for option in menu_for((RTX_4080,), DESKTOP, displays=(WINDOWS_4080,)).options] == [
            RTX_4080_ID, "cpu"]


class TestWithoutAGpu:
    def test_lists_only_the_cpu_and_preselects_it(self):
        menu = menu_for(weights.NO_GPU, Cpu("Intel Core i5-1135G7", memory_gb=16.0))

        assert rows(menu) == [("cpu", "CPU｜Intel Core i5-1135G7", True)]
        assert menu.default is not None and menu.default.id == "cpu"

    def test_a_16_gb_laptop_that_reports_less_is_not_blocked(self):
        menu = menu_for(weights.NO_GPU, Cpu("Intel Core i5-1135G7", memory_gb=15.7))

        assert menu.default is not None and menu.default.id == "cpu"

    @pytest.mark.parametrize("visible_gb", [13.9, 13.0])
    def test_a_16_gb_laptop_whose_integrated_graphics_reserve_memory_can_still_use_the_cpu(self, visible_gb):
        menu = menu_for(weights.NO_GPU, Cpu("Intel Core i5-1135G7", memory_gb=visible_gb))

        assert rows(menu) == [("cpu", "CPU｜Intel Core i5-1135G7", True)]
        assert menu.default is not None and menu.default.id == "cpu"

    def test_a_12_gb_laptop_cannot_use_the_cpu(self):
        menu = menu_for(weights.NO_GPU, Cpu("Intel Core i5-1135G7", memory_gb=11.7))

        assert [(option.id, option.problem) for option in menu.options] == [
            ("cpu", "記憶體不夠：需要約 16 GB，Windows 看得到的只有 11.7 GB")]
        assert menu.default is None

    def test_a_16_gb_laptop_left_with_12_gb_cannot_use_the_cpu_and_says_what_windows_sees(self):
        menu = menu_for(weights.NO_GPU, Cpu("Intel Core i5-1135G7", memory_gb=12.0))

        assert [(option.id, option.problem) for option in menu.options] == [
            ("cpu", "記憶體不夠：需要約 16 GB，Windows 看得到的只有 12.0 GB")]
        assert menu.default is None

    def test_when_the_memory_cannot_be_read_the_cpu_is_not_blocked(self):
        menu = menu_for(weights.NO_GPU, Cpu("Intel Core i5-1135G7", memory_gb=None))

        assert rows(menu) == [("cpu", "CPU｜Intel Core i5-1135G7", True)]

    def test_just_under_the_threshold_is_not_shown_as_reaching_it(self):
        menu = menu_for(weights.NO_GPU, Cpu("Intel Core i5-1135G7", memory_gb=12.96))

        assert [(option.id, option.problem) for option in menu.options] == [
            ("cpu", "記憶體不夠：需要約 16 GB，Windows 看得到的只有 12.9 GB")]


def not_ready(menu: device_menu.DeviceMenu, device: str | None = None) -> weights.LocalNotReady:
    with pytest.raises(weights.LocalNotReady) as caught:
        menu.pick(device)
    return caught.value


class TestNeitherTheGpuNorTheCpu:
    def test_without_a_gpu_and_with_too_little_memory(self):
        error = not_ready(menu_for(weights.NO_GPU, Cpu("Intel Core i5-8250U", memory_gb=7.8)))

        assert error.reason == "no_gpu"
        assert str(error) == ("這台電腦沒有可用的 NVIDIA 顯卡，記憶體也不夠用 CPU 轉錄（需要約 16 GB，"
                              "Windows 看得到的只有 7.8 GB），本機轉錄不能用，可以改用 Gemini")

    def test_when_pytorch_does_not_load_the_cpu_cannot_run_either(self):
        torch_failed = weights.GpuUnavailable(
            "torch_load_failed", "PyTorch 載入失敗",
            "重新開機後再試；還是一樣的話，請回報問題並附上診斷資訊，或改用 Gemini", torch_loaded=False)

        menu = menu_for(torch_failed, DESKTOP)

        assert [(option.id, option.problem) for option in menu.options] == [("cpu", "PyTorch 載入失敗")]
        error = not_ready(menu)
        assert (error.reason, str(error)) == ("torch_load_failed", torch_failed.message)


class TestOnlyTheDefaultModelRunsOnTheCpu:
    def test_the_cpu_is_disabled_for_a_hidden_model(self):
        menu = menu_for((RTX_4080,), DESKTOP, model=weights.MOSS_QWEN)

        assert [(option.id, option.problem) for option in menu.options] == [
            (RTX_4080_ID, None), ("cpu", "這個模型（moss-qwen3-asr）只能用顯卡轉錄")]
        assert menu.default is not None and menu.default.id == RTX_4080_ID

    def test_choosing_the_cpu_for_a_hidden_model_is_refused_not_moved_to_the_gpu(self):
        error = not_ready(menu_for((RTX_4080,), DESKTOP, model=weights.VIBEVOICE_QWEN), "cpu")

        assert error.reason == "unsupported_device"
        assert "vibevoice-qwen3-asr" in str(error) and "只能用顯卡" in str(error)

    def test_without_a_gpu_a_hidden_model_says_why_the_gpu_is_missing(self):
        error = not_ready(menu_for(weights.NO_GPU, DESKTOP, model=weights.MOSS_QWEN))

        assert (error.reason, str(error)) == ("no_gpu", weights.NO_GPU.message)

    def test_a_hidden_model_keeps_using_the_first_card(self):
        menu = menu_for((RTX_4080, RTX_4090), DESKTOP, model=weights.VIBEVOICE_QWEN)

        assert menu.default is not None and menu.default.runs_on == Device("cuda:0", "bfloat16")


class TestDockerMode:
    def test_the_cpu_is_never_the_default(self):
        error = not_ready(menu_for(weights.NO_GPU, DESKTOP, standalone=False))

        assert (error.reason, str(error)) == ("no_gpu", weights.NO_GPU.message)

    def test_an_explicit_cpu_is_used(self):
        assert menu_for((RTX_4080,), DESKTOP, standalone=False).pick("cpu").id == "cpu"

    def test_the_first_card_is_still_the_default(self):
        menu = menu_for((RTX_4080, RTX_4090), DESKTOP, standalone=False)

        assert menu.default is not None and menu.default.runs_on == Device("cuda:0", "bfloat16")
        assert menu.pick(RTX_4090_ID).runs_on == Device("cuda:1", "bfloat16")

    def test_when_the_first_card_is_unsupported_it_says_so_as_before(self):
        old = weights.Gpu("NVIDIA GeForce GTX 980", 4.0, False, uuid="0f6e9a51", index=0)

        error = not_ready(menu_for((old, RTX_4090), DESKTOP, standalone=False))

        assert (error.reason, str(error)) == (
            "unsupported_gpu", "目前的 PyTorch 不支援這張顯卡（NVIDIA GeForce GTX 980），本機轉錄不能用，可以改用 Gemini")


class TestPickingTheChosenDevice:
    def test_the_chosen_device_is_used(self):
        menu = menu_for((RTX_4080,), DESKTOP)

        assert menu.pick("cpu").runs_on.name == "cpu"
        assert menu.pick(RTX_4080_ID).runs_on.name == "cuda:0"

    def test_a_cpu_without_enough_memory_is_refused(self):
        error = not_ready(menu_for((RTX_4080,), Cpu("Intel Core i5-8250U", memory_gb=7.8)), "cpu")

        assert (error.reason, str(error)) == (
            "not_enough_memory",
            "記憶體不夠用 CPU 轉錄（需要約 16 GB，Windows 看得到的只有 7.8 GB），請改選其他裝置或改用 Gemini")

    def test_a_device_this_computer_does_not_have_is_refused(self, monkeypatch):
        logged = []
        monkeypatch.setattr(device_menu.logger, "info", logged.append)

        error = not_ready(menu_for((RTX_4080,), DESKTOP), "GPU-00000000-0000-0000-0000-000000000000")

        assert (error.reason, str(error)) == ("unsupported_device", "這台電腦沒有所選的裝置，請重新選擇裝置")
        assert [line for line in logged if "GPU-00000000-0000-0000-0000-000000000000" in line]


class TestCpuName:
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
