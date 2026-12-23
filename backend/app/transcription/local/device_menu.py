"""本機的裝置選單（GLOSSARY「裝置」，#406、#407）：這台電腦的每張顯卡與 CPU 各一列，能不能用、不能用的原因，以及預設
選哪一個；轉錄前照使用者選的裝置檢查（:func:`ensure_local_ready`）。

偵測在別的模組：顯卡在 :mod:`app.transcription.local.weights`（:func:`~app.transcription.local.weights.detect_gpus`），
CPU 在 :mod:`app.transcription.local.cpu`，Windows 的顯示卡清單在 :mod:`app.transcription.local.displays`。這裡把結果組成
選單（:func:`menu_for` 是純函式，不碰 torch 與 Windows）。只有這個模組匯入 weights，weights 不匯入這裡。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from app.core.config import get_settings
from app.transcription.local import cpu as cpu_detection
from app.transcription.local import displays as display_detection
from app.transcription.local import weights
from app.transcription.local.cpu import CPU_MEMORY_REQUIREMENT_GB, Cpu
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
"""CPU 那一列的識別（:attr:`DeviceOption.id`）。"""


@dataclass(frozen=True)
class Unavailable:
    """裝置選單上用不了的一列：選單上寫的原因，與被選來轉錄時拋的錯，一定成對。"""
    problem: str
    """選單上停用並寫出的原因，例如「記憶體不夠：需要約 16 GB，Windows 看得到的只有 7.8 GB」。"""
    refusal: LocalNotReady = field(compare=False)
    """被選來轉錄時拋的錯（:meth:`DeviceMenu.pick`）：錯誤碼照它的 ``reason``，訊息寫出原因與下一步。"""


@dataclass(frozen=True)
class DeviceOption:
    """裝置選單的一列（GLOSSARY「裝置」）：這台電腦的一張顯卡或 CPU，以及用它轉錄時模型用的裝置與精度。"""
    id: str
    """識別：PyTorch 看得到的顯卡是 ``GPU-`` 加 torch 的 UUID（和 nvidia-smi 的寫法相同），CPU 是 :data:`CPU_ID`，
    Windows 的顯示卡清單列出的顯卡是 ``display-<n>``（#407）。轉錄頁記住的、送出任務帶的都是它；畫面只當字串，不解析。"""
    label: str
    """選單上的一列，例如「顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）」「CPU｜Intel Core i7-12700K」。"""
    runs_on: Device | None
    """用它轉錄時，MOSS 與強制對齊用的裝置與精度；Windows 的顯示卡清單列出的顯卡（不能拿來轉錄，#407）是 None。"""
    unavailable: Unavailable | None = None
    """用不了時的原因與被選來轉錄時拋的錯；能用時是 None。"""
    gpu: Gpu | None = None
    """PyTorch 看得到的顯卡時，偵測到的那張卡（顯卡記憶體的提示照它的記憶體算，轉錄環境記它的名稱）；CPU 與 Windows 的
    顯示卡清單列出的顯卡是 None。"""
    cpu: Cpu | None = None
    """是 CPU 時，偵測到的 CPU（轉錄環境記它的型號）；顯卡是 None。"""

    @property
    def available(self) -> bool:
        return self.unavailable is None

    @property
    def problem(self) -> str | None:
        """用不了的原因（選單上停用並寫出）；能用時是 None。"""
        return None if self.unavailable is None else self.unavailable.problem

    @property
    def kind(self) -> str:
        """``cpu`` 或 ``gpu``：Intel、AMD 顯卡也是 ``gpu``。"""
        return "cpu" if self.id == CPU_ID else "gpu"


