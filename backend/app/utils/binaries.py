from pathlib import Path

from app.core.config import get_settings


def _resolve(name: str) -> str:
    ffmpeg_dir = get_settings().ffmpeg_dir
    if not ffmpeg_dir:
        return name
    base = Path(ffmpeg_dir) / name
    exe = base.with_suffix(".exe")
    return str(exe if exe.exists() else base)


def ffmpeg_bin() -> str:
    return _resolve("ffmpeg")


def ffprobe_bin() -> str:
    return _resolve("ffprobe")
