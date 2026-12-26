"""本機供應商（local provider）：說話者分離 + 轉錄 + 強制對齊。

Docker 模式下只在主機端 GPU worker（local_asr 佇列）上執行，免安裝模式則在行程內的
local_asr 執行緒池執行——本機轉接器（provider.py）第一次轉錄時才延遲 import 本模組，
Docker 容器 worker 不需要 transformers/CUDA 相依。

三種模型（畫面列出的本機模型，見 GET /providers；權重對照見 weights.MODEL_REPOS）：
  * moss-align（預設）：MOSS-Transcribe-Diarize 一次產生說話者、時間與文字，
    再由 Qwen3-ForcedAligner 斷行並補逐詞時間戳
  * moss-qwen3-asr：MOSS 分離後，文字改由 Qwen3-ASR 逐段轉錄（MOSS 文字留作 text_alt）
  * vibevoice-qwen3-asr（舊版）：VibeVoice-ASR 分離 + Qwen3-ASR 逐段轉錄

共同的後段：
  1. Qwen3-ForcedAligner 把每段文字對回音訊 → 逐詞時間戳；對齊失敗的段沒有逐字時間
  2. 整理成片段：說話者編號、起訖時間、文字與逐字時間，時間軸為輸入檔（上游的分段轉錄
     負責還原回原音檔的時間軸）。依句尾標點斷行、四種輸出格式都由輸出格式模組
     （app.services.output_format）從片段產生

VRAM 策略：各模型依序載入、用完即釋放，不可同時常駐。依音檔長度把部分權重
放到 CPU（_gpu_weight_limit）只有舊版 VibeVoice 會用到。

裝置與精度：MOSS 與強制對齊照本機的轉接器傳入的裝置與精度跑（app.transcription.local.device），
顯卡專用的記憶體釋放只在顯卡上做；兩個隱藏的模型自己的階段（VibeVoice、Qwen3-ASR）照舊只在顯卡上跑
（#402 Q14）。
"""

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
# HF_HOME 由 weights 模組（權重單一事實來源）於 import 時設定
from app.transcription.local.weights import (  # noqa: F401 — re-export 供既有引用
    ALIGNER_MODEL_ID,
    ASR_MODEL_ID,
    DIARIZATION_MODEL_ID,
    MOSS_ALIGN,
    is_moss_model,
    load_pretrained,
    normalize_model,
    notice_if_missing,
)
# 權重載入進度條的每次刷新在 Celery 日誌都是一行 WARNING，關閉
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

# transformers 只留 error（被消音的提示與理由見 packages.quiet_transformers）。要在第一次匯入
# transformers 之前：上面的匯入都不會匯入它，transformers 在下面的函式裡才匯入
packages.quiet_transformers()

logger = setup_logger(__name__)

# CPU offload 是 VRAM 策略刻意為之（見 _gpu_weight_limit），不需每次提醒
logging.getLogger("accelerate.big_modeling").setLevel(logging.ERROR)
# transformers 5.13 的 VibeVoice 內部自行傳遞已棄用的 acoustic_tokenizer_chunk_size
# kwarg，呼叫端無法避免，濾掉其 FutureWarning
warnings.filterwarnings(
    "ignore", category=FutureWarning, message=r".*acoustic_tokenizer_chunk_size.*")

DIARIZATION_SAMPLE_RATE = 24000   # VibeVoice 要求 24 kHz
MOSS_SAMPLE_RATE = 16000          # MOSS（Whisper 前端）16 kHz；Qwen3-ASR／對齊器會自行重採樣

# 內建斷詞把假名視為空白分隔文字、標點僅丟棄不切分，假名串會跨標點黏成一詞；
# 在斷行標點後補空白強制切開，確保「整段斷詞」與「逐句斷詞」的詞序一致
# （輸出格式模組斷行時照同樣的規則逐句斷詞，才對得上存下來的逐字時間）
_ALIGN_BREAK_RE = re.compile(r"([。．！？!?…、，,])")


def _insert_align_breaks(text: str) -> str:
    return _ALIGN_BREAK_RE.sub(r"\1 ", text)


