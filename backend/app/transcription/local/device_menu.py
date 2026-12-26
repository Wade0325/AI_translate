from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from app.core.config import get_settings
from app.transcription.local import cpu as cpu_detection
from app.transcription.local import displays as display_detection
from app.transcription.local import weights
from app.transcription.local.cpu import CPU_NOMINAL_MEMORY_GB, Cpu
from app.transcription.local.device import CPU, Device
from app.transcription.local.device import gpu as gpu_device
from app.transcription.local.displays import DisplayAdapter
from app.transcription.local.weights import (
    CARD_NOT_SEEN,
    MOSS_ALIGN,
    NO_GPU,
    Gpu,
    GpuUnavailable,
    LocalNotReady,
    normalize_model,
)
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

CPU_ID = "cpu"


@dataclass(frozen=True)
class Unavailable:
    problem: str
    refusal: LocalNotReady = field(compare=False)


@dataclass(frozen=True)
class DeviceOption:
    id: str
    label: str
    runs_on: Device | None
    unavailable: Unavailable | None = None
    gpu: Gpu | None = None
    cpu: Cpu | None = None

    @property
    def available(self) -> bool:
        return self.unavailable is None

    @property
    def problem(self) -> str | None:
        return None if self.unavailable is None else self.unavailable.problem

    @property
    def kind(self) -> str:
        return "cpu" if self.id == CPU_ID else "gpu"


@dataclass(frozen=True)
class DeviceMenu:
    options: tuple[DeviceOption, ...]
    default: DeviceOption | None
    problem: LocalNotReady | None = field(default=None, compare=False)
    gpu_problem: GpuUnavailable | None = None

    @property
    def cpu(self) -> Cpu:
        return next(option.cpu for option in self.options if option.cpu is not None)

    def pick(self, device: str | None = None) -> DeviceOption:
        if device is None:
            if self.default is None:
                assert self.problem is not None
                raise _copy(self.problem)
            return self.default
        option = next((option for option in self.options if option.id == device), None)
        if option is None:
            logger.info(f"這台電腦沒有所選的裝置：{device}")
            raise LocalNotReady("unsupported_device", "這台電腦沒有所選的裝置，請重新選擇裝置")
        if option.unavailable is not None:
            raise _copy(option.unavailable.refusal)
        return option


def _copy(error: LocalNotReady) -> LocalNotReady:
    """同一個錯每次拋一個新的，traceback 才不會越疊越長。"""
    return LocalNotReady(error.reason, str(error))


def menu_for(gpus: Sequence[Gpu] | GpuUnavailable, cpu: Cpu, displays: Sequence[DisplayAdapter] = (), *,
             model: str | None, standalone: bool) -> DeviceMenu:
    model = normalize_model(model)
    cards = () if isinstance(gpus, GpuUnavailable) else tuple(gpus)
    first = cards[0] if cards else None
    machine_problem = gpus if isinstance(gpus, GpuUnavailable) else (None if first is not None else NO_GPU)
    usable = sorted((card for card in cards if card.supported), key=lambda card: (-round(card.vram_gb), card.index))
    gpu_options = [_gpu_option(card) for card in usable]
    cpu_option = DeviceOption(CPU_ID, f"CPU｜{cpu.name}", CPU, _cpu_unusable(machine_problem, cpu, model), cpu=cpu)
    unsupported = [_gpu_option(card, problem=UNSUPPORTED_CARD) for card in cards if not card.supported]
    unseen_problem = machine_problem.card_problem if machine_problem is not None else CARD_NOT_SEEN
    options = (*gpu_options, cpu_option, *unsupported, *_display_options(displays, cards, unseen_problem))
    cpu_is_a_default = standalone and model == MOSS_ALIGN
    if cpu_is_a_default:
        default = next((option for option in (*gpu_options, cpu_option) if option.available), None)
    else:
        default = next((option for option in gpu_options if option.gpu == first), None)
    gpu_problem = gpus if isinstance(gpus, GpuUnavailable) else None
    if default is not None:
        return DeviceMenu(options, default, gpu_problem=gpu_problem)
    if machine_problem is not None:
        problem = machine_problem
    else:
        assert first is not None
        problem = _unsupported(first)
    return DeviceMenu(options, None, _nothing_usable(problem, cpu, cpu_is_a_default), gpu_problem)


