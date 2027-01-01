import subprocess
import json
import mimetypes
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from app.utils.binaries import ffmpeg_bin, ffprobe_bin
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

AUDIO_MIME_MAP = {
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".webm": "audio/webm",
    ".aac": "audio/aac",
    ".wma": "audio/x-ms-wma",
}


def get_audio_duration(file_path: Path) -> Optional[float]:
    try:
        result = subprocess.run(
            [
                ffprobe_bin(),
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if result.returncode != 0:
            logger.error(f"ffprobe 執行失敗 ({file_path.name}): {result.stderr.strip()}")
            return None

        info = json.loads(result.stdout)
        duration = float(info["format"]["duration"])
        return duration

    except FileNotFoundError:
        logger.error("ffprobe 未安裝或不在 PATH 中")
        return None
    except (KeyError, json.JSONDecodeError, ValueError) as e:
        logger.error(f"無法解析 ffprobe 輸出 ({file_path.name}): {e}")
        return None
    except subprocess.TimeoutExpired:
        logger.error(f"ffprobe 執行逾時 ({file_path.name})")
        return None
    except Exception as e:
        logger.error(f"取得音訊時長時發生未知錯誤 ({file_path.name}): {e}")
        return None


def get_mime_type(file_path: Path) -> Optional[str]:
    suffix = file_path.suffix.lower()
    mime = AUDIO_MIME_MAP.get(suffix)
    if mime:
        return mime
    mime, _ = mimetypes.guess_type(str(file_path))
    return mime


FFMPEG_ERRORS_ONLY = ("-hide_banner", "-loglevel", "error")
"""ffmpeg 的 stderr 預設還會列出音檔的標籤（標題、作者等，常有人名或地點），日誌檔不能有這些（#231 Q5、#234）。
每個呼叫 ffmpeg 的地方都要加。
"""


EXTRACTED_AUDIO_SUFFIX = ".flac"

EXTRACT_TIMEOUT_SECONDS = 1800


class AudioExtraction(Enum):
    EXTRACTED = "extracted"
    NO_AUDIO = "no_audio"
    FAILED = "failed"


def has_video(path: Path) -> bool:
    """MP3、M4A 常附專輯封面，那是 ffprobe 標成 attached_pic 的一張圖，不是影片。"""
    out = _run(
        [ffprobe_bin(), "-v", "error", "-select_streams", "v",
         "-show_entries", "stream=index:stream_disposition=attached_pic", "-of", "json", str(path)],
        path, "ffprobe 檢查影像", timeout=60)
    if out is None:
        return False
    try:
        streams = json.loads(out).get("streams", [])
    except json.JSONDecodeError:
        return False
    return any(not stream.get("disposition", {}).get("attached_pic") for stream in streams)


def read_tags(path: Path, names: Sequence[str]) -> Tuple[str, Dict[str, List[str]]]:
    """ffprobe 照內容認出的格式（例如 ``mp3``、``ogg``），和它的標籤。

    同一個標籤可以寫好幾次：WAV 的 ffprobe 每個值各一行（FFmpeg 7 以前只給最後一個），MOV 與 FLAC 的用「;」
    接成一行。FLAC 的標籤名稱不分大小寫。OGG 的標籤在音軌上，不在檔案上。

    標籤常有人名、地點：ffprobe 只輸出指定的（ADR 0005）。
    """
    wanted = ",".join(names)
    out = _run(
        [ffprobe_bin(), "-v", "quiet",
         "-show_entries", f"stream_tags={wanted}:format=format_name:format_tags={wanted}",
         "-of", "default=noprint_wrappers=1", str(path)],
        path, "ffprobe 讀取標籤", timeout=60)
    on_tracks, _, rest = (out or "").partition("format_name=")
    format_name, _, on_file = rest.partition("\n")
    values: Dict[str, List[str]] = {name: [] for name in names}
    for line in (on_tracks if format_name == "ogg" else on_file).splitlines():
        name, _, value = line.removeprefix("TAG:").partition("=")
        if name.lower() in values:
            values[name.lower()] += value.split(";")
    return format_name, values


def extract_audio(source: Path, output: Path) -> AudioExtraction:
    """- 用第一條解得了碼的音軌：iPhone 的空間音訊（APAC）ffmpeg 解不了，同一個檔案裡另有一條立體聲。
    - 不帶原檔的標籤與章節（``-map_metadata -1``）：手機常把地點、標題寫在標籤裡。
    - 音訊的時間和原檔一致（``aresample=async=1:first_pts=0``）：音軌比畫面晚開始時，前面補靜音；
      中間缺的地方也補靜音。不這樣做的話音訊會整段往前移，字幕疊回影片時就對不上。
    """
    tracks = _run(
        [ffprobe_bin(), "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
         "-of", "csv=p=0", str(source)],
        source, "ffprobe 讀取音軌", timeout=60)
    if tracks is None:
        return AudioExtraction.FAILED
    if not tracks.strip():
        logger.info(f"檔案沒有音軌: {source.name}")
        return AudioExtraction.NO_AUDIO

    for track in tracks.split():
        extracted = _run(
            [ffmpeg_bin(), *FFMPEG_ERRORS_ONLY, "-y", "-i", str(source),
             "-map", f"0:{track}", "-map_metadata", "-1", "-map_chapters", "-1",
             "-af", "aresample=async=1:first_pts=0", "-sample_fmt", "s16", "-c:a", "flac",
             str(output)],
            source, f"ffmpeg 抽出第 {track} 軌的音訊", timeout=EXTRACT_TIMEOUT_SECONDS)
        # 只有檔頭的錄音，ffmpeg 也回報成功
        if extracted is not None and get_audio_duration(output):
            logger.info(f"已抽出第 {track} 軌的音訊: {source.name} -> {output.name}")
            return AudioExtraction.EXTRACTED
    output.unlink(missing_ok=True)
    return AudioExtraction.FAILED


def _run(cmd: list, source: Path, step: str, *, timeout: float) -> Optional[str]:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError:
        logger.error(f"{step}失敗：找不到 {cmd[0]}")
        return None
    except subprocess.TimeoutExpired:
        logger.error(f"{step}逾時（{timeout} 秒）: {source.name}")
        return None
    except Exception as e:
        logger.error(f"{step}時發生未知錯誤 ({source.name}): {e}")
        return None
    if result.returncode != 0:
        logger.error(f"{step}失敗 ({source.name}): {result.stderr.strip()[-500:]}")
        return None
    return result.stdout
