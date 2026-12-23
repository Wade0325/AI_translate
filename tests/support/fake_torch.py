"""假的 torch：只有 :func:`app.transcription.local.weights.detect_gpus` 與轉錄環境（執行緒數）用到的部分（#262、#406、
#407）。

CI 沒有顯卡也沒裝 torch（tests/conftest.py 換成 MagicMock）。錯誤訊息照 torch 2.8.0+cu128（Windows）的
c10_cuda.dll 裡的原文：c10/cuda/CUDAFunctions.cpp 的 ``device_count_impl`` 與
``device_count_ensure_non_zero``。
"""

from __future__ import annotations

import builtins
import sys
import types
from dataclasses import dataclass
from types import SimpleNamespace

NO_DRIVER = ("Found no NVIDIA driver on your system. Please check that you have an NVIDIA GPU and "
             "installed a driver from http://www.nvidia.com/Download/index.aspx")
NO_DEVICE = "No CUDA GPUs are available"
TOO_OLD = ("The NVIDIA driver on your system is too old (found version 11040). Please update your "
           "GPU driver by downloading and installing a new version from the URL: "
           "http://www.nvidia.com/Download/index.aspx Alternatively, go to: https://pytorch.org to "
           "install a PyTorch version that has been compiled with your version of the CUDA driver.")
INIT_FAILED = "CUDA driver initialization failed, you might not have a CUDA gpu."
UNEXPECTED = ("Unexpected error from cudaGetDeviceCount(). Did you run some cuda functions before "
              "calling NumCudaDevices() that might have already set an error? Error 804: forward "
              "compatibility was attempted on non supported HW")
# torch 2.8.0 的 torch/__init__.py 載入 DLL 失敗時丟的 OSError：WinError 加上 DLL 的完整路徑
DLL_LOAD_FAILED = OSError(
    22, "找不到指定的模組。 Error loading "
    '"C:\\Users\\王小明\\Desktop\\Mimiji\\runtime\\Lib\\site-packages\\torch\\lib\\c10.dll" '
    "or one of its dependencies.")

RTX_4080 = ("NVIDIA GeForce RTX 4080 SUPER", 16 * 2**30, (8, 9))
CARD_UUID = "c4a26d6e-f99e-efda-2728-7682d6d22d21"
"""假的顯卡的 UUID（torch 2.8 的 ``get_device_properties(i).uuid``，``str()`` 之後的寫法）。"""


@dataclass(frozen=True)
class FakeCard:
    """一張假的顯卡：``get_device_properties(i)`` 回的名稱、記憶體（位元組）、UUID 與 PCI 位置，以及運算能力。"""

    name: str
    total_memory: int
    capability: tuple[int, int]
    uuid: str = CARD_UUID
    pci_bus_id: int = 1
    """PCI 匯流排：維護者的電腦上 RTX 4080 SUPER 是 1（2026-12-22 實測，和 Windows 的 SetupAPI 相同）。"""
    pci_device_id: int = 0


CU128_ARCHES = ["sm_61", "sm_70", "sm_75", "sm_80", "sm_86", "sm_90", "sm_100", "sm_120"]
THREADS = 12
"""``torch.get_num_threads()``：PyTorch 預設開實體核心數（i7-12700K 是 12）。"""


def fake_torch(monkeypatch, *, card=None, cards=None, init_error=None, cuda="12.8", version="2.8.0+cu128",
               properties_error=None, hidden=False):
    """換上假的 torch：``card``（名稱、記憶體位元組、運算能力）是看得到的顯卡；好幾張時改給 ``cards``（照 torch 的順序，
    每張一個 :class:`FakeCard`）。都沒有時 ``is_available()`` 是 False，``init()`` 丟 ``init_error``。

    ``hidden`` 是用 ``CUDA_VISIBLE_DEVICES`` 設成空字串藏起所有顯卡：torch 2.8 的 ``is_available()`` 照樣是 True，
    ``device_count()`` 卻是 0，問第 0 張卡丟 ``AssertionError: Invalid device id``（2026-12-22 在維護者的電腦上實測）。"""
    torch = types.ModuleType("torch")
    torch.__version__ = version
    torch.version = SimpleNamespace(cuda=cuda)
    calls = []
    seen = [] if hidden else list(cards or ([FakeCard(*card)] if card is not None else []))

    def init():
        calls.append("init")
        if init_error is not None:
            raise init_error

    def get_device_properties(index):
        if index >= len(seen):
            raise AssertionError("Invalid device id")
        if properties_error is not None:
            raise properties_error
        found = seen[index]
        return SimpleNamespace(name=found.name, total_memory=found.total_memory, uuid=found.uuid,
                               pci_bus_id=found.pci_bus_id, pci_device_id=found.pci_device_id)

    torch.cuda = SimpleNamespace(
        is_available=lambda: bool(seen) or hidden, init=init,
        device_count=lambda: len(seen),
        get_device_properties=get_device_properties,
        get_device_capability=lambda index: seen[index].capability, get_arch_list=lambda: CU128_ARCHES)
    torch.get_num_threads = lambda: THREADS
    monkeypatch.setitem(sys.modules, "torch", torch)
    return calls


def torch_import_fails(monkeypatch, error: BaseException):
    real_import = builtins.__import__

    def failing_import(name, *args, **kwargs):
        if name == "torch":
            raise error
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "torch", raising=False)
    monkeypatch.setattr(builtins, "__import__", failing_import)