def _gpu_weight_limit(duration_seconds: float) -> str:
    """依音檔長度決定 bf16 權重的 GPU 上限：越長的檔 KV cache 越大，
    要把更多權重擠去 CPU 讓出 VRAM（實測 10.5 分鐘 @11GiB 峰值 15.95GB/16GB）。"""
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
    """用進度與取消物件產生 generate 的停止生成條件（StoppingCriteria）。

    長檔 diarization 的單次 generate 可達數分鐘，靠它在解碼途中停下
    （prefill 階段無法中斷，會等第一個 token 出來才開始檢查）；
    每 2 秒最多查一次取消，避免每個解碼步都打 Redis。
    """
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
    """轉成分離模型要求取樣率的 mono wav 暫存檔（VibeVoice 24 kHz、MOSS 16 kHz）。"""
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
    """MOSS 在 ``device`` 上一次產生說話者、時間與文字：片段與 VibeVoice 相同結構，連同可能提早停止、或最後一段
    沒有文字時擔保轉錄到哪一秒，以及輸出是不是被截斷（見 :class:`app.transcription.local.moss.MossOutput`）。

    用顯卡時在這個行程裡跑；用 CPU 時在獨立的行程裡跑（:func:`_moss_on_the_cpu`）。"""
    if not device.is_gpu:
        return _moss_on_the_cpu(wav_path, progress, device)
    from app.transcription.local import moss

    output = moss.transcribe(
        wav_path,
        device=device,
        stopping_criteria=_make_cancel_stopping_criteria(progress),
        status_callback=progress.report)
    # generate 可能因為取消而中途停下，輸出不完整，必須在使用前中止
    progress.raise_if_cancelled()
    return output


@dataclass(frozen=True)
class _MossJob:
    """交給跑 MOSS 的行程的：轉成 16 kHz 的錄音與用的裝置。"""

    wav: Path
    device: Device


def _moss_on_the_cpu(wav_path: Path, progress: ProgressAndCancel, device: Device) -> MossOutput:
    """用 CPU 時，MOSS 在獨立的行程裡跑，跑完就結束（#408、#402 Q9）：記憶體一定全部還回去，按取消直接結束行程。

    分段轉錄的每一段（含接續段）都從這裡起一個 MOSS 的行程；起之前看可用的記憶體的是呼叫端
    （:func:`_set_notice_if_memory_is_low`），提示才涵蓋同一段的強制對齊。"""
    return model_process.run(_moss_in_its_process, _MossJob(wav_path, device), progress, name="MOSS")


def _moss_in_its_process(job: _MossJob, child: model_process.Child) -> MossOutput:
    """在跑 MOSS 的行程裡執行：載入完模型才調低優先順序（``child.loaded``）。取消由伺服器直接結束這個行程，不必
    停止生成的條件。"""
    from app.transcription.local import moss

    return moss.transcribe(job.wav, device=job.device, status_callback=child.progress.report, loaded=child.loaded)


LOW_MEMORY_NOTICE = "其他程式佔用了很多記憶體，轉錄可能很慢，關掉一些程式會快一點"
"""用 CPU 時，每段開始前可用的記憶體不夠的提示（#402 Q20 的原文，#409）：照樣轉。"""


def _set_notice_if_memory_is_low(progress: ProgressAndCancel, device: Device) -> bool:
    """用 CPU 時，每段開始前（起 MOSS 的行程之前）可用的記憶體放不下 MOSS 的行程，就設提示
    （:meth:`ProgressAndCancel.set_notice`），回傳設了沒有。設了的提示一直留著，呼叫端在這一段結束時用
    ``set_notice(None)`` 拿掉。畫面只顯示最新一則進度，提示要跟著這一段之後的每一則才一直看得到。

    只在這裡看：那時伺服器與瀏覽器已經算在用掉的裡面，MOSS 的行程是一段裡最大的；強制對齊的行程比較小，不另外看
    （#404）。用顯卡時不看。"""
    if device.is_gpu:
        return False
    memory = cpu.memory()
    if not memory.available_is_low:
        return False
    assert memory.available_gb is not None  # 查不到時不算不夠
    logger.info(f"可用的記憶體 {cpu.rounded_down(memory.available_gb):.1f} GB，低於 {cpu.CPU_LOW_AVAILABLE_MEMORY_GB} GB："
                "提示其他程式佔用了很多記憶體，照樣轉")
    progress.set_notice(LOW_MEMORY_NOTICE)
    return True


