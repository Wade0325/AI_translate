"""本機的模型用哪個裝置、什麼精度運算（#405）：本機的轉接器決定，一路傳給 MOSS 與強制對齊。

裝置（GLOSSARY）寫成 torch 認得的名稱（``cuda:0`` 是第一張顯卡、``cuda:1`` 是第二張，``cpu`` 是 CPU），精度寫成
torch 的 dtype 名稱（``bfloat16``、``float32``）。兩個都是字串：API 行程不必 import torch 就能建立，之後也能原樣交給
另一個行程。torch 延遲匯入，只在真的要轉錄的行程用到。
"""

from __future__ import annotations

import contextlib
import gc
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Device:
    """本機的模型用來運算的裝置，以及在它上面用的精度。"""

    name: str
    """torch 認得的裝置名稱：顯卡寫成 ``cuda:``＋第幾張（從 0 數），CPU 寫 ``cpu``。不是給使用者看的名稱。"""
    dtype: str
    """模型權重與運算用的精度，torch 的 dtype 名稱，例如 ``bfloat16``。"""

    @property
    def is_gpu(self) -> bool:
        """是顯卡。顯卡專用的事（把閒置的顯存還給驅動、記顯存峰值）只在顯卡上做。"""
        return self.name.startswith("cuda")

    def free_memory(self) -> None:
        """一個模型用完之後把記憶體還回去：回收已經沒人用的物件；顯卡上再把 PyTorch 留著、閒置的顯存還給驅動。"""
        gc.collect()
        if self.is_gpu:
            import torch

            torch.cuda.empty_cache()

    def autocast(self) -> Any:
        """用這個精度運算的範圍（``with`` 用）：精度比 float32 低時是 torch 的 autocast，例如顯卡上的 bf16；
        float32 不必（CPU 的 autocast 也不收 float32，會警告後自己關掉）。"""
        if self.dtype == "float32":
            return contextlib.nullcontext()
        import torch

        return torch.amp.autocast(self.torch_device().type, dtype=self.torch_dtype())

    def torch_device(self) -> Any:
        """裝置在 torch 裡的 ``torch.device``。"""
        import torch

        return torch.device(self.name)

    def torch_dtype(self) -> Any:
        """精度在 torch 裡的 dtype，例如 ``torch.bfloat16``。"""
        import torch

        return getattr(torch, self.dtype)


def gpu(index: int) -> Device:
    """torch 的第 ``index`` 張顯卡（從 0 數）、bf16：選顯卡時用選的那一張（#407）。"""
    return Device(f"cuda:{index}", "bfloat16")


FIRST_GPU = gpu(0)
"""第一張顯卡、bf16，和改動前寫死的相同（#405）。"""

CPU = Device("cpu", "float32")
"""CPU、float32（#406）：筆電的 CPU 沒有原生的 bf16，2026-12-21 的實測也是 float32。"""