UNSUPPORTED_CARD = "目前的 PyTorch 不支援這張顯卡"


def _unsupported(card: Gpu) -> GpuUnavailable:
    return GpuUnavailable("unsupported_gpu", f"{UNSUPPORTED_CARD}（{card.name}）", "可以改用 Gemini")


def _gpu_option(card: Gpu, problem: str | None = None) -> DeviceOption:
    unavailable = None if problem is None else Unavailable(problem, LocalNotReady(
        "unsupported_gpu", f"{problem}（{card.name}），請改選其他裝置或改用 Gemini"))
    return DeviceOption(f"GPU-{card.uuid}", f"顯卡｜{card.name}（{round(card.vram_gb)} GB）", gpu_device(card.index),
                        unavailable, gpu=card)


NOT_NVIDIA = "不支援：本機只能用 NVIDIA 顯卡"


def _display_options(displays: Sequence[DisplayAdapter], cards: Sequence[Gpu],
                     unseen_problem: str) -> list[DeviceOption]:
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
    if adapter.pci is None or card.pci is None:
        return adapter.name == card.name
    return adapter.pci == card.pci


def _display_option(number: int, adapter: DisplayAdapter, problem: str) -> DeviceOption:
    refusal = LocalNotReady("unsupported_device",
                            f"所選的顯卡（{adapter.name}）不能用來轉錄（{problem}），請改選其他裝置或改用 Gemini")
    return DeviceOption(f"display-{number}", f"顯卡｜{adapter.name}", None, Unavailable(problem, refusal))


def _cpu_unusable(gpu_problem: GpuUnavailable | None, cpu: Cpu, model: str) -> Unavailable | None:
    if gpu_problem is not None and not gpu_problem.torch_loaded:
        return Unavailable(gpu_problem.problem, LocalNotReady(gpu_problem.reason, gpu_problem.message))
    if model != MOSS_ALIGN:
        problem = f"這個模型（{model}）只能用顯卡轉錄"
        return Unavailable(problem, LocalNotReady("unsupported_device", f"{problem}，不能選 CPU"))
    if not cpu.has_enough_memory:
        return Unavailable(f"記憶體不夠：{_memory_needed(cpu)}", LocalNotReady(
            "not_enough_memory", f"記憶體不夠用 CPU 轉錄（{_memory_needed(cpu)}），請改選其他裝置或改用 Gemini"))
    return None


def _memory_needed(cpu: Cpu) -> str:
    shown = cpu.shown_memory_gb
    assert shown is not None
    return f"需要約 {CPU_NOMINAL_MEMORY_GB} GB，Windows 看得到的只有 {shown:.1f} GB"


def _nothing_usable(gpu: GpuUnavailable, cpu: Cpu, cpu_is_a_default: bool) -> LocalNotReady:
    if cpu_is_a_default and not cpu.has_enough_memory and (gpu.torch_loaded or gpu.fix_enables_only_the_cpu):
        next_step = gpu.next_step if gpu.torch_loaded else "可以改用 Gemini"
        return LocalNotReady(gpu.reason, (
            f"{gpu.problem}，記憶體也不夠用 CPU 轉錄（{_memory_needed(cpu)}），本機轉錄不能用，{next_step}"))
    return LocalNotReady(gpu.reason, gpu.message)


def detect(model: str | None = None) -> DeviceMenu:
    return menu_for(weights.detect_gpus(), cpu_detection.detect(), display_detection.detect(), model=model,
                    standalone=get_settings().is_standalone)


def ensure_local_ready(model: str | None = None, device: str | None = None) -> DeviceOption:
    option = detect(model).pick(device)
    weights.ensure_installed(model)
    return option
