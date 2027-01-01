"""輸出格式為 ``[起秒][S01]文字[迄秒]`` 連續序列。

Windows：torch 沒有 Flash SDPA，memory-efficient kernel 又不接受 ``enable_gqa``，
transformers 5.x 在無遮罩時送 GQA → 退回 math kernel，prefill 顯存 O(L²)（37.6 分鐘音檔要配置 53 GiB）。
因此註冊 ``sdpa_win`` 注意力實作繞過。

顯存：KV cache 每生成一個 token 就用 ``torch.cat`` 變長，PyTorch 的配置器留下一堆空著、卻接不了更長張量的區段；
Windows 的驅動在顯卡記憶體滿了之後改給共用記憶體，配置器不會失敗，也就不會自己釋放，生成慢好幾倍（#326）。
"""

from __future__ import annotations

import copy
import re
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from app.core.config import get_settings
from app.transcription.local import packages
from app.transcription.local.device import Device
from app.transcription.local.weights import (
    MOSS_MODEL_ID,
    load_pretrained,
    notice_if_missing,
    require_package,
)
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

ATTN_IMPLEMENTATION = "sdpa_win"
SAMPLE_RATE = 16000
MAX_LENGTH = 131072  # 模型上下文上限（prompt + 生成）
AUDIO_TOKENS_PER_SECOND = 12.5
# 多人快速對答的立法院質詢 1,815.6 秒生成了 23,132 token（每秒約 12.7），原本的 12 不夠、用完預算掉了結尾（#326）。
OUTPUT_TOKENS_PER_SECOND = 16
MARKER_TOKENS_PER_SECOND = 2.0
_EXPECTED_OUTPUT_TOKENS_PER_SECOND = 8.0
_PASS_TOKENS_PER_SECOND = (AUDIO_TOKENS_PER_SECOND + MARKER_TOKENS_PER_SECOND
                           + _EXPECTED_OUTPUT_TOKENS_PER_SECOND)

# 實測兩點線性擬合：37.6 分 6.53 GiB、51.8 分 8.05 GiB
_WEIGHTS_GIB = 1.67
_GIB_PER_K_TOKENS = 0.111
_VRAM_HEADROOM_GIB = 2.5
_MIN_VRAM_SINGLE_PASS_SECONDS = 300.0  # 實測 275 秒峰值 2.32 GiB，4 GB 卡即可容納

COVERED_TAIL_SEGMENTS = 5

_NUM = r"\d+(?:\.\d+)?"
# 生成被截斷時，輸出可能停在下一段開頭的半途（例如「[4.5」「[4.50][S0」）
_PARTIAL_START = r"\[\d*(?:\.\d*)?(?:\](?:\[(?:S\d*)?)?)?\Z"
_PARTIAL_TIME = r"\[\d*(?:\.\d*)?\Z"
# 結束時間戳後面必須緊接下一段的「[起][Sxx]」、輸出結尾，或被截斷的下一段開頭，文字裡的 [3]、[2024]
# 才不會被誤認
_SEGMENT_RE = re.compile(
    rf"\[({_NUM})\]\[S(\d+)\](.*?)\[({_NUM})\]"
    rf"(?=\s*(?:\[{_NUM}\]\[S\d+\]|\Z|{_PARTIAL_START}))", re.S)
# 沒有說話者標籤的輸出（上游 issue #40、#61，#134）只剩時間戳可以切段。MOSS 的時間戳都帶兩位
# 小數（例如 [0.48]、[2.00]），文字裡的 [3]、[2024] 是整數，不會被當成時間戳
_TIME = r"\d+\.\d+"
_UNTAGGED_SEGMENT_RE = re.compile(
    rf"\[({_TIME})\](.*?)\[({_TIME})\](?=\s*(?:\[{_TIME}\]|\Z|{_PARTIAL_TIME}))", re.S)
_UNTAGGED_BOUNDARY_RE = re.compile(rf"\[({_TIME})\]\s*\[({_TIME})\]")
# MOSS 在長段無聲處可能重複標籤、不寫文字（#325）：「[145.80][S01][S01][146.30]」的第二個標籤落在文字的位置
_SPEAKER_TAG_RE = re.compile(r"\[S\d+\]")
_SEGMENT_START_RE = re.compile(rf"\[({_NUM})\]\[S\d+\]")
_SPEAKER_NUMBER_RE = re.compile(r"\[S(\d+)\]")
_DIGITS = "0123456789"

_attention_registered = False


