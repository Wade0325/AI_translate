from __future__ import annotations

import contextlib
import sys
import types
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

GIB = 2 ** 30

MOSS_TEXT = "[0.50][S01]おはよう。[2.00]"

WORDS = [{"text": "おはよう。", "start_time": 0.1, "end_time": 1.2}]

PROMPT_TOKENS = 100
GENERATED_TOKENS = 300

MOSS_PIECES: list[str] = []
"""給了就照著生成，一個 token 一段字；沒給時不管哪些 token 都解成 MOSS_TEXT。"""


class Dtype:
    def __init__(self, name: str):
        self.name = name

    def __repr__(self) -> str:
        return f"torch.{self.name}"


BFLOAT16 = Dtype("bfloat16")
FLOAT32 = Dtype("float32")
CHECKPOINT = Dtype("checkpoint")
FEATURES = Dtype("features")


class Device:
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
    moss: Any = None
    moss_inputs: Any = None
    features_on: str | None = None
    prepared_under: tuple | None = None
    generated_under: tuple | None = None
    aligner_load: dict = field(default_factory=dict)
    aligner: Any = None
    aligner_inputs: list = field(default_factory=list)
    cuda: list = field(default_factory=list)


class _Autocast:
    def __init__(self, stack: list, device_type: str, dtype: Any):
        self._stack = stack
        self._entry = (device_type, dtype)

    def __enter__(self) -> None:
        self._stack.append(self._entry)

    def __exit__(self, *exc: Any) -> None:
        self._stack.pop()


class _Cuda:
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
    def __init__(self, calls: LocalModelCalls):
        object.__setattr__(self, "_calls", calls)

    def __getattr__(self, name: str) -> Any:
        self._calls.cuda.append((name, None))
        raise AssertionError(f"用 CPU 時碰了 torch.cuda.{name}")


class _Sequence:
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
            return "".join(MOSS_PIECES[token - PROMPT_TOKENS] for token in ids) if MOSS_PIECES else MOSS_TEXT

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
            tokens = PROMPT_TOKENS + (len(MOSS_PIECES) or GENERATED_TOKENS)
            if streamer is not None:
                streamer.put(list(range(PROMPT_TOKENS)))
            for token in range(PROMPT_TOKENS, tokens):
                if streamer is not None:
                    streamer.put([token])
                for criterion in stopping_criteria:
                    criterion(None, None)
            return [_Sequence(list(range(tokens)))]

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
    calls = LocalModelCalls()
    autocast: list = []
    cuda = _Cuda(calls, gpus, vram_gib) if gpus else _NoCuda(calls)
    free: dict = {index: 10 * GIB for index in range(gpus)} | {"cpu": 30 * GIB}
    modules = {"torch": _torch(cuda, autocast), **_moss_package(calls, autocast), **_transformers(calls),
               **_accelerate(free)}
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    return calls
