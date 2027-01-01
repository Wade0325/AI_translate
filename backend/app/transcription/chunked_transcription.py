from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.core.speaker_count import several_count
from app.core.config import get_settings
from app.core.error_codes import ErrorCode, Failure, MaybeBilledError, describe
from app.exceptions import TranscriptionCancelledError, TransientError
from app.provider.base import ProgressAndCancel, Provider, TranscribeRequest
from app.transcription import continuation, speaker_alignment, speaker_confidence, tail_loss
from app.transcription.silence_removal import SpeechView
from app.services.transcription.models import TranscriptionTaskResult
from app.services.inspection_artifacts import persist_split
from app.transcription.vad.service import get_vad_service
from app.transcription.audio import convert_to_wav, slice_audio
from app.utils.logger import setup_logger
from app.utils.paths import delete_temp_files

logger = setup_logger(__name__)

EDGE_SECONDS = 1.0


def transcribe(
    view: SpeechView,
    provider: Provider,
    request: TranscribeRequest,
    progress: ProgressAndCancel,
    *,
    temp_dir: Path,
    task_id: str,
    original_filename: str,
) -> TranscriptionTaskResult:
    return _ChunkedTranscription(
        view, provider, request, progress,
        temp_dir=temp_dir, task_id=task_id, original_filename=original_filename,
    ).run()


@dataclass(frozen=True)
class _Chunk:
    audio: Path
    duration: float
    silences: Optional[Tuple[float, ...]]
    key_prefix: str = ""
    offsets: Tuple[float, ...] = ()

    @property
    def start(self) -> float:
        return self.to_view(0.0)

    def to_view(self, seconds: float) -> float:
        for offset in reversed(self.offsets):
            seconds = seconds + offset
        return seconds

    def split_at(self, point: float, names: Tuple[str, str], audios: Tuple[Path, Path], *,
                 keep_silences: bool) -> Tuple[_Chunk, _Chunk]:
        left = right = None
        if keep_silences and self.silences is not None:
            left = tuple(b for b in self.silences if 0 < b < point)
            right = tuple(b - point for b in self.silences if point < b < self.duration)
        return (self._part(names[0], audios[0], 0.0, point, left),
                self._part(names[1], audios[1], point, self.duration - point, right))

    def _part(self, name: str, audio: Path, offset: float, duration: float,
              silences: Optional[Tuple[float, ...]]) -> _Chunk:
        return _Chunk(
            audio=audio, duration=duration, silences=silences,
            key_prefix=f"{self.key_prefix}.{name}" if self.key_prefix else name,
            offsets=self.offsets + (offset,),
        )


@dataclass(frozen=True)
class _TranscribedChunk:
    chunk: _Chunk
    result: TranscriptionTaskResult


class _Failed(Exception):
    def __init__(self, failure: Failure):
        super().__init__(failure.detail)
        self.failure = failure