@dataclass(frozen=True)
class DeviceMenu:
    """這台電腦的裝置選單：``options`` 照畫面的順序（能用的顯卡 → CPU → 停用的）。"""
    options: tuple[DeviceOption, ...]
    default: DeviceOption | None
    """偵測的結果，使用者沒改過時預選它：能用的顯卡裡顯卡記憶體最大的那張，沒有就 CPU（Docker 模式與隱藏的模型照舊是
    torch 的 0 號，見 :func:`menu_for`）；都用不了時是 None。"""
    problem: LocalNotReady | None = field(default=None, compare=False)
    """沒有預設時，本機不能轉錄的原因與下一步；有預設時是 None。"""
    gpu_problem: GpuUnavailable | None = None
    """偵測顯卡時，PyTorch 用不了顯卡的原因（:func:`weights.detect_gpus`）；看得到顯卡時是 None。診斷資訊寫它與原始錯誤。"""

    @property
    def cpu(self) -> Cpu:
        """偵測到的 CPU：CPU 那一列一定在選單上。"""
        return next(option.cpu for option in self.options if option.cpu is not None)

    def pick(self, device: str | None = None) -> DeviceOption:
        """轉錄要用的裝置：``device`` 是使用者選的識別（:attr:`DeviceOption.id`），None 是沒選、用偵測的結果。

        選的裝置用不了、或這台電腦沒有它時拋 :class:`LocalNotReady`，不悄悄換成別的裝置（#402 Q13 的精神：
        換裝置會換掉速度與轉錄環境）；沒選、又都用不了時也拋。
        """
        if device is None:
            if self.default is None:
                assert self.problem is not None
                raise _copy(self.problem)
            return self.default
        option = next((option for option in self.options if option.id == device), None)
        if option is None:
            # 原始的識別（例如 GPU-<UUID>）不放進給使用者看的訊息，寫進日誌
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
    """照偵測的結果（:func:`weights.detect_gpus`、:func:`app.transcription.local.cpu.detect`、Windows 的顯示卡清單
    :func:`app.transcription.local.displays.detect`）列出 ``model`` 的裝置選單；純函式，不碰 torch 與 Windows。

    順序是能用的顯卡、CPU、停用的（Q23）。能用的顯卡照顯卡記憶體從大到小排（比四捨五入的 GB，和選單上寫的相同；一樣大時
    照 torch 的順序），預設是第一張。Windows 的顯示卡清單上的 Intel、AMD 顯卡停用：本機只能用 NVIDIA 顯卡。

    ``standalone`` 是免安裝模式。Docker 模式照舊只用顯卡、不顯示裝置選單（#402 Q14）：CPU 從來不是預設，主機的
    GPU worker 沒有顯卡時照舊說明原因。但明確選了 CPU 時照用：評測指令（``python -m tools.eval transcribe``）用
    預設的設定跑，``app_mode`` 預設是 docker，不這樣的話評測選不了 CPU（#413 的 CPU 基準）。
    """
    model = normalize_model(model)
    cards = () if isinstance(gpus, GpuUnavailable) else tuple(gpus)
    first = cards[0] if cards else None  # torch 的 0 號：Docker 模式與隱藏的模型照舊只看它
    # 整台電腦用不了顯卡的原因（驅動、CUDA、PyTorch 本身）；一張也沒有時照沒有可用的顯卡說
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
        # Docker 模式（Q14）與兩個隱藏的模型照舊只看 torch 的 0 號：隱藏的模型的 VibeVoice 寫死 0 號、Qwen3-ASR 用
        # device_map="auto"，換到別張會兩張卡混用
        default = next((option for option in gpu_options if option.gpu == first), None)
    gpu_problem = gpus if isinstance(gpus, GpuUnavailable) else None
    if default is not None:
        return DeviceMenu(options, default, gpu_problem=gpu_problem)
    # 沒有能用的裝置，或照舊只看的那一張用不了：原因照舊是顯卡的
    if machine_problem is not None:
        problem = machine_problem
    else:
        assert first is not None  # 看得到顯卡才沒有整台電腦的原因
        problem = _unsupported(first)
    return DeviceMenu(options, None, _nothing_usable(problem, cpu, cpu_is_a_default), gpu_problem)


UNSUPPORTED_CARD = "目前的 PyTorch 不支援這張顯卡"
"""架構不在這版 torch 支援的清單裡的顯卡（#11 Q4），在選單上停用時寫的原因。太舊或比這版 torch 新一代都有可能，所以不說
「太舊」；使用者沒有辦法修，只寫原因。"""


def _unsupported(card: Gpu) -> GpuUnavailable:
    """這版 torch 跑不動 ``card`` 時，本機轉錄不能用的原因與下一步（沒有別的裝置能用時，見 :func:`menu_for`）。"""
    return GpuUnavailable("unsupported_gpu", f"{UNSUPPORTED_CARD}（{card.name}）", "可以改用 Gemini")


def _gpu_option(card: Gpu, problem: str | None = None) -> DeviceOption:
    """PyTorch 看得到的一張顯卡那一列：轉錄用 torch 的編號（``cuda:N``）；``problem`` 是停用時寫的原因。"""
    unavailable = None if problem is None else Unavailable(problem, LocalNotReady(
        "unsupported_gpu", f"{problem}（{card.name}），請改選其他裝置或改用 Gemini"))
    return DeviceOption(f"GPU-{card.uuid}", f"顯卡｜{card.name}（{round(card.vram_gb)} GB）", gpu_device(card.index),
                        unavailable, gpu=card)


NOT_NVIDIA = "不支援：本機只能用 NVIDIA 顯卡"
"""Intel、AMD 顯卡在選單上停用時寫的原因（Q23）。"""


def _display_options(displays: Sequence[DisplayAdapter], cards: Sequence[Gpu],
                     unseen_problem: str) -> list[DeviceOption]:
    """Windows 的顯示卡清單列出的顯卡那幾列，一律停用：PyTorch 看不到的 NVIDIA 顯卡寫 ``unseen_problem``（PyTorch 看得到
    的那幾張已經列過，不重複），Intel、AMD 顯卡寫 :data:`NOT_NVIDIA`；NVIDIA 的在前（修得好）。

    識別是 ``display-<n>``（n 是在清單上的順序，從 0 數），不會和 ``GPU-…``、``cpu`` 撞；停用的不會被選，也就不會被記住。
    """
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
    """Windows 的清單上的這張顯卡就是 PyTorch 看得到的 ``card``：照 PCI 的位置對（兩邊的順序不一定相同）；有一邊查不到
    PCI 位置時照名稱對。"""
    if adapter.pci is None or card.pci is None:
        return adapter.name == card.name
    return adapter.pci == card.pci