def _repeat_kv(x, n_rep: int):
    b, h, s, d = x.shape
    return x[:, :, None, :, :].expand(b, h, n_rep, s, d).reshape(b, h * n_rep, s, d)


def sdpa_win_attention(module, query, key, value, attention_mask,
                       dropout=0.0, scaling=None, is_causal=None, **kwargs):
    """與 transformers 的 sdpa 介面相同，但避開 GQA 退回 math kernel 的路徑。

    * prefill（q_len>1）：KV 展開成與 query 相同頭數 → memory-efficient kernel（L=45000 多約 0.5 GiB，
      預設路徑會 OOM）
    * decode（q_len==1）：批次矩陣乘法、不複製 KV cache（L=45000 每層 0.63 ms，預設 GQA 路徑 5.6 ms）
    """
    import torch
    import torch.nn.functional as F

    groups = int(getattr(module, "num_key_value_groups", 1) or 1)
    if is_causal is None:
        is_causal = getattr(module, "is_causal", True)
    b, h, q_len, d = query.shape

    mask_ok = attention_mask is None or (
        attention_mask.dim() == 4 and attention_mask.shape[1] == 1
        and attention_mask.shape[-2] == 1 and attention_mask.shape[-1] == key.shape[-2])
    if groups > 1 and q_len == 1 and mask_ok:
        q = query.reshape(b, key.shape[1], groups, d)
        scores = torch.matmul(q, key.transpose(-1, -2)).float()
        scores = scores * (scaling if scaling is not None else d ** -0.5)
        if attention_mask is not None:
            if attention_mask.dtype == torch.bool:
                scores = scores.masked_fill(~attention_mask, float("-inf"))
            else:
                scores = scores + attention_mask.float()
        probs = torch.softmax(scores, dim=-1).to(value.dtype)
        out = torch.matmul(probs, value).reshape(b, h, 1, d)
    else:
        if groups > 1:
            key = _repeat_kv(key, groups)
            value = _repeat_kv(value, groups)
        causal = bool(q_len > 1 and attention_mask is None and is_causal)
        out = F.scaled_dot_product_attention(
            query, key, value, attn_mask=attention_mask, dropout_p=dropout, scale=scaling,
            is_causal=causal)
    return out.transpose(1, 2).contiguous(), None


def _register_attention() -> None:
    global _attention_registered
    if _attention_registered:
        return
    from transformers import AttentionInterface, AttentionMaskInterface
    from transformers.masking_utils import sdpa_mask

    AttentionInterface.register(ATTN_IMPLEMENTATION, sdpa_win_attention)
    AttentionMaskInterface.register(ATTN_IMPLEMENTATION, sdpa_mask)
    _attention_registered = True


def max_new_tokens_for(duration_seconds: float) -> int:
    duration = max(float(duration_seconds), 0.0)
    return int(max(2048, duration * OUTPUT_TOKENS_PER_SECOND + 1024))


def generation_budget(prompt_len: int, duration_seconds: float) -> int:
    room = MAX_LENGTH - int(prompt_len)
    if room < 1024:
        raise ValueError(
            f"音檔過長（{duration_seconds / 60:.0f} 分鐘），超過 MOSS 單次可處理的上下文；"
            "請勿將 local_moss_single_pass_max_seconds 設為 0")
    return min(max_new_tokens_for(duration_seconds), room)


def _total_vram_gib(device: Device) -> Optional[float]:
    try:
        import torch
        if torch.cuda.is_available():
            return float(torch.cuda.get_device_properties(device.name).total_memory) / 2**30
    except Exception:
        pass
    return None


def single_pass_limit_seconds() -> float:
    cap = float(get_settings().local_moss_single_pass_max_seconds)
    if cap <= 0:
        return 0.0
    return min(cap, (MAX_LENGTH - 1024) / _PASS_TOKENS_PER_SECOND)


def max_single_pass_seconds(device: Device) -> float:
    if not device.is_gpu:
        raise ValueError(f"{device.name} 不是顯卡，單次長度不能照顯卡記憶體算")
    return single_pass_seconds_for_vram(_total_vram_gib(device))


def single_pass_seconds_for_vram(total_gib: Optional[float]) -> float:
    limit = single_pass_limit_seconds()
    if limit <= 0:
        return limit
    if total_gib is not None:
        usable_k_tokens = (total_gib - _VRAM_HEADROOM_GIB - _WEIGHTS_GIB) / _GIB_PER_K_TOKENS
        by_vram = usable_k_tokens * 1000 / _PASS_TOKENS_PER_SECOND
        limit = min(limit, max(_MIN_VRAM_SINGLE_PASS_SECONDS, by_vram))
    return limit


