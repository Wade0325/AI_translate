from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from app.transcription.silence_removal.intervals import SpeechIntervalRequest, extract_speech_intervals
from app.transcription.audio import convert_to_wav
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


@dataclass
class SilenceRemovalResult:
    success: bool
    speech_only_path: Optional[Path] = None
    segments: List[dict] = field(default_factory=list)
    speech_ratio: float = 1.0
    speech_duration: float = 0.0
    cleanup_files: List[Path] = field(default_factory=list)


def remove_silence(
    audio_path: Path,
    temp_dir: Path,
    *,
    write_speech_only: bool = True,
) -> SilenceRemovalResult:
    cleanup_files: List[Path] = []

    try:
        wav_path = convert_to_wav(audio_path, temp_dir)
    except Exception as e:
        logger.warning(f"去靜音：轉 wav 失敗 ({audio_path.name}): {e}")
        return SilenceRemovalResult(success=False, cleanup_files=cleanup_files)

    if wav_path is None:
        logger.warning(f"去靜音：無法轉換 {audio_path.name} 為 WAV")
        return SilenceRemovalResult(success=False, cleanup_files=cleanup_files)

    if wav_path != audio_path:
        cleanup_files.append(wav_path)

    try:
        request = SpeechIntervalRequest(
            audio_path=str(wav_path),
            output_dir=str(temp_dir),
            write_speech_only=write_speech_only,
        )
        extraction = extract_speech_intervals(request)
    except Exception as e:
        logger.warning(f"去靜音：找有聲段失敗 ({audio_path.name}): {e}")
        return SilenceRemovalResult(success=False, cleanup_files=cleanup_files)

    speech_path = Path(extraction.speech_only_path) if extraction.speech_only_path else None
    if speech_path is not None:
        cleanup_files.append(speech_path)

    if not extraction.success or (write_speech_only and speech_path is None):
        logger.warning(f"去靜音失敗 ({audio_path.name})")
        return SilenceRemovalResult(success=False, cleanup_files=cleanup_files)

    segments = [
        {"start": seg.start, "end": seg.end}
        for seg in extraction.segments
    ]

    return SilenceRemovalResult(
        success=True,
        speech_only_path=speech_path,
        segments=segments,
        speech_ratio=extraction.speech_ratio,
        speech_duration=extraction.total_speech_duration,
        cleanup_files=cleanup_files,
    )
