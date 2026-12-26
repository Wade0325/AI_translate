"""只用 CI 與免安裝版的 ffmpeg（BtbN 的 LGPL build）有的編碼器。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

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
    # MPEG-1 的系統串流：MP2 要 32 kHz 以上
    ".mpg": ("-c:v", "mpeg1video", "-c:a", "mp2", "-ar", "44100"),
    ".mpeg": ("-c:v", "mpeg1video", "-c:a", "mp2", "-ar", "44100"),
}

AUDIO_CODECS: Dict[str, str] = {
    ".mp3": "libmp3lame", ".wav": "pcm_s16le", ".m4a": "aac", ".flac": "flac"}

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
    tags: Optional[Mapping[str, str]] = None,
) -> Path:
    duration = audio_starts_at + voiced[-1][1]
    cmd = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"color=c=black:s=64x64:r=25:d={duration}"]
    if with_audio:
        audio = path.with_name(f"{path.stem}_source.wav")
        audio.write_bytes(synthetic_audio("WAV", voiced))
        cmd += ["-itsoffset", str(audio_starts_at), "-i", str(audio), "-map", "0:v", "-map", "1:a"]
    cmd += [*_tag_arguments(tags or {}), *CODECS[path.suffix.lower()], str(path)]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    if with_audio:
        audio.unlink()
    return path


def tagged_audio(path: Path, tags: Mapping[str, str]) -> Path:
    source = path.with_name(f"{path.stem}_source.wav")
    source.write_bytes(synthetic_audio("WAV", VOICED))
    subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
         *_tag_arguments(tags), "-c:a", AUDIO_CODECS[path.suffix.lower()], str(path)],
        check=True, capture_output=True, timeout=60)
    source.unlink()
    return path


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