def parse_output(text: str) -> List[dict]:
    return _parse(text).segments


def incomplete_tail(text: str) -> bool:
    text = text or ""
    return bool(text[_parse(text).consumed:].strip())


@dataclass(frozen=True)
class _Parsed:
    segments: List[dict]
    pieces: List[dict]
    consumed: int


def _parse(text: str, tags: Optional[Sequence["SpeakerTag"]] = None) -> _Parsed:
    text = text or ""
    probs_at = None if tags is None else _probs_by_tag_position(text, tags)
    first_tag = _SEGMENT_START_RE.search(text)
    head = text[:first_tag.start()] if first_tag else text
    matches = list(_UNTAGGED_SEGMENT_RE.finditer(head))
    pieces: List[Tuple[float, int, str, float, Optional[Dict[int, float]]]] = [
        (float(m[1]), 0, m[2], float(m[3]), None) for m in matches]
    untagged = len(pieces)
    consumed = matches[-1].end() if matches else 0
    if first_tag:
        for m in _SEGMENT_RE.finditer(text, first_tag.start()):
            split = _split_untagged(float(m[1]), m[3], float(m[4]))
            untagged += len(split) - 1
            probs = probs_at.get(m.start(2) - 2) if probs_at else None
            pieces.extend((start, max(int(m[2]) - 1, 0), body, end, probs if i == 0 else None)
                          for i, (start, body, end) in enumerate(split))
            consumed = m.end()
    if untagged:
        logger.warning(f"MOSS 輸出有 {untagged} 段沒有說話者標籤，沿用前一位說話者")
    timed = [piece for piece in pieces if piece[3] >= piece[0]]
    _log_speaker_tags_in_text([body for _, _, body, _, _ in timed])
    shaped = [{"Start": start, "End": end, "Speaker": speaker, "Content": _without_speaker_tags(body),
               **({} if tags is None else {"SpeakerProbs": probs})}
              for start, speaker, body, end, probs in timed]
    return _Parsed([piece for piece in shaped if piece["Content"]], shaped, consumed)


def _probs_by_tag_position(text: str, tags: Sequence["SpeakerTag"]) -> Dict[int, Optional[Dict[int, float]]]:
    found = list(_SPEAKER_NUMBER_RE.finditer(text))
    if len(found) != len(tags) or any(int(m[1]) != tag.number for m, tag in zip(found, tags, strict=True)):
        logger.warning(f"生成時讀到的說話者標籤（{len(tags)} 個）和輸出裡的（{len(found)} 個）對不上，"
                       "這次的片段沒有說話者機率")
        return {}
    return {m.start(): _speaker_probs(tag) for m, tag in zip(found, tags, strict=True)}


def _speaker_probs(tag: "SpeakerTag") -> Optional[Dict[int, float]]:
    if not tag.probabilities:
        return None
    probs: Dict[int, float] = {}
    for number, probability in tag.probabilities.items():
        speaker = max(number - 1, 0)
        probs[speaker] = probs.get(speaker, 0.0) + probability
    return probs


def _without_speaker_tags(body: str) -> str:
    return _SPEAKER_TAG_RE.sub("", body).strip()


def _log_speaker_tags_in_text(bodies: Sequence[str]) -> None:
    tagged = [body for body in bodies if _SPEAKER_TAG_RE.search(body)]
    labels_only = sum(1 for body in tagged if not _without_speaker_tags(body))
    if labels_only:
        logger.warning(f"MOSS 輸出有 {labels_only} 段只有說話者標籤、沒有文字，丟掉")
    if len(tagged) > labels_only:
        logger.warning(f"MOSS 輸出有 {len(tagged) - labels_only} 段的文字裡夾著說話者標籤，去掉標籤")


def is_truncated(*, incomplete: bool, generated_tokens: int, max_new_tokens: int) -> bool:
    return incomplete or generated_tokens >= max_new_tokens


