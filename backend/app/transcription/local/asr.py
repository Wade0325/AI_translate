"""VRAM 策略：各模型依序載入、用完即釋放，不可同時常駐。"""

from __future__ import annotations

import gc
import logging
import os
import re
import subprocess
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Dict, List, Optional

from app.core.error_codes import ErrorCode, TaskFailedError
from app.transcription.local import cpu, model_process, packages
from app.transcription.local.weights import (
    ALIGNER_MODEL_ID,
    ASR_MODEL_ID,
    DIARIZATION_MODEL_ID,
    MOSS_ALIGN,
    is_moss_model,
    load_pretrained,
    normalize_model,
    notice_if_missing,
)
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

import soundfile as sf

from app.exceptions import TranscriptionCancelledError
from app.provider.base import ProgressAndCancel
from app.transcription.local.device import Device
from app.utils.audio import FFMPEG_ERRORS_ONLY
from app.utils.binaries import ffmpeg_bin
from app.utils.logger import setup_logger

if TYPE_CHECKING:
    from app.transcription.local.moss import MossOutput

packages.quiet_transformers()

logger = setup_logger(__name__)

logging.getLogger("accelerate.big_modeling").setLevel(logging.ERROR)
# transformers 5.13 的 VibeVoice 內部自行傳遞已棄用的 acoustic_tokenizer_chunk_size
# kwarg，呼叫端無法避免，濾掉其 FutureWarning
warnings.filterwarnings(
    "ignore", category=FutureWarning, message=r".*acoustic_tokenizer_chunk_size.*")

DIARIZATION_SAMPLE_RATE = 24000  # VibeVoice 要求 24 kHz
MOSS_SAMPLE_RATE = 16000

# 內建斷詞把假名視為空白分隔文字、標點僅丟棄不切分，假名串會跨標點黏成一詞；在斷行標點後補空白強制切開
_ALIGN_BREAK_RE = re.compile(r"([。．！？!?…、，,])")


def _insert_align_breaks(text: str) -> str:
    return _ALIGN_BREAK_RE.sub(r"\1 ", text)


def _gpu_weight_limit(duration_seconds: float) -> str:
    """越長的檔 KV cache 越大，要把更多權重擠去 CPU 讓出 VRAM（實測 10.5 分鐘 @11GiB 峰值 15.95GB/16GB）。"""
    if duration_seconds <= 480:
        return "11GiB"
    if duration_seconds <= 900:
        return "9GiB"
    return "7GiB"

_LANGUAGE_MAP = {
    "ja": "Japanese", "japanese": "Japanese", "日文": "Japanese", "日本語": "Japanese",
    "zh": "Chinese", "zh-tw": "Chinese", "zh-cn": "Chinese",
    "chinese": "Chinese", "中文": "Chinese", "繁體中文": "Chinese",
    "en": "English", "english": "English", "英文": "English",
    "ko": "Korean", "korean": "Korean", "韓文": "Korean",
}


def _make_cancel_stopping_criteria(progress: ProgressAndCancel):
    from transformers import StoppingCriteria, StoppingCriteriaList

    class _CancelCriteria(StoppingCriteria):
        def __init__(self):
            self._last_check = 0.0
            self._cancelled = False

        def __call__(self, input_ids, scores, **kwargs):
            now = time.monotonic()
            if not self._cancelled and now - self._last_check >= 2.0:
                self._last_check = now
                self._cancelled = progress.cancel_requested()
            return self._cancelled

    return StoppingCriteriaList([_CancelCriteria()])


def _free_model(*objects) -> None:
    import torch
    for obj in objects:
        del obj
    gc.collect()
    torch.cuda.empty_cache()


