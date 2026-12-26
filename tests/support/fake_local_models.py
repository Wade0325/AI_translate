"""假的 torch、transformers、accelerate 與 MOSS 套件：本機的 moss-align 路上（MOSS 與強制對齊）用到的部分（#405）。

CI 沒有顯卡，也不裝這些套件（tests/conftest.py 把 torch 換成 MagicMock）。換上這裡會記錄的假模組，就能跑真的
:mod:`app.transcription.local.moss` 與 :mod:`app.transcription.local.asr`，看模型與輸入放到哪個裝置、用什麼精度運算，
以及有沒有碰顯卡專用的 ``torch.cuda``。數值對不對不在這裡測：顯卡的輸出照 ADR 0009 跑顯卡評測比對。
"""

from __future__ import annotations

import contextlib
import sys
import types
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

GIB = 2 ** 30

MOSS_TEXT = "[0.50][S01]おはよう。[2.00]"
"""假的 MOSS 寫出的輸出：一個片段。"""

WORDS = [{"text": "おはよう。", "start_time": 0.1, "end_time": 1.2}]
"""假的強制對齊給那個片段的逐字時間（段內的秒數）。"""

PROMPT_TOKENS = 100
GENERATED_TOKENS = 300
"""假的 MOSS 生成幾個 token：超過 256 個，生成中看閒置顯存（``moss._IdleVramRelease``）與回報轉到第幾分鐘的那一步
才會到。"""


class Dtype:
    """torch 的精度，例如 ``torch.bfloat16``。"""

    def __init__(self, name: str):
        self.name = name

    def __repr__(self) -> str:
        return f"torch.{self.name}"


BFLOAT16 = Dtype("bfloat16")
FLOAT32 = Dtype("float32")
CHECKPOINT = Dtype("checkpoint")
"""``from_pretrained(dtype="auto")`` 載入後的精度：照權重檔，不是程式指定的。"""
FEATURES = Dtype("features")
"""MOSS 的處理器給的輸入特徵的精度：照處理器，不是程式指定的（transformers 5.13 在 CPU 上給 float32）。"""


class Device:
    """torch.device：``cuda:1``、``cpu``。和同名的字串相等。"""

    def __init__(self, name: Any):
        kind, _, index = str(name).partition(":")
        self.type = kind
        self.index = int(index) if index else None

    def __str__(self) -> str:
        return self.type if self.index is None else f"{self.type}:{self.index}"

    __repr__ = __str__

    def __eq__(self, other: object) -> bool:
        return str(self) == str(other)

    def __hash__(self) -> int:
        return hash(str(self))


class Placed:
    """放在某個裝置上、用某個精度的東西（模型或輸入）；``to`` 和 torch 的一樣可以給裝置、精度或兩個都給。"""

    def __init__(self, device: str = "cpu", dtype: Dtype | None = None):
        self.device = Device(device)
        self.dtype = dtype

    def to(self, *args: Any, **kwargs: Any) -> Placed:
        for value in (*args, kwargs.get("device"), kwargs.get("dtype")):
            if isinstance(value, Dtype):
                self.dtype = value
            elif value is not None:
                self.device = Device(value)
        return self


@dataclass
class LocalModelCalls:
    """假模組看到的：模型與輸入最後放在哪裡、用什麼精度，以及碰了 ``torch.cuda`` 的什麼。"""

    moss: Any = None
    """MOSS 模型（:class:`Placed`）。"""
    moss_inputs: Any = None
    """MOSS 的輸入（:class:`Placed`）。"""
    features_on: str | None = None
    """MOSS 的處理器在哪個裝置算音訊特徵（``prepare_inputs`` 的 ``device``）。"""
    prepared_under: tuple | None = None
    """算音訊特徵時的 autocast：（裝置種類, 精度）；沒有 autocast 是 None。"""
    generated_under: tuple | None = None
    """MOSS 生成時的 autocast，同上。"""
    aligner_load: dict = field(default_factory=dict)
    """強制對齊模型 ``from_pretrained`` 收到的參數（路徑以外）。"""
    aligner: Any = None
    """強制對齊模型（有 ``device``）。"""
    aligner_inputs: list = field(default_factory=list)
    """強制對齊每一段的輸入（:class:`Placed`）。"""
    cuda: list = field(default_factory=list)
    """碰了 ``torch.cuda`` 的什麼：（名稱, 問的是哪張顯卡）；沒指定哪張是 None（目前的那張）。"""


class _Autocast:
    def __init__(self, stack: list, device_type: str, dtype: Any):
        self._stack = stack
        self._entry = (device_type, dtype)

    def __enter__(self) -> None:
        self._stack.append(self._entry)

    def __exit__(self, *exc: Any) -> None:
        self._stack.pop()