def _entries_from_segments(segments: List[dict]) -> List[dict]:
    """moss-align：直接採用 MOSS 的文字，不再經 Qwen3-ASR 轉錄（沒有第二份假設）。說話者機率照帶
    （``speaker_probs``，見 :func:`_build_segment_records`）。

    parse_output 已丟棄空文字片段；這裡再擋一次是因為對齊器不能處理空文字。
    """
    return [
        {"start": float(seg["Start"]), "end": float(seg["End"]),
         "speaker": int(seg.get("Speaker", 0)), "text": seg["Content"], "text_alt": None,
         "speaker_probs": seg.get("SpeakerProbs")}
        for seg in segments if (seg.get("Content") or "").strip()
    ]


def _run_diarization(wav_path: Path, progress: ProgressAndCancel) -> List[dict]:
    """VibeVoice-ASR 整檔說話者分離，回傳 [{Start, End, Speaker, ...}]。"""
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
        # 取消可能是 generate 中途被 StoppingCriteria 停下，輸出不完整，
        # 必須在 decode 前中止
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
    """把 [start, end) 區間切片寫成暫存 wav，空片段回傳 False。"""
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
    """Qwen3-ASR 逐段轉錄，回傳 [{start, end, speaker, text}]（輸入檔時間軸）。"""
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
                # 至少 512；長片段按每秒 16 token 放寬（語速再快約 8 字/秒），避免尾端被截掉
                output_ids = model.generate(
                    **inputs, max_new_tokens=max(512, int((end - start) * 16)))
            generated_ids = output_ids[:, inputs["input_ids"].shape[1]:]
            text = processor.decode(
                generated_ids, return_format="transcription_only")[0].strip()

            if text:
                entries.append({
                    "start": start, "end": end, "speaker": speaker, "text": text,
                    # 分離模型（VibeVoice 或 MOSS）本來就會產出文字，留著當第二份假設：
                    # 與 Qwen 不一致處就是需要人工複查的候選
                    "text_alt": (seg.get("Content") or "").strip() or None,
                    # 說話者照樣是 MOSS 分的（VibeVoice 沒有說話者機率）
                    "speaker_probs": seg.get("SpeakerProbs"),
                })
            if i % 10 == 0 or i == total:
                progress.report(f"轉錄中 {i}/{total}")
    finally:
        _free_model(model, processor)
        segment_wav.unlink(missing_ok=True)

    return entries