def _display_option(number: int, adapter: DisplayAdapter, problem: str) -> DeviceOption:
    refusal = LocalNotReady("unsupported_device",
                            f"所選的顯卡（{adapter.name}）不能用來轉錄（{problem}），請改選其他裝置或改用 Gemini")
    return DeviceOption(f"display-{number}", f"顯卡｜{adapter.name}", None, Unavailable(problem, refusal))


def _cpu_unusable(gpu_problem: GpuUnavailable | None, cpu: Cpu, model: str) -> Unavailable | None:
    """CPU 用不了時：選單上寫的原因，以及被選來轉錄時拋的錯；用得了時是 None。"""
    if gpu_problem is not None and not gpu_problem.torch_loaded:
        # PyTorch 本身載入失敗：CPU 也跑不了，原因與下一步和顯卡的相同
        return Unavailable(gpu_problem.problem, LocalNotReady(gpu_problem.reason, gpu_problem.message))
    if model != MOSS_ALIGN:
        # 另外兩個隱藏的模型照舊只在顯卡上跑（Q14）：Qwen3-ASR 與 VibeVoice 的階段寫死顯卡
        problem = f"這個模型（{model}）只能用顯卡轉錄"
        return Unavailable(problem, LocalNotReady("unsupported_device", f"{problem}，不能選 CPU"))
    if not cpu.has_enough_memory:
        return Unavailable(f"記憶體不夠：{_memory_needed(cpu)}", LocalNotReady(
            "not_enough_memory", f"記憶體不夠用 CPU 轉錄（{_memory_needed(cpu)}），請改選其他裝置或改用 Gemini"))
    return None


def _memory_needed(cpu: Cpu) -> str:
    """CPU 的記憶體不夠時寫的：大約要多少、這台有多少（Q2）。要多少寫給人看的規格（標示 16 GB 的電腦）；這台有多少寫
    Windows 看得到的總量，不寫實際裝了多少：內顯在 BIOS 保留很多記憶體的 16 GB 電腦，使用者才看得懂為什麼不能用。"""
    shown = cpu.shown_memory_gb
    assert shown is not None  # 查不到記憶體時不擋，走不到這裡
    return f"需要約 {CPU_MEMORY_REQUIREMENT_GB} GB，Windows 看得到的只有 {shown:.1f} GB"


def _nothing_usable(gpu: GpuUnavailable, cpu: Cpu, cpu_is_a_default: bool) -> LocalNotReady:
    """沒有預設的裝置：原因照舊是顯卡的（錯誤碼不變）；CPU 本來可以接手、卻因為記憶體不夠才不行時，訊息另外寫出來。

    PyTorch 載入失敗、照下一步修好也只有 CPU 能用時（:attr:`GpuUnavailable.fix_enables_only_the_cpu`），記憶體不夠的 CPU
    修了也沒用：同樣寫出兩個原因，下一步改用 Gemini。"""
    if cpu_is_a_default and not cpu.has_enough_memory and (gpu.torch_loaded or gpu.fix_enables_only_the_cpu):
        next_step = gpu.next_step if gpu.torch_loaded else "可以改用 Gemini"
        return LocalNotReady(gpu.reason, (
            f"{gpu.problem}，記憶體也不夠用 CPU 轉錄（{_memory_needed(cpu)}），本機轉錄不能用，{next_step}"))
    return LocalNotReady(gpu.reason, gpu.message)


def detect(model: str | None = None) -> DeviceMenu:
    """這台電腦這個模型的裝置選單：偵測顯卡（會 import torch）、CPU 與 Windows 的顯示卡清單，交給 :func:`menu_for`。"""
    return menu_for(weights.detect_gpus(), cpu_detection.detect(), display_detection.detect(), model=model,
                    standalone=get_settings().is_standalone)


def ensure_local_ready(model: str | None = None, device: str | None = None) -> DeviceOption:
    """本機轉錄前的前置檢查（由本機轉接器呼叫）；不符合直接拋 :class:`LocalNotReady`，符合時回傳要用的裝置。
    ``device`` 是使用者選的裝置（:attr:`DeviceOption.id`），None 是沒選、用偵測的結果（:meth:`DeviceMenu.pick`）。
    顯卡記憶體不足不在這裡擋（#11 Q2）。

    依序查裝置、所選模型要用的套件（#311）與模型權重（:func:`weights.ensure_installed`）。
    """
    option = detect(model).pick(device)
    weights.ensure_installed(model)
    return option