def covered_until(pieces: Sequence[Mapping[str, Any]], *, incomplete: bool,
                  generated_tokens: int, max_new_tokens: int) -> Optional[float]:
    """生成到約 16k token 不算跡象：#94 實測日文 ASMR 與中文對話 4 次都停在 16,341～16,354 token，
    但朗讀的《坊っちゃん》1～3 章（61 分鐘）生成到 22,654 token 才轉到檔尾。

    最後一段沒有文字時，沒有跡象也回報擔保點：MOSS 在長段無聲處可能輸出一長串只有說話者標籤的段，
    再在約 16k token 自己停下（#325）。
    """
    signs = []
    if generated_tokens >= max_new_tokens:
        signs.append(f"用完 max_new_tokens={max_new_tokens}")
    if incomplete:
        signs.append("輸出結尾不完整")
    textless_tail = bool(pieces) and not pieces[-1]["Content"]
    if not signs and not textless_tail:
        return None
    covered = max((float(s["End"]) for s in pieces[-COVERED_TAIL_SEGMENTS:]), default=0.0)
    if signs:
        logger.warning(f"MOSS 可能提早停止（{'、'.join(signs)}），擔保轉錄到 {covered:.2f} 秒")
    else:
        logger.info(f"MOSS 輸出的最後一段沒有文字，擔保轉錄到 {covered:.2f} 秒")
    return covered


def _split_untagged(start: float, body: str, end: float) -> List[Tuple[float, str, float]]:
    pieces = []
    last = 0
    for boundary in _UNTAGGED_BOUNDARY_RE.finditer(body):
        pieces.append((start, body[last:boundary.start()], float(boundary[1])))
        start, last = float(boundary[2]), boundary.end()
    pieces.append((start, body[last:], end))
    return pieces


def latest_segment_start(text: str) -> Optional[float]:
    starts = _SEGMENT_START_RE.findall(text or "")
    return float(starts[-1]) if starts else None