class _ChunkedTranscription:
    def __init__(
        self,
        view: SpeechView,
        provider: Provider,
        request: TranscribeRequest,
        progress: ProgressAndCancel,
        *,
        temp_dir: Path,
        task_id: str,
        original_filename: str,
    ):
        capabilities = provider.capabilities()[request.model]
        self._view = view
        self._provider = provider
        self._request = request
        self._progress = progress
        self._temp_dir = temp_dir
        self._task_id = task_id
        self._original_filename = original_filename
        whole = request.single_pass_only
        self._single_pass = 0.0 if whole else capabilities.single_pass_seconds
        self._split_retry = capabilities.split_retry_on_failure and not whole
        self._continuation = capabilities.continuation and not whole
        self._align_speakers = capabilities.align_speakers_across_chunks
        self._converge_to = (several_count(request.speaker_count)
                             if capabilities.converge_to_speaker_count else None)
        self._embedder: Optional[speaker_alignment.SpeakerEmbedder] = None
        self._embedder_unusable = False
        self._wavs: Dict[Path, Path] = {}
        self._transcribed: List[_TranscribedChunk] = []
        self._usage: Optional[TranscriptionTaskResult] = None
        self._temp_files: List[Path] = []

    def run(self) -> TranscriptionTaskResult:
        whole = _Chunk(self._view.audio, self._view.duration, self._view.silence_boundaries)
        try:
            self._transcribe_in_order(whole)
            return self._merged()
        except _Failed as failed:
            return self._failed_result(failed.failure)
        except TranscriptionCancelledError as cancelled:
            cancelled.billed_usage = self._usage
            raise
        except Exception as e:
            logger.error(f"分段轉錄發生非預期的錯誤: {e}", exc_info=True)
            return self._failed_result(describe(e))
        finally:
            delete_temp_files(self._temp_files)

    def _transcribe_in_order(self, chunk: _Chunk) -> None:
        if self._single_pass <= 0 or chunk.duration <= self._single_pass:
            self._transcribe_chunk(chunk)
            return
        self._progress.raise_if_cancelled()
        halves = self._split(chunk, ("a", "b"))
        if halves is None:
            raise _Failed(self._failure(
                chunk, ErrorCode.AUDIO_UNREADABLE, "音檔較長，卻切不開，無法分段轉錄"))
        self._progress.report("分段轉錄中")
        for half in halves:
            self._transcribe_in_order(half)

    def _transcribe_chunk(self, chunk: _Chunk) -> None:
        result = self._send(chunk)
        if result.success:
            if self._continuation:
                result = self._continued(chunk, result)
            if not result.segments:
                logger.warning(f"{self._which(chunk) or '音檔'}沒有轉錄出任何內容，當成空段")
            self._transcribed.append(_TranscribedChunk(chunk, result))
            return
        code = result.error_code or ErrorCode.INTERNAL
        if code == ErrorCode.INTERRUPTED or not self._may_split_retry(chunk):
            raise _Failed(self._failure(chunk, code, result.text))
        self._progress.raise_if_cancelled()
        halves = self._split(chunk, ("s0", "s1"))
        if halves is None:
            raise _Failed(self._failure(chunk, code, result.text))
        logger.info(f"轉錄失敗，把 {chunk.duration:.1f} 秒的段切成兩段重試")
        for half in halves:
            self._transcribe_chunk(half)

    def _may_split_retry(self, chunk: _Chunk) -> bool:
        if not self._split_retry:
            return False
        minimum = get_settings().transcription_max_duration_seconds
        if chunk.duration < minimum:
            logger.info(f"失敗的段只有 {chunk.duration:.1f} 秒，短於 {minimum} 秒，不切段重試")
            return False
        return True

    def _failure(self, chunk: _Chunk, code: ErrorCode, reason: str) -> Failure:
        reason = reason.strip().removeprefix("[[").removesuffix("]]")
        which = self._which(chunk)
        return Failure(code, f"{which}：{reason}" if which else reason)

    def _which(self, chunk: _Chunk) -> str:
        if not chunk.key_prefix:
            return ""
        start, end = self._original_span(chunk)
        return f"分段轉錄的第 {len(self._transcribed) + 1} 段（{_clock(start)}–{_clock(end)}）"

    def _original_span(self, chunk: _Chunk) -> Tuple[float, float]:
        timeline = self._view.timeline
        return (timeline.to_original(chunk.start),
                timeline.to_original(chunk.start + chunk.duration, end=True))

    def _continued(self, chunk: _Chunk, result: TranscriptionTaskResult) -> TranscriptionTaskResult:
        segments: List[Dict[str, Any]] = list(result.segments)
        covered, truncated = result.covered_until, result.truncated
        settings = get_settings()
        attempts = settings.continuation_max_attempts
        for attempt in range(1, attempts + 1):
            if self._tail_loss_in(chunk, segments, covered, truncated) is None:
                break
            stopped = tail_loss.stopped_at(segments, covered_until=covered, default=0.0)
            start = continuation.resume_point(stopped, chunk.silences)
            if start <= 0:
                logger.warning(f"{self._where(chunk, stopped)}停下，在開頭附近，接續等於重轉同一段，不接續")
                break
            logger.info(f"{self._where(chunk, stopped)}提早停止，從 {self._clock_at(chunk, start)} 起"
                        f"接續（第 {attempt} 次）")
            self._progress.report(f"從 {self._clock_at(chunk, start)} 接續轉錄")
            more = self._resent_from(chunk, start, attempt)
            if more is None:
                break
            reached = tail_loss.stopped_at(more.segments, covered_until=more.covered_until,
                                           default=start)
            if reached <= stopped:
                logger.warning(f"接續沒有轉到 {self._clock_at(chunk, stopped)} 之後，算卡住，放棄接續")
                break
            segments = continuation.splice(segments, more.segments, overlap=(start, stopped))
            covered, truncated = more.covered_until, more.truncated
            if (reached - stopped < settings.continuation_min_progress_seconds
                    and self._tail_loss_in(chunk, segments, covered, truncated) is not None):
                logger.warning(f"接續只推進 {reached - stopped:.1f} 秒，算卡住，放棄接續")
                break
        else:
            if self._tail_loss_in(chunk, segments, covered, truncated) is not None:
                logger.warning(f"接續了 {attempts} 次仍沒有轉到這一段的結尾，放棄接續")
        return result.model_copy(update={"segments": segments, "covered_until": covered,
                                         "truncated": truncated})

    def _resent_from(self, chunk: _Chunk, start: float,
                     attempt: int) -> Optional[TranscriptionTaskResult]:
        audio = self._temp_dir / f"{chunk.audio.stem}.c{attempt}.wav"
        self._temp_files.append(audio)
        if not slice_audio(chunk.audio, audio, start=start):
            logger.warning(f"切不出接續的音檔（{chunk.audio.name} 從 {start:.2f} 秒），放棄接續")
            return None
        try:
            result = self._send(chunk, audio=audio, start=start)
        except _Failed as failed:
            logger.warning(f"接續失敗，保留已轉的部分: {failed.failure.detail}")
            return None
        if not result.success:
            logger.warning(f"接續失敗，保留已轉的部分: {result.text}")
            return None
        within = _Chunk(audio=audio, duration=chunk.duration - start, silences=None,
                        key_prefix=f"c{attempt}", offsets=(start,))
        covered = result.covered_until
        return result.model_copy(update={
            "segments": [_placed(segment, within) for segment in result.segments],
            "covered_until": None if covered is None else within.to_view(covered),
        })

    def _where(self, chunk: _Chunk, seconds: float) -> str:
        return f"{self._which(chunk)}在 {self._clock_at(chunk, seconds)} "

    def _clock_at(self, chunk: _Chunk, seconds: float) -> str:
        return _clock(self._view.timeline.to_original(chunk.to_view(seconds)))

    def _send(self, chunk: _Chunk, *, audio: Optional[Path] = None,
              start: float = 0.0) -> TranscriptionTaskResult:
        progress = self._progress_from(chunk, start)
        retries = 0
        while True:
            try:
                return self._send_once(audio or chunk.audio, progress)
            except MaybeBilledError as error:
                raise _Failed(self._failure(chunk, error.failure.code, error.failure.detail)) from error
            except TransientError as error:
                if retries >= get_settings().transient_error_retries:
                    logger.warning(f"暫時錯誤重試 {retries} 次仍失敗: {error}")
                    raise _Failed(self._failure(
                        chunk, describe(error).code,
                        f"暫時錯誤重試 {retries} 次仍失敗（{_why(error)}）")) from error
                retries += 1
                self._wait_before_retrying(chunk, error, retries)

    def _progress_from(self, chunk: _Chunk, start: float) -> ProgressAndCancel:
        whole = self._progress

        def transcribed_to(seconds: float) -> None:
            within = min(start + seconds, chunk.duration)
            whole.transcribed_to(self._view.timeline.to_original(chunk.to_view(within)))

        return ProgressAndCancel(whole.report, whole.cancel_requested, whole.set_notice, transcribed_to)

    def _wait_before_retrying(self, chunk: _Chunk, error: TransientError, retry: int) -> None:
        seconds = error.wait_seconds(retry)
        self._progress.raise_if_cancelled()
        logger.warning(f"{self._which(chunk)}遇到暫時錯誤（{_why(error)}），{seconds:g} 秒後第 {retry} 次"
                       f"重試（最多 {get_settings().transient_error_retries} 次）: {error}")
        self._progress.report(error.retry_text(retry))
        self._progress.wait(seconds)

    def _send_once(self, audio: Path, progress: ProgressAndCancel) -> TranscriptionTaskResult:
        self._progress.raise_if_cancelled()
        try:
            result = self._provider.transcribe(audio, self._request, progress)
        except (TranscriptionCancelledError, TransientError, MaybeBilledError):
            raise
        except Exception as e:
            logger.error(f"轉錄過程發生錯誤: {e}")
            failure = describe(e)
            return TranscriptionTaskResult(
                success=False, text=failure.detail, error_code=failure.code)
        self._usage = _add_usage(self._usage, result)
        return result

    def _split(self, chunk: _Chunk, names: Tuple[str, str]) -> Optional[Tuple[_Chunk, _Chunk]]:
        point = _nearest_to_middle(chunk.silences or (), chunk.duration)
        if point is not None:
            halves = self._slice(chunk, names, point)
            if halves is not None:
                return halves
        halves = self._split_with_silero(chunk, names)
        if halves is not None:
            return halves
        logger.warning(f"{chunk.audio.name} 找不到靜音當切點，切在正中間")
        return self._slice(chunk, names, chunk.duration / 2)

    def _slice(self, chunk: _Chunk, names: Tuple[str, str],
               point: float) -> Optional[Tuple[_Chunk, _Chunk]]:
        audios = (self._temp_dir / f"{chunk.audio.stem}.chunk1.wav",
                  self._temp_dir / f"{chunk.audio.stem}.chunk2.wav")
        self._temp_files.extend(audios)
        if not (slice_audio(chunk.audio, audios[0], end=point)
                and slice_audio(chunk.audio, audios[1], start=point)):
            return None
        logger.info(f"分段轉錄: {chunk.audio.name} ({chunk.duration:.0f}s) 於 {point:.2f}s 切開")
        return chunk.split_at(point, names, audios, keep_silences=True)

    def _split_with_silero(self, chunk: _Chunk,
                           names: Tuple[str, str]) -> Optional[Tuple[_Chunk, _Chunk]]:
        # Silero（soundfile/libsndfile）讀不了 m4a 之類的壓縮格式，先轉成 wav
        wav = convert_to_wav(chunk.audio, self._temp_dir)
        if wav is None:
            logger.warning(f"無法把 {chunk.audio.name} 轉成 wav 給 Silero 找切點")
            return None
        if wav != chunk.audio:
            self._temp_files.append(wav)
        try:
            part1, part2, point = get_vad_service().split_audio_on_silence(
                audio_path=str(wav), output_dir=str(self._temp_dir))
        except Exception as e:
            logger.warning(f"Silero 找切點失敗: {e}")
            return None
        if not (part1 and part2 and point is not None):
            return None
        audios = (Path(part1), Path(part2))
        self._temp_files.extend(audios)
        persist_split(task_id=self._task_id, original_filename=self._original_filename,
                      part1_path=audios[0], part2_path=audios[1], split_point=point)
        logger.info(f"分段轉錄: {chunk.audio.name} ({chunk.duration:.0f}s) 由 Silero 於 {point:.2f}s 切開")
        return chunk.split_at(point, names, audios, keep_silences=False)

    def _merged(self) -> TranscriptionTaskResult:
        segments = [speaker_confidence.settled(segment)
                    for segment in _merge(self._transcribed, self._speaker_mappings())]
        if self._view.removed_silence:
            self._progress.report("還原時間中")
            logger.info("片段的時間還原回原音檔的時間軸")
        why = _why_no_segments(segments, self._transcribed)
        return self._result(success=True, text=why.text if why else "",
                            error_code=why.error_code if why else None,
                            segments=self._view.timeline.in_original_order(segments),
                            tail_loss_from=self._tail_loss_from())

    def _speaker_mappings(self) -> Optional[List[Dict[str, str]]]:
        pieces = [speaker_alignment.Piece(piece.chunk.audio, piece.chunk.start, piece.result.segments,
                                          duration=piece.chunk.duration)
                  for piece in self._transcribed]
        aligned = self._aligned(pieces)
        if self._converge_to is None:
            return aligned
        return self._converged(pieces, aligned, self._converge_to)

    def _aligned(self, pieces: Sequence[speaker_alignment.Piece]) -> Optional[List[Dict[str, str]]]:
        if not self._align_speakers or not speaker_alignment.needs_alignment(pieces):
            return None
        self._progress.report("對齊說話者中")
        try:
            readable = [replace(piece, audio=self._as_wav(piece.audio)) for piece in pieces]
            return speaker_alignment.align(readable, self._open_embedder,
                                           check=self._progress.raise_if_cancelled,
                                           report=self._progress.report)
        except TranscriptionCancelledError:
            raise
        except Exception as e:
            self._embedder_unusable = True
            logger.warning(f"說話者嵌入用不了，各段的說話者編號沒有對齊，後面的段改用新的編號: "
                           f"{type(e).__name__}: {e}", exc_info=True)
            self._progress.report("說話者對齊失敗")
            return speaker_alignment.separate(pieces)

    def _converged(self, pieces: Sequence[speaker_alignment.Piece],
                   aligned: Optional[List[Dict[str, str]]], count: int) -> Optional[List[Dict[str, str]]]:
        mappings: List[Dict[str, str]] = []
        for index, piece in enumerate(pieces):
            own: Mapping[str, str] = aligned[index] if aligned else {}
            mapping: Dict[str, str] = {}
            for segment in piece.segments:
                label = segment.get("speaker")
                if label is not None:
                    mapping[label] = own[label] if label in own else label
            mappings.append(mapping)
        if len({name for mapping in mappings for name in mapping.values()}) <= count:
            return aligned
        if self._embedder_unusable:
            self._not_converged("對齊時已經失敗過")
            return aligned
        self._progress.report("收斂說話者中")
        try:
            readable = [replace(piece, audio=self._as_wav(piece.audio),
                                segments=[_renamed(segment, mapping) for segment in piece.segments])
                        for piece, mapping in zip(pieces, mappings, strict=True)]
            merged = speaker_alignment.converge(readable, count, self._open_embedder,
                                                check=self._progress.raise_if_cancelled,
                                                report=self._progress.report)
        except TranscriptionCancelledError:
            raise
        except Exception as e:
            self._not_converged(f"{type(e).__name__}: {e}", exc_info=True)
            return aligned
        return [{label: merged.get(name, name) for label, name in mapping.items()} for mapping in mappings]

    def _not_converged(self, why: str, *, exc_info: bool = False) -> None:
        logger.warning(f"說話者嵌入用不了，說話者沒有照所選人數收斂: {why}", exc_info=exc_info)
        self._progress.report("說話者收斂失敗")

    def _open_embedder(self, report: speaker_alignment.Report) -> speaker_alignment.SpeakerEmbedder:
        if self._embedder is None:
            self._embedder = speaker_alignment.open_embedder(report)
        return self._embedder

    def _as_wav(self, audio: Path) -> Path:
        if audio in self._wavs:
            return self._wavs[audio]
        wav = convert_to_wav(audio, self._temp_dir)
        if wav is None:
            raise RuntimeError(f"無法把 {audio.name} 轉成 wav 取說話者嵌入")
        if wav != audio:
            self._temp_files.append(wav)
        self._wavs[audio] = wav
        return wav

    def _tail_loss_from(self) -> Optional[float]:
        starts = [self._tail_loss_in(piece.chunk, piece.result.segments, piece.result.covered_until,
                                     piece.result.truncated)
                  for piece in self._transcribed]
        return min((start for start in starts if start is not None), default=None)

    def _tail_loss_in(self, chunk: _Chunk, segments: Sequence[Mapping[str, Any]],
                      covered_until: Optional[float], truncated: bool) -> Optional[float]:
        timeline = self._view.timeline
        start, end = self._original_span(chunk)
        covered = (None if covered_until is None
                   else timeline.to_original(chunk.to_view(covered_until), end=True))
        return tail_loss.tail_loss_from(
            timeline.restore([_placed(segment, chunk) for segment in segments]),
            start=start, end=end, silences=self._view.silences, covered_until=covered,
            truncated=truncated)

    def _failed_result(self, failure: Failure) -> TranscriptionTaskResult:
        return self._result(success=False, text=failure.detail, error_code=failure.code)

    def _result(self, *, success: bool, text: str, error_code: Optional[ErrorCode] = None,
                segments: Sequence[Dict[str, Any]] = (),
                tail_loss_from: Optional[float] = None) -> TranscriptionTaskResult:
        usage = self._usage or TranscriptionTaskResult(success=False)
        return TranscriptionTaskResult(
            success=success,
            text=text,
            error_code=error_code,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            total_tokens=usage.total_tokens,
            service_tier_used=usage.service_tier_used,
            model_versions=usage.model_versions,
            segments=list(segments),
            tail_loss_from=tail_loss_from,
        )