class _Cuda:
    """有 ``count`` 張顯卡的 ``torch.cuda``，每張 ``vram_gib`` GiB。釋放記憶體、查記憶體都記下來。"""

    def __init__(self, calls: LocalModelCalls, count: int, vram_gib: float):
        self._calls = calls
        self._count = count
        self._vram_gib = vram_gib

    def _note(self, name: str, device: Any = None) -> None:
        self._calls.cuda.append((name, None if device is None else str(Device(device))))

    def is_available(self) -> bool:
        return True

    def device_count(self) -> int:
        return self._count

    def get_device_properties(self, device: Any = None) -> SimpleNamespace:
        self._note("get_device_properties", device)
        return SimpleNamespace(name="NVIDIA GeForce RTX 4080 SUPER", total_memory=int(self._vram_gib * GIB))

    def empty_cache(self) -> None:
        self._note("empty_cache")

    def memory_reserved(self, device: Any = None) -> int:
        self._note("memory_reserved", device)
        return 6 * GIB

    def memory_allocated(self, device: Any = None) -> int:
        self._note("memory_allocated", device)
        return 6 * GIB

    def max_memory_allocated(self, device: Any = None) -> int:
        self._note("max_memory_allocated", device)
        return 6 * GIB

    def max_memory_reserved(self, device: Any = None) -> int:
        self._note("max_memory_reserved", device)
        return 7 * GIB


class _NoCuda:
    """沒有顯卡的電腦：碰 ``torch.cuda`` 的任何東西都記下來再出錯。要記下來，是因為強制對齊把出錯的段退回片段
    時間戳、不往外丟（``asr._align_with_fallback``），只看例外會漏掉。"""

    def __init__(self, calls: LocalModelCalls):
        object.__setattr__(self, "_calls", calls)

    def __getattr__(self, name: str) -> Any:
        self._calls.cuda.append((name, None))
        raise AssertionError(f"用 CPU 時碰了 torch.cuda.{name}")


class _Sequence:
    """generate 輸出的一串 token（一維）。"""

    def __init__(self, ids: list[int]):
        self._ids = ids

    def __getitem__(self, index: Any) -> Any:
        return _Sequence(self._ids[index]) if isinstance(index, slice) else self._ids[index]

    @property
    def shape(self) -> tuple[int]:
        return (len(self._ids),)

    def numel(self) -> int:
        return len(self._ids)

    def tolist(self) -> list[int]:
        return list(self._ids)


class _Inputs(dict, Placed):
    """處理器給的輸入（和 transformers 的 BatchFeature 一樣是 dict，也能 ``to``）：浮點數的部分一開始是 float32、在 CPU 上。"""

    def __init__(self, **items: Any):
        dict.__init__(self, items)
        Placed.__init__(self, "cpu", FLOAT32)


def _torch(cuda: Any, autocast: list) -> types.ModuleType:
    torch = types.ModuleType("torch")
    torch.bfloat16 = BFLOAT16
    torch.float32 = FLOAT32
    torch.device = Device
    torch.cuda = cuda
    torch.amp = SimpleNamespace(
        autocast=lambda device_type, dtype=None: _Autocast(autocast, device_type, dtype))
    torch.inference_mode = contextlib.nullcontext
    torch.tensor = list
    return torch


def _moss_package(calls: LocalModelCalls, autocast: list) -> dict[str, types.ModuleType]:
    package = types.ModuleType("moss_transcribe_diarize")
    utils = types.ModuleType("moss_transcribe_diarize.inference_utils")

    class Tokenizer:
        def convert_tokens_to_ids(self, token: str) -> int:
            return 15 + int(token)

        def decode(self, ids: Any, skip_special_tokens: bool = False) -> str:
            return MOSS_TEXT

    class Processor:
        tokenizer = Tokenizer()

        @classmethod
        def from_pretrained(cls, path: str) -> Processor:
            return cls()

    class Model(Placed):
        def __init__(self) -> None:
            super().__init__("cpu", CHECKPOINT)
            self.generation_config = SimpleNamespace(max_new_tokens=None, do_sample=True)

        @classmethod
        def from_pretrained(cls, path: str, **kwargs: Any) -> Model:
            calls.moss = cls()
            return calls.moss

        def eval(self) -> Model:
            return self

        def generate(self, *, stopping_criteria: Any, streamer: Any = None, **kwargs: Any) -> list[_Sequence]:
            calls.generated_under = autocast[-1] if autocast else None
            if streamer is not None:
                streamer.put(list(range(PROMPT_TOKENS)))
            for token in range(PROMPT_TOKENS, PROMPT_TOKENS + GENERATED_TOKENS):
                if streamer is not None:
                    streamer.put([token])
                for criterion in stopping_criteria:
                    criterion(None, None)
            return [_Sequence(list(range(PROMPT_TOKENS + GENERATED_TOKENS)))]

    def prepare_inputs(processor: Any, messages: Any, *, max_length: int, device: Any = None) -> _Inputs:
        calls.features_on = None if device is None else str(device)
        calls.prepared_under = autocast[-1] if autocast else None
        calls.moss_inputs = _Inputs(
            input_ids=SimpleNamespace(shape=(1, PROMPT_TOKENS)), attention_mask="mask",
            input_features=Placed("cpu", FEATURES), audio_feature_lengths="lengths", audio_chunk_mapping="mapping")
        return calls.moss_inputs

    utils.DEFAULT_PROMPT = "prompt"
    utils.build_transcription_messages = lambda path, prompt: [path, prompt]
    utils.prepare_inputs = prepare_inputs
    package.MossTranscribeDiarizeForConditionalGeneration = Model
    package.MossTranscribeDiarizeProcessor = Processor
    package.inference_utils = utils
    return {package.__name__: package, utils.__name__: utils}


