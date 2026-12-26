from __future__ import annotations

import contextlib
import gc
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Device:
    name: str
    dtype: str

    @property
    def is_gpu(self) -> bool:
        return self.name.startswith("cuda")

    def free_memory(self) -> None:
        gc.collect()
        if self.is_gpu:
            import torch

            torch.cuda.empty_cache()

    def autocast(self) -> Any:
        """CPU 的 autocast 也不收 float32，會警告後自己關掉"""
        if self.dtype == "float32":
            return contextlib.nullcontext()
        import torch

        return torch.amp.autocast(self.torch_device().type, dtype=self.torch_dtype())

    def torch_device(self) -> Any:
        import torch

        return torch.device(self.name)

    def torch_dtype(self) -> Any:
        import torch

        return getattr(torch, self.dtype)


def gpu(index: int) -> Device:
    return Device(f"cuda:{index}", "bfloat16")


CPU = Device("cpu", "float32")
"""筆電的 CPU 沒有原生的 bf16"""