def _to_mono(audio_path: Path, sample_rate: int) -> Path:
    output = audio_path.parent / f"{audio_path.stem}_mono{sample_rate // 1000}k.wav"
    result = subprocess.run(
        [ffmpeg_bin(), *FFMPEG_ERRORS_ONLY, "-y", "-i", str(audio_path),
         "-ac", "1", "-ar", str(sample_rate), str(output)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"ffmpeg 轉 {sample_rate // 1000}kHz 失敗: {result.stderr.strip()[-200:]}")
    return output


def _run_moss(wav_path: Path, progress: ProgressAndCancel, device: Device) -> MossOutput:
    if not device.is_gpu:
        return _moss_on_the_cpu(wav_path, progress, device)
    from app.transcription.local import moss

    output = moss.transcribe(
        wav_path,
        device=device,
        stopping_criteria=_make_cancel_stopping_criteria(progress),
        status_callback=progress.report,
        transcribed_to=progress.transcribed_to)
    progress.raise_if_cancelled()
    return output


@dataclass(frozen=True)
class _MossJob:
    wav: Path
    device: Device


def _moss_on_the_cpu(wav_path: Path, progress: ProgressAndCancel, device: Device) -> MossOutput:
    return model_process.run(_moss_in_its_process, _MossJob(wav_path, device), progress, name="MOSS")


def _moss_in_its_process(job: _MossJob, child: model_process.Child) -> MossOutput:
    from app.transcription.local import moss

    return moss.transcribe(job.wav, device=job.device, status_callback=child.progress.report,
                           transcribed_to=child.progress.transcribed_to, loaded=child.loaded)


LOW_MEMORY_NOTICE = "其他程式佔用了很多記憶體，轉錄可能很慢，關掉一些程式會快一點"


def _set_notice_if_memory_is_low(progress: ProgressAndCancel, device: Device) -> bool:
    if device.is_gpu:
        return False
    memory = cpu.memory()
    if not memory.available_is_low:
        return False
    assert memory.available_gb is not None
    logger.info(f"可用的記憶體 {cpu.rounded_down(memory.available_gb):.1f} GB，低於 {cpu.CPU_LOW_AVAILABLE_MEMORY_GB} GB："
                "提示其他程式佔用了很多記憶體，照樣轉")
    progress.set_notice(LOW_MEMORY_NOTICE)
    return True


def _entries_from_segments(segments: List[dict]) -> List[dict]:
    return [
        {"start": float(seg["Start"]), "end": float(seg["End"]),
         "speaker": int(seg.get("Speaker", 0)), "text": seg["Content"], "text_alt": None,
         "speaker_probs": seg.get("SpeakerProbs")}
        for seg in segments if (seg.get("Content") or "").strip()
    ]


def _run_diarization(wav_path: Path, progress: ProgressAndCancel) -> List[dict]:
    import torch
    from transformers import AutoProcessor, VibeVoiceAsrForConditionalGeneration

    info = sf.info(str(wav_path))
    gpu_limit = _gpu_weight_limit(info.duration)
    logger.info(f"音檔 {info.duration:.0f}s，GPU 權重上限 {gpu_limit}")

    notice_if_missing(DIARIZATION_MODEL_ID, "VibeVoice-ASR", progress.report)
    processor = load_pretrained(DIARIZATION_MODEL_ID, AutoProcessor.from_pretrained)
    model = load_pretrained(
        DIARIZATION_MODEL_ID,
        lambda path: VibeVoiceAsrForConditionalGeneration.from_pretrained(
            path,
            device_map="auto",
            dtype=torch.bfloat16,
            max_memory={0: gpu_limit, "cpu": "26GiB"},
        ))
    model.eval()

    try:
        inputs = processor.apply_transcription_request(audio=str(wav_path))
        inputs = inputs.to(model.device).to(torch.bfloat16)
        with torch.inference_mode():
            output_ids = model.generate(
                **inputs, max_new_tokens=8192,
                stopping_criteria=_make_cancel_stopping_criteria(progress))
        progress.raise_if_cancelled()
        generated_ids = output_ids[:, inputs["input_ids"].shape[1]:]
        segments = processor.decode(generated_ids, return_format="parsed")[0]
    finally:
        _free_model(model, processor)

    if isinstance(segments, dict):
        segments = [segments]
    if not isinstance(segments, list):
        raise RuntimeError(f"VibeVoice 輸出無法解析為片段列表: {type(segments)}")
    return segments


def _write_segment_wav(audio_data, sr: int, start: float, end: float, path: Path) -> bool:
    piece = audio_data[int(start * sr):int(end * sr)]
    if not len(piece):
        return False
    sf.write(str(path), piece, sr)
    return True


def _transcribe_segments(
    wav_path: Path,
    segments: List[dict],
    language: Optional[str],
    progress: ProgressAndCancel,
) -> List[dict]:
    import torch
    from transformers import AutoProcessor, Qwen3ASRForConditionalGeneration

    notice_if_missing(ASR_MODEL_ID, "Qwen3-ASR", progress.report)
    processor = load_pretrained(ASR_MODEL_ID, AutoProcessor.from_pretrained)
    model = load_pretrained(
        ASR_MODEL_ID,
        lambda path: Qwen3ASRForConditionalGeneration.from_pretrained(
            path, device_map="auto", dtype=torch.bfloat16))
    model.eval()

    audio_data, sr = sf.read(str(wav_path), dtype="float32")
    segment_wav = wav_path.parent / f"{wav_path.stem}_seg.wav"
    entries: List[dict] = []

    try:
        total = len(segments)
        for i, seg in enumerate(segments, 1):
            progress.raise_if_cancelled()
            start = float(seg.get("Start", 0.0))
            end = float(seg.get("End", 0.0))
            speaker = int(seg.get("Speaker", 0))

            if not _write_segment_wav(audio_data, sr, start, end, segment_wav):
                continue

            request_kwargs = {"audio": str(segment_wav)}
            if language:
                request_kwargs["language"] = language
            inputs = processor.apply_transcription_request(**request_kwargs)
            inputs = inputs.to(model.device).to(torch.bfloat16)
            with torch.inference_mode():
                output_ids = model.generate(
                    **inputs, max_new_tokens=max(512, int((end - start) * 16)))
            generated_ids = output_ids[:, inputs["input_ids"].shape[1]:]
            text = processor.decode(
                generated_ids, return_format="transcription_only")[0].strip()

            if text:
                entries.append({
                    "start": start, "end": end, "speaker": speaker, "text": text,
                    "text_alt": (seg.get("Content") or "").strip() or None,
                    "speaker_probs": seg.get("SpeakerProbs"),
                })
            if i % 10 == 0 or i == total:
                progress.report(f"轉錄中 {i}/{total}")
    finally:
        _free_model(model, processor)
        segment_wav.unlink(missing_ok=True)

    return entries


def _aligner_placement(device: Device) -> dict:
    """好幾張顯卡時它會分到每一張，所以 ``max_memory`` 只留這張顯卡與 CPU。只有一張顯卡時不給 ``max_memory``：給了，
    transformers 5.13 就不在顯卡與 CPU 各留一成的緩衝。
    """
    if not device.is_gpu:
        return {"device_map": device.name}
    import torch

    if torch.cuda.device_count() <= 1:
        return {"device_map": "auto"}
    from accelerate.utils import get_max_memory

    card = device.torch_device().index
    return {"device_map": "auto",
            "max_memory": {key: size for key, size in get_max_memory().items() if key in (card, "cpu")}}


def _align_wav(wav_path: Path) -> Path:
    return wav_path.parent / f"{wav_path.stem}_align.wav"


def _align_segments(
    wav_path: Path,
    entries: List[dict],
    progress: ProgressAndCancel,
    device: Device,
    loaded: Optional[Callable[[], None]] = None,
):
    """斷詞用內建逐字模式（language=None，不依賴 nagisa）"""
    import torch
    from transformers import AutoProcessor, Qwen3ASRForTokenClassification

    notice_if_missing(ALIGNER_MODEL_ID, "Qwen3-ForcedAligner", progress.report)
    processor = load_pretrained(ALIGNER_MODEL_ID, AutoProcessor.from_pretrained)
    dtype = device.torch_dtype()
    placement = _aligner_placement(device)
    model = load_pretrained(
        ALIGNER_MODEL_ID,
        lambda path: Qwen3ASRForTokenClassification.from_pretrained(path, dtype=dtype, **placement))
    model.eval()
    if loaded is not None:
        loaded()

    audio_data, sr = sf.read(str(wav_path), dtype="float32")
    segment_wav = _align_wav(wav_path)

    try:
        total = len(entries)
        for i, entry in enumerate(entries, 1):
            # 取消檢查必須在 per-segment try 之外，否則會被當成對齊失敗吞掉
            progress.raise_if_cancelled()
            entry["words"] = None
            if not _write_segment_wav(
                    audio_data, sr, entry["start"], entry["end"], segment_wav):
                continue
            try:
                inputs, word_lists = processor.prepare_forced_aligner_inputs(
                    audio=str(segment_wav),
                    transcript=_insert_align_breaks(entry["text"]),
                    language=None)
                inputs.pop("num_audio_tokens", None)
                inputs = inputs.to(model.device).to(dtype)
                with torch.inference_mode():
                    logits = model(**inputs).logits
                entry["words"] = processor.decode_forced_alignment(
                    logits, inputs["input_ids"], word_lists,
                    model.config.timestamp_token_id)[0]
            except Exception as e:
                logger.warning(f"片段 {i}/{total} 強制對齊失敗，退回片段時間戳: {e}")
            if i % 10 == 0 or i == total:
                progress.report(f"強制對齊中 {i}/{total}")
    finally:
        device.free_memory()
        segment_wav.unlink(missing_ok=True)


def _align_with_fallback(
    wav_path: Path,
    entries: List[dict],
    progress: ProgressAndCancel,
    device: Device,
) -> None:
    try:
        progress.report("強制對齊中")
        logger.info(f"開始用 Qwen3-ForcedAligner 強制對齊 {len(entries)} 個片段")
        if device.is_gpu:
            _align_segments(wav_path, entries, progress, device)
        else:
            try:
                entries[:] = model_process.run(_align_in_its_process, _AlignJob(wav_path, entries, device), progress,
                                               name="強制對齊")
            finally:
                _align_wav(wav_path).unlink(missing_ok=True)
    except TranscriptionCancelledError:
        raise
    except Exception as e:
        if isinstance(e, TaskFailedError) and e.failure.code == ErrorCode.INTERRUPTED:
            raise
        logger.warning(f"強制對齊不可用，全部退回片段時間戳: {e}")
        progress.report("強制對齊失敗，改用片段時間")


@dataclass(frozen=True)
class _AlignJob:
    wav: Path
    entries: List[dict]
    device: Device


def _align_in_its_process(job: _AlignJob, child: model_process.Child) -> List[dict]:
    _align_segments(job.wav, job.entries, child.progress, job.device, loaded=child.loaded)
    return job.entries


def _build_segment_records(entries: List[dict], source: str = "qwen") -> List[dict]:
    records: List[dict] = []
    for i, e in enumerate(entries):
        words = [
            {"text": w.get("text"),
             "start": e["start"] + w["start_time"],
             "end": e["start"] + w["end_time"]}
            for w in (e.get("words") or [])
            if w.get("start_time") is not None and w.get("end_time") is not None
        ]
        record = {
            "seg_key": f"{i:04d}",
            "seq": i,
            "start": e["start"],
            "end": e["end"],
            "speaker": f"S{e['speaker']}",
            "text": e["text"],
            "text_alt": e.get("text_alt"),
            "source": source,
            "words": words or None,
        }
        if e.get("speaker_probs") is not None:
            record["speaker_probs"] = {f"S{speaker}": p for speaker, p in e["speaker_probs"].items()}
        records.append(record)
    return records


def transcribe_with_local_models(
    audio_path: Path,
    source_lang: Optional[str],
    progress: ProgressAndCancel,
    model: Optional[str] = None,
    *,
    device: Device,
) -> Dict:
    model = normalize_model(model)
    use_moss = is_moss_model(model)
    language = _LANGUAGE_MAP.get((source_lang or "").strip().lower())
    wav: Optional[Path] = None
    covered_until: Optional[float] = None
    truncated = False
    noticed = False

    try:
        progress.report("準備音檔中")
        wav = _to_mono(audio_path, MOSS_SAMPLE_RATE if use_moss else DIARIZATION_SAMPLE_RATE)
        progress.raise_if_cancelled()

        if use_moss:
            noticed = _set_notice_if_memory_is_low(progress, device)
            progress.report("轉錄中")
            logger.info("開始用 MOSS 轉錄與分離說話者")
            output = _run_moss(wav, progress, device)
            segments, covered_until, truncated = output.segments, output.covered_until, output.truncated
        else:
            progress.report("說話者分離中")
            logger.info("開始用 VibeVoice-ASR 分離說話者")
            segments = _run_diarization(wav, progress)
        speakers = {int(s.get("Speaker", 0)) for s in segments}
        logger.info(f"說話者分離完成: {len(segments)} 段, {len(speakers)} 位說話者 (model={model})")

        if model == MOSS_ALIGN:
            entries = _entries_from_segments(segments)
            source = "moss"
        else:
            progress.report("轉錄中")
            logger.info(f"開始用 Qwen3-ASR 轉錄 {len(segments)} 段")
            entries = _transcribe_segments(wav, segments, language, progress)
            source = "qwen"
        if entries:
            _align_with_fallback(wav, entries, progress, device)
        records = _build_segment_records(entries, source)
        if not records:
            logger.warning("本機的模型沒有轉錄出任何內容")

        return {
            "success": True,
            "text": "" if records else "本機的模型沒有轉錄出任何內容",
            "error_code": None if records else ErrorCode.NO_TRANSCRIPT,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "service_tier_used": "local",
            "segments": records,
            "covered_until": covered_until,
            "truncated": truncated,
        }
    finally:
        if noticed:
            progress.set_notice(None)
        if wav:
            wav.unlink(missing_ok=True)