def _placed_by_transformers(device_map: Any, max_memory: dict | None) -> str:
    """模型放得下時 transformers 放在哪裡：``auto`` 放在 ``max_memory`` 的第一張顯卡（沒給時是第一張顯卡）。"""
    if device_map != "auto":
        return str(device_map)
    cards = [key for key in (max_memory or {0: None}) if isinstance(key, int)]
    return f"cuda:{cards[0]}" if cards else "cpu"


def _transformers(calls: LocalModelCalls) -> dict[str, types.ModuleType]:
    transformers = types.ModuleType("transformers")
    masking_utils = types.ModuleType("transformers.masking_utils")
    generation = types.ModuleType("transformers.generation")
    streamers = types.ModuleType("transformers.generation.streamers")

    class Registry:
        @staticmethod
        def register(name: str, function: Any) -> None:
            pass

    class AlignerProcessor:
        @classmethod
        def from_pretrained(cls, path: str) -> AlignerProcessor:
            return cls()

        def prepare_forced_aligner_inputs(self, *, audio: str, transcript: str, language: Any) -> tuple:
            inputs = _Inputs(input_ids="ids", input_features="features", num_audio_tokens=7)
            calls.aligner_inputs.append(inputs)
            return inputs, [["おはよう。"]]

        def decode_forced_alignment(self, logits: Any, input_ids: Any, word_lists: Any,
                                    timestamp_token_id: int) -> list:
            return [[dict(word) for word in WORDS]]

    class Aligner:
        config = SimpleNamespace(timestamp_token_id=151705)

        def __init__(self, device: str):
            self.device = Device(device)

        @classmethod
        def from_pretrained(cls, path: str, **kwargs: Any) -> Aligner:
            calls.aligner_load = kwargs
            calls.aligner = cls(_placed_by_transformers(kwargs.get("device_map"), kwargs.get("max_memory")))
            return calls.aligner

        def eval(self) -> Aligner:
            return self

        def __call__(self, **inputs: Any) -> SimpleNamespace:
            return SimpleNamespace(logits="logits")

    transformers.AttentionInterface = Registry
    transformers.AttentionMaskInterface = Registry
    transformers.LogitsProcessor = object
    transformers.LogitsProcessorList = list
    transformers.StoppingCriteria = object
    transformers.StoppingCriteriaList = list
    transformers.AutoProcessor = AlignerProcessor
    transformers.Qwen3ASRForTokenClassification = Aligner
    masking_utils.sdpa_mask = lambda *args, **kwargs: None
    streamers.BaseStreamer = object
    return {module.__name__: module for module in (transformers, masking_utils, generation, streamers)}


def _accelerate(free: dict) -> dict[str, types.ModuleType]:
    accelerate = types.ModuleType("accelerate")
    utils = types.ModuleType("accelerate.utils")
    utils.get_max_memory = lambda max_memory=None: dict(free)
    accelerate.utils = utils
    return {accelerate.__name__: accelerate, utils.__name__: utils}


def install(monkeypatch: Any, *, gpus: int = 1, vram_gib: float = 16.0) -> LocalModelCalls:
    """換上假的 torch、transformers、accelerate 與 MOSS 套件，回傳它們看到的事。

    ``gpus`` 是這台電腦有幾張顯卡，每張 ``vram_gib`` GiB；0 是沒有顯卡，碰 ``torch.cuda`` 就出錯。accelerate 回報
    每張顯卡都有 10 GiB 可以用、記憶體有 30 GiB 可以用。
    """
    calls = LocalModelCalls()
    autocast: list = []
    cuda = _Cuda(calls, gpus, vram_gib) if gpus else _NoCuda(calls)
    free: dict = {index: 10 * GIB for index in range(gpus)} | {"cpu": 30 * GIB}
    modules = {"torch": _torch(cuda, autocast), **_moss_package(calls, autocast), **_transformers(calls),
               **_accelerate(free)}
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    return calls