def _aligner_placement(device: Device) -> dict:
    """強制對齊模型放在 ``device`` 上的方式（``from_pretrained`` 的參數）。

    CPU：整個放在 CPU。顯卡：照舊交給 transformers 放（``device_map="auto"``），顯卡快滿時它把一部分放到 CPU，
    照樣對得出逐字時間。好幾張顯卡時它會分到每一張，所以 ``max_memory`` 只留這張顯卡與 CPU。只有一張顯卡時
    不給 ``max_memory``：給了，transformers 5.13 就不在顯卡與 CPU 各留一成的緩衝，顯卡快滿時放法會和改動前不同。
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
    """強制對齊每一段寫的暫存 wav（錄音的片段）。"""
    return wav_path.parent / f"{wav_path.stem}_align.wav"


def _align_segments(
    wav_path: Path,
    entries: List[dict],
    progress: ProgressAndCancel,
    device: Device,
    loaded: Optional[Callable[[], None]] = None,
):
    """Qwen3-ForcedAligner 在 ``device`` 上逐段強制對齊，將逐詞時間戳寫入 entry["words"]。

    詞的時間為「該段內」相對秒數；斷詞用內建逐字模式（language=None，
    不依賴 nagisa），對字幕級精度足夠。``loaded`` 在模型載入完、第一個片段之前呼叫：用 CPU 時跑強制對齊的行程在這時
    才調低優先順序（#408）。
    """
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
    """在 ``device`` 上強制對齊，把逐字時間寫進各段；對齊流程整體失敗時不拋例外，只通知使用者，沒對到的段
    不帶逐字時間，輸出格式模組把它們整段當成一行。用 CPU 時在獨立的行程裡跑（#408）。

    取消與 app 關閉照樣往外丟：不然關 app 時正在對齊的任務會被記成完成、卻沒有逐字時間。"""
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
                # 行程被結束時來不及刪它寫的暫存 wav：錄音的片段不留在使用者的電腦上
                _align_wav(wav_path).unlink(missing_ok=True)
    except TranscriptionCancelledError:
        raise
    except Exception as e:
        if isinstance(e, TaskFailedError) and e.failure.code == ErrorCode.INTERRUPTED:
            raise
        logger.warning(f"強制對齊不可用，全部退回片段時間戳: {e}")
        # 結果仍可用但少了斷行與逐字時間（例如對齊器首次下載失敗），讓使用者看得到
        progress.report("強制對齊失敗，改用片段時間")


@dataclass(frozen=True)
class _AlignJob:
    """交給跑強制對齊的行程的：轉成 16 kHz 的錄音、要對齊的片段與用的裝置。"""

    wav: Path
    entries: List[dict]
    device: Device


def _align_in_its_process(job: _AlignJob, child: model_process.Child) -> List[dict]:
    """在跑強制對齊的行程裡執行，回傳寫好逐字時間的片段：行程之間不共用記憶體，片段要傳回去。"""
    _align_segments(job.wav, job.entries, child.progress, job.device, loaded=child.loaded)
    return job.entries


def _build_segment_records(entries: List[dict], source: str = "qwen") -> List[dict]:
    """把片段整理成上層要持久化的結構（時間軸＝輸入檔，由分段轉錄平移、還原回原音檔）。

    ``seg_key`` 是序號而非時間，因為重新轉錄時片段順序穩定、時間可能微幅
    浮動；以序號為鍵才能覆寫而不是長出重複資料。``source`` 記錄主要文字的來源模型。

    MOSS 分的說話者另帶 ``speaker_probs``：{說話者編號: 機率}，編號和 ``speaker`` 同一套（例如 ``S0``），是 MOSS
    寫這個片段的說話者標籤時給各編號的機率。分段轉錄換說話者編號時跟著換，最後只留下片段的說話者的機率
    （:mod:`app.transcription.speaker_confidence`）。沒有的片段（VibeVoice、沒有自己的說話者標籤的段）不帶。
    """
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
    """對單一音訊檔執行分離＋轉錄，回傳轉錄結果（片段與用量）的 dict，不附著 LRC 文字。

    model 為前端 Local 選項（見模組說明）；未指定或不認得時用預設的 moss-align。``device`` 是 MOSS 與強制對齊
    用的裝置與精度，由本機的轉接器決定。
    使用者取消時，各檢查點經 ``progress`` 拋出 TranscriptionCancelledError；
    各階段的 finally 會照常釋放模型與暫存檔。
    """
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
            # 每段開始前看可用的記憶體（#409）：提示和下面這一則同時出現，跟著這一段的每一則進度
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
            # 沒有片段時不必載入對齊器
            _align_with_fallback(wav, entries, progress, device)
        records = _build_segment_records(entries, source)
        if not records:
            logger.warning("本機的模型沒有轉錄出任何內容")

        return {
            # 沒有轉錄出任何內容也算轉完（空段，#327），和 Gemini 正常結束卻沒有內容時一樣：分段轉錄時
            # 其他段的片段照樣保留，這一段有沒有漏掉內容照掉尾的規則看；整個任務都沒有片段時，任務生命
            # 週期拿 text 與錯誤碼回報失敗
            "success": True,
            "text": "" if records else "本機的模型沒有轉錄出任何內容",
            "error_code": None if records else ErrorCode.NO_TRANSCRIPT,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "service_tier_used": "local",
            "segments": records,
            # MOSS 可能提早停止、或最後一段沒有文字時擔保轉錄到哪一秒（輸入檔的時間軸）；分段轉錄照它
            # 決定要不要接續（#94、#325）
            "covered_until": covered_until,
            # 輸出被截斷：分段轉錄不等一分鐘的聲音就接續（#326）
            "truncated": truncated,
        }
    finally:
        if noticed:
            # 這一段結束（含失敗與取消）就拿掉：下一段夠了就不再提示，結束的檔案卡上也不留著
            progress.set_notice(None)
        if wav:
            wav.unlink(missing_ok=True)
