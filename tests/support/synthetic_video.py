"""只用 CI 與免安裝版的 ffmpeg（BtbN 的 LGPL build）有的編碼器。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import soundfile as sf

from app.utils.binaries import ffmpeg_bin, ffprobe_bin
from tests.support.synthetic_audio import VOICED, synthetic_audio

CODECS: Dict[str, Tuple[str, ...]] = {
    ".mp4": ("-c:v", "mpeg4", "-c:a", "aac"),
    ".m4v": ("-c:v", "mpeg4", "-c:a", "aac"),
    ".mov": ("-c:v", "mpeg4", "-c:a", "aac"),
    ".mkv": ("-c:v", "mpeg4", "-c:a", "aac"),
    ".webm": ("-c:v", "libvpx", "-c:a", "libopus"),
    ".avi": ("-c:v", "mpeg4", "-c:a", "pcm_s16le"),
    ".wmv": ("-c:v", "wmv2", "-c:a", "wmav2"),
    ".3gp": ("-c:v", "mpeg4", "-c:a", "aac"),
    ".3gpp": ("-c:v", "mpeg4", "-c:a", "aac", "-f", "3gp"),
    # MPEG-1 的系統串流：MP2 要 32 kHz 以上
    ".mpg": ("-c:v", "mpeg1video", "-c:a", "mp2", "-ar", "44100"),
    ".mpeg": ("-c:v", "mpeg1video", "-c:a", "mp2", "-ar", "44100"),
}

AUDIO_CODECS: Dict[str, Tuple[str, ...]] = {
    ".mp3": ("-c:a", "libmp3lame"),
    ".wav": ("-c:a", "pcm_s16le"),
    ".m4a": ("-c:a", "aac"),
    ".flac": ("-c:a", "flac"),
    ".aac": ("-c:a", "aac", "-ar", "48000", "-ac", "2", "-write_id3v2", "1"),
    ".amr": ("-c:a", "libopencore_amrnb", "-ar", "8000", "-dtx", "1"),
    ".3ga": ("-c:a", "libopencore_amrnb", "-ar", "8000", "-dtx", "1", "-f", "3gp"),
    ".ogg": ("-c:a", "libvorbis"),
    ".oga": ("-c:a", "libopus"),
    ".opus": ("-c:a", "libopus"),
    ".qta": ("-c:a", "aac", "-f", "mov"),
}

TAG_OPTIONS: Dict[str, Tuple[str, str]] = {
    "com.apple.quicktime.creationdate": ("-movflags", "use_metadata_tags"),
    "origination_date": ("-write_bext", "1"),
    "TIME": ("-id3v2_version", "3"),
}
"""ffmpeg 要多給選項才寫得進檔案的標籤：Apple 的中繼資料、WAV 的 bext、只有 ID3v2.3 有的 TIME。"""


def _tag_arguments(tags: Mapping[str, str]) -> List[str]:
    arguments = [part for name, value in tags.items() for part in ("-metadata", f"{name}={value}")]
    for name in TAG_OPTIONS.keys() & tags.keys():
        arguments += TAG_OPTIONS[name]
    return arguments


def synthetic_video(
    path: Path,
    voiced: Sequence[Tuple[float, float]] = VOICED,
    *,
    audio_starts_at: float = 0.0,
    with_audio: bool = True,
    audio_codec: Optional[str] = None,
    tags: Optional[Mapping[str, str]] = None,
) -> Path:
    duration = audio_starts_at + voiced[-1][1]
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"color=c=black:s=64x64:r=25:d={duration}"]
    if with_audio:
        audio = path.with_name(f"{path.stem}_source.wav")
        audio.write_bytes(synthetic_audio("WAV", voiced))
        cmd += ["-itsoffset", str(audio_starts_at), "-i", str(audio), "-map", "0:v", "-map", "1:a"]
    cmd += [*_tag_arguments(tags or {}), *CODECS[path.suffix.lower()]]
    if audio_codec:
        cmd += ["-c:a", audio_codec]
    cmd.append(str(path))
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    if with_audio:
        audio.unlink()
    return path


def tagged_audio(
    path: Path, tags: Optional[Mapping[str, str]] = None, voiced: Sequence[Tuple[float, float]] = VOICED,
) -> Path:
    if path.suffix.lower() == ".awb":
        return _amr_wb(path, voiced[-1][1])
    source = path.with_name(f"{path.stem}_source.wav")
    source.write_bytes(synthetic_audio("WAV", voiced))
    subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
         *_tag_arguments(tags or {}), *AUDIO_CODECS[path.suffix.lower()], str(path)],
        check=True, capture_output=True, timeout=60)
    source.unlink()
    return path


def _amr_wb(path: Path, seconds: float) -> Path:
    """CI 的 ffmpeg 沒有 AMR-WB 的編碼器：照 RFC 4867 寫檔頭與每 20 毫秒一格的空語音框，只有長度是真的。"""
    path.write_bytes(b"#!AMR-WB\n" + (b"\x04" + bytes(17)) * round(seconds * 50))
    return path


def with_a_track_before(recording: Path, voiced: Sequence[Tuple[float, float]]) -> Path:
    extra = tagged_audio(recording.with_name("extra.m4a"), voiced=voiced)
    both = recording.with_name(f"both{recording.suffix}")
    subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(extra), "-i", str(recording),
         "-map", "1:v?", "-map", "0:a", "-map", "1:a", "-c", "copy", "-f", "mov", str(both)],
        check=True, capture_output=True, timeout=60)
    return both


def undecodable_first_track(recording: Path) -> Path:
    """把第一條 AAC 音軌的標記改成 iPhone 空間音訊的 APAC，ffmpeg 沒有它的解碼器。"""
    content = recording.read_bytes()
    codec = content.index(b"mp4a", content.index(b"moov"))
    config = content.index(b"esds", codec)
    recording.write_bytes(
        content[:codec] + b"apac" + content[codec + 4:config] + b"dapa" + content[config + 4:])
    return recording


def first_sound_and_length(path: Path) -> Tuple[float, float]:
    samples, rate = sf.read(path, always_2d=True)
    return float(np.flatnonzero(np.abs(samples).max(axis=1) > 0.05)[0] / rate), len(samples) / rate


def stream_types(path: Path) -> List[str]:
    result = subprocess.run(
        [ffprobe_bin(), "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", str(path)],
        check=True, capture_output=True, text=True, timeout=30)
    return [stream["codec_type"] for stream in json.loads(result.stdout)["streams"]]


def audio_with_cover(path: Path, voiced: Sequence[Tuple[float, float]] = VOICED) -> Path:
    audio = path.with_name(f"{path.stem}_source.wav")
    audio.write_bytes(synthetic_audio("WAV", voiced))
    cover = path.with_name(f"{path.stem}_cover.png")
    subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "color=c=red:s=64x64", "-frames:v", "1", str(cover)],
        check=True, capture_output=True, timeout=60)
    codec = "libmp3lame" if path.suffix.lower() == ".mp3" else "aac"
    subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(audio), "-i", str(cover),
         "-map", "0:a", "-map", "1:v", "-c:a", codec, "-c:v", "mjpeg",
         "-disposition:v:0", "attached_pic", str(path)],
        check=True, capture_output=True, timeout=60)
    audio.unlink()
    cover.unlink()
    return path