def _why(error: TransientError) -> str:
    return error.reason or str(error)


def _clock(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def _nearest_to_middle(silences: Sequence[float], duration: float) -> Optional[float]:
    candidates = [b for b in silences if EDGE_SECONDS < b < duration - EDGE_SECONDS]
    if not candidates:
        return None
    return min(candidates, key=lambda b: abs(b - duration / 2))


def _merge(transcribed: Sequence[_TranscribedChunk],
           speakers: Optional[Sequence[Mapping[str, str]]] = None) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []
    for index, piece in enumerate(transcribed):
        mapping = speakers[index] if speakers is not None else {}
        for segment in piece.result.segments:
            merged.append(_renamed(_placed(segment, piece.chunk), mapping))
    return merged


def _renamed(segment: Mapping[str, Any], mapping: Mapping[str, str]) -> Dict[str, Any]:
    renamed = dict(segment)
    speaker = renamed.get("speaker")
    if speaker is not None and speaker in mapping:
        renamed["speaker"] = mapping[speaker]
    probs = speaker_confidence.renamed(segment, mapping)
    if probs is not None:
        renamed[speaker_confidence.PROBS] = probs
    return renamed


def _placed(segment: Mapping[str, Any], chunk: _Chunk) -> Dict[str, Any]:
    placed = _shifted(segment, chunk)
    if segment.get("words"):
        placed["words"] = [_shifted(word, chunk) for word in segment["words"]]
    if chunk.key_prefix:
        placed["seg_key"] = f"{chunk.key_prefix}.{segment.get('seg_key', '')}"
    return placed


def _shifted(span: Mapping[str, Any], chunk: _Chunk) -> Dict[str, Any]:
    shifted = dict(span)
    for key in ("start", "end"):
        if shifted.get(key) is not None:
            shifted[key] = chunk.to_view(shifted[key])
    return shifted


def _why_no_segments(segments: Sequence[Mapping[str, Any]],
                     transcribed: Sequence[_TranscribedChunk]) -> Optional[TranscriptionTaskResult]:
    if segments:
        return None
    return next((piece.result for piece in transcribed if piece.result.text), None)


def _add_usage(
    usage: Optional[TranscriptionTaskResult], part: TranscriptionTaskResult
) -> TranscriptionTaskResult:
    if usage is None:
        usage = TranscriptionTaskResult(success=False, service_tier_used=part.service_tier_used)
    return TranscriptionTaskResult(
        success=False,
        input_tokens=usage.input_tokens + part.input_tokens,
        output_tokens=usage.output_tokens + part.output_tokens,
        total_tokens=usage.total_tokens + part.total_tokens,
        service_tier_used=(usage.service_tier_used
                           if usage.service_tier_used == part.service_tier_used else "standard"),
        model_versions=list(dict.fromkeys([*usage.model_versions, *part.model_versions])),
    )