def _make_progress_streamer(tokenizer, duration: float, status_callback: Callable[[str], None],
                            transcribed_to: Optional[Callable[[float], None]], every: int = 32,
                            text_every: int = 256):
    from transformers.generation.streamers import BaseStreamer

    total_minutes = max(int(round(duration / 60)), 1)

    class _ProgressStreamer(BaseStreamer):
        def __init__(self):
            self._seen_prompt = False
            self._tail: deque = deque(maxlen=64)
            self._count = 0
            self._last_minute = -1

        def put(self, value):
            if not self._seen_prompt:
                self._seen_prompt = True
                return
            ids = value.reshape(-1).tolist() if hasattr(value, "reshape") else list(value)
            self._tail.extend(ids)
            self._count += len(ids)
            if self._count % every >= len(ids):
                return
            start = latest_segment_start(
                tokenizer.decode(list(self._tail), skip_special_tokens=True))
            if start is None:
                return
            if transcribed_to is not None:
                transcribed_to(start)
            if self._count % text_every >= len(ids):
                return
            minute = int(start // 60)
            if minute != self._last_minute:
                self._last_minute = minute
                status_callback(f"轉錄中 {minute}/{total_minutes} 分鐘")

        def end(self):
            return None

    return _ProgressStreamer()


SPEAKER_PROBABILITY_FLOOR = 0.001


@dataclass(frozen=True)
class SpeakerTag:
    number: int
    probabilities: Dict[int, float]


class SpeakerTagReader:
    """MOSS 的 tokenizer（Qwen3）把數字一位切成一個 token，說話者標籤 ``][S01]`` 是 ``][``、``S``、``0``、``1``、
    ``]``。
    """

    def __init__(self) -> None:
        self.tags: List[SpeakerTag] = []
        self._tail = ""
        self._digits: Optional[str] = None
        self._steps: List[Tuple[float, ...]] = []

    @property
    def wants_probabilities(self) -> bool:
        return self._digits is not None

    def record(self, digit_probabilities: Sequence[float]) -> None:
        if self._digits is not None:
            self._steps.append(tuple(float(p) for p in digit_probabilities))

    def push(self, text: str) -> None:
        if self._digits is not None:
            if len(text) == 1 and text in _DIGITS:
                self._digits += text
                self._tail = text
                return
            if self._digits and text.startswith("]"):
                self.tags.append(self._read(self._digits, self._steps))
            self._digits = None
            self._steps = []
        self._tail = (self._tail + text)[-2:]
        if self._tail == "[S":
            self._digits = ""

    @staticmethod
    def _read(digits: str, steps: Sequence[Sequence[float]]) -> SpeakerTag:
        number = int(digits)
        if len(steps) < len(digits):
            return SpeakerTag(number, {})
        prefix = 1.0
        for digit, step in zip(digits[:-1], steps[:len(digits) - 1], strict=True):
            prefix *= step[int(digit)]
        last = steps[len(digits) - 1]
        probabilities = {number: prefix * last[int(digits[-1])]}
        for digit in range(10):
            other = int(digits[:-1] + str(digit))
            probability = prefix * last[digit]
            if other not in probabilities and other > 0 and probability >= SPEAKER_PROBABILITY_FLOOR:
                probabilities[other] = probability
        return SpeakerTag(number, probabilities)


class _SpeakerTagRecorder:
    def __init__(self, tokenizer) -> None:
        self.reader = SpeakerTagReader()
        self.digit_ids = [int(tokenizer.convert_tokens_to_ids(d)) for d in _DIGITS]
        self._tokenizer = tokenizer
        self._texts: Dict[int, str] = {}
        self._seen: Optional[int] = None
        self._failed = False

    def step(self, length: int, tail: Callable[[int], Sequence[int]],
             digit_probabilities: Callable[[], Sequence[float]]) -> None:
        if self._failed:
            return
        try:
            self._observe(length, tail)
            if self.reader.wants_probabilities:
                self.reader.record(digit_probabilities())
        except Exception as e:
            self._fail(e)

    def finish(self, length: int, tail: Callable[[int], Sequence[int]]) -> Optional[List[SpeakerTag]]:
        if not self._failed:
            try:
                self._observe(length, tail)
            except Exception as e:
                self._fail(e)
        return None if self._failed else self.reader.tags

    def _observe(self, length: int, tail: Callable[[int], Sequence[int]]) -> None:
        if self._seen is None:
            self._seen = length
            return
        if length > self._seen:
            for token_id in tail(self._seen):
                self.reader.push(self._text(int(token_id)))
        self._seen = length

    def _fail(self, error: Exception) -> None:
        self._failed = True
        logger.warning(f"記說話者機率時出錯，這次的片段沒有說話者機率，轉錄照常: {type(error).__name__}: {error}",
                       exc_info=True)

    def _text(self, token_id: int) -> str:
        if token_id not in self._texts:
            self._texts[token_id] = self._tokenizer.decode([token_id], skip_special_tokens=True)
        return self._texts[token_id]


def _make_speaker_probabilities(tokenizer):
    import torch
    from transformers import LogitsProcessor

    class _SpeakerProbabilities(LogitsProcessor):
        def __init__(self) -> None:
            self.recorder = _SpeakerTagRecorder(tokenizer)
            self._digit_ids = torch.tensor(self.recorder.digit_ids)

        def __call__(self, input_ids, scores):
            def digit_probabilities():
                probabilities = torch.softmax(scores[0].float(), dim=-1)
                return probabilities[self._digit_ids.to(probabilities.device)].tolist()

            self.recorder.step(int(input_ids.shape[-1]), lambda start: input_ids[0, start:].tolist(),
                               digit_probabilities)
            return scores

        def finish(self, sequence) -> Optional[List[SpeakerTag]]:
            return self.recorder.finish(int(sequence.shape[-1]), lambda start: sequence[start:].tolist())

    return _SpeakerProbabilities()


@dataclass(frozen=True)
class MossOutput:
    segments: List[dict]
    text: str
    covered_until: Optional[float]
    truncated: bool = False


def transcribe(
    wav_path: Path,
    *,
    device: Device,
    stopping_criteria=None,
    status_callback: Optional[Callable[[str], None]] = None,
    transcribed_to: Optional[Callable[[float], None]] = None,
    loaded: Optional[Callable[[], None]] = None,
) -> MossOutput:
    import soundfile as sf

    require_package(packages.MOSS)
    from moss_transcribe_diarize import (
        MossTranscribeDiarizeForConditionalGeneration,
        MossTranscribeDiarizeProcessor,
    )

    _register_attention()
    duration = float(sf.info(str(wav_path)).duration)
    notice_if_missing(MOSS_MODEL_ID, "MOSS", status_callback)
    processor = load_pretrained(MOSS_MODEL_ID, MossTranscribeDiarizeProcessor.from_pretrained)
    model = None
    try:
        # 照官方 README：dtype="auto" 載入後再轉精度（直接指定 dtype 反而 OOM，上游 issue #20）
        model = load_pretrained(
            MOSS_MODEL_ID,
            lambda path: MossTranscribeDiarizeForConditionalGeneration.from_pretrained(
                path, dtype="auto", attn_implementation=ATTN_IMPLEMENTATION),
        ).to(dtype=device.torch_dtype()).to(device.name).eval()
        if loaded is not None:
            loaded()
        # 推論放在獨立函式裡：返回時輸入特徵、輸出等張量都已離開作用域，下面才真的釋放得掉
        text, generated_tokens, max_new_tokens, tags = _generate(
            model, processor, wav_path, duration, stopping_criteria, status_callback, transcribed_to, device)
    finally:
        del model
        device.free_memory()

    parsed = _parse(text, tags)
    incomplete = bool(text[parsed.consumed:].strip())
    return MossOutput(parsed.segments, text, covered_until(
        parsed.pieces, incomplete=incomplete,
        generated_tokens=generated_tokens, max_new_tokens=max_new_tokens),
        truncated=is_truncated(incomplete=incomplete, generated_tokens=generated_tokens,
                               max_new_tokens=max_new_tokens))


RELEASE_EVERY_TOKENS = 256
RELEASE_IDLE_GIB = 1.0


class _IdleVramRelease:
    def __init__(self, device: Device):
        import torch

        self._cuda = torch.cuda
        self._card = device.name
        self._tokens = 0
        self.releases = 0

    def __call__(self, input_ids, scores, **kwargs) -> bool:
        self._tokens += 1
        if self._tokens % RELEASE_EVERY_TOKENS == 0:
            idle = self._cuda.memory_reserved(self._card) - self._cuda.memory_allocated(self._card)
            if idle > RELEASE_IDLE_GIB * 2 ** 30:
                self._cuda.empty_cache()
                self.releases += 1
        return False


def _vram_peaks(device: Device) -> str:
    import torch

    gib = 2 ** 30
    return (f"顯存峰值：配置 {torch.cuda.max_memory_allocated(device.name) / gib:.2f} GiB、"
            f"保留 {torch.cuda.max_memory_reserved(device.name) / gib:.2f} GiB")


def _generate(model, processor, wav_path: Path, duration: float, stopping_criteria, status_callback,
              transcribed_to, device: Device) -> Tuple[str, int, int, Optional[List[SpeakerTag]]]:
    import torch
    from moss_transcribe_diarize.inference_utils import (
        DEFAULT_PROMPT,
        build_transcription_messages,
        prepare_inputs,
    )
    from transformers import LogitsProcessorList, StoppingCriteriaList

    torch_device = device.torch_device()
    messages = build_transcription_messages(str(wav_path), DEFAULT_PROMPT)
    with device.autocast():
        inputs = prepare_inputs(processor, messages, max_length=MAX_LENGTH,
                                device=torch_device).to(torch_device)
    if device.dtype == "float32":
        inputs["input_features"] = inputs["input_features"].to(device.torch_dtype())
    prompt_len = int(inputs["input_ids"].shape[1])
    max_new_tokens = generation_budget(prompt_len, duration)
    logger.info(f"MOSS 輸入 {prompt_len} tokens（音檔 {duration:.0f}s），"
                f"max_new_tokens={max_new_tokens}")

    generation_config = copy.deepcopy(model.generation_config)
    generation_config.max_new_tokens = max_new_tokens
    generation_config.do_sample = False
    streamer = (_make_progress_streamer(processor.tokenizer, duration, status_callback, transcribed_to)
                if status_callback else None)
    criteria = [*(stopping_criteria or ())]
    release = _IdleVramRelease(device) if device.is_gpu else None
    if release is not None:
        criteria.append(release)
    speaker_probabilities = _make_speaker_probabilities(processor.tokenizer)
    with torch.inference_mode(), device.autocast():
        output_ids = model.generate(
            input_ids=inputs["input_ids"],
            attention_mask=inputs["attention_mask"],
            input_features=inputs["input_features"],
            audio_feature_lengths=inputs["audio_feature_lengths"],
            audio_chunk_mapping=inputs["audio_chunk_mapping"],
            generation_config=generation_config,
            logits_processor=LogitsProcessorList([speaker_probabilities]),
            stopping_criteria=StoppingCriteriaList(criteria),
            streamer=streamer,
        )
    generated = output_ids[0][prompt_len:]
    generated_tokens = int(generated.numel())
    tags = speaker_probabilities.finish(output_ids[0])
    vram = ("" if release is None
            else f"{_vram_peaks(device)}；生成中釋放閒置顯存 {release.releases} 次；")
    logger.info(f"MOSS 生成 {generated_tokens} tokens；{vram}"
                f"說話者標籤 {'沒有記到' if tags is None else f'{len(tags)} 個'}")
    text = processor.tokenizer.decode(generated, skip_special_tokens=True).strip()
    return text, generated_tokens, max_new_tokens, tags
