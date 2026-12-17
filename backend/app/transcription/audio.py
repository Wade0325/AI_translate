"""轉錄流程用的音訊處理：轉成去靜音與分段轉錄用的 WAV、切出分段轉錄的各段（#399）。"""

import subprocess
from pathlib import Path
from typing import Optional

from app.utils.audio import FFMPEG_ERRORS_ONLY
from app.utils.binaries import ffmpeg_bin
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


def slice_audio(
    file_path: Path,
    output_path: Path,
    start: float = 0.0,
    end: Optional[float] = None,
) -> bool:
    """使用 ffmpeg 切出 [start, end) 區間並輸出為 WAV。

    重新編碼為 PCM 以取得取樣點級精度（stream copy 只能切在封包邊界），
    end=None 表示切到檔尾。
    """
    cmd = [ffmpeg_bin(), *FFMPEG_ERRORS_ONLY, "-y", "-i", str(file_path), "-ss", f"{start:.3f}"]
    if end is not None:
        cmd += ["-t", f"{end - start:.3f}"]
    cmd.append(str(output_path))
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        if result.returncode != 0:
            logger.error(
                f"ffmpeg 切割失敗 ({file_path.name}): {result.stderr.strip()[-200:]}")
            return False
        return True
    except FileNotFoundError:
        logger.error("ffmpeg 未安裝或不在 PATH 中")
        return False
    except subprocess.TimeoutExpired:
        logger.error(f"ffmpeg 切割逾時 ({file_path.name})")
        return False
    except Exception as e:
        logger.error(f"音訊切割時發生未知錯誤 ({file_path.name}): {e}")
        return False


def convert_to_wav(file_path: Path, output_dir: Path) -> Optional[Path]:
    """
    使用 ffmpeg 將音訊檔案轉換為 WAV 格式。
    如果檔案已是 wav 格式則直接回傳原始路徑。
    """
    if file_path.suffix.lower() == ".wav":
        return file_path

    output_path = output_dir / f"{file_path.stem}_converted.wav"
    try:
        result = subprocess.run(
            [
                ffmpeg_bin(), *FFMPEG_ERRORS_ONLY, "-y",
                "-i", str(file_path),
                "-ar", "16000",
                "-ac", "1",
                str(output_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        if result.returncode != 0:
            logger.error(f"ffmpeg 轉換失敗 ({file_path.name}): {result.stderr.strip()}")
            return None

        logger.info(f"音訊已轉換為 WAV: {file_path.name} -> {output_path.name}")
        return output_path

    except FileNotFoundError:
        logger.error("ffmpeg 未安裝或不在 PATH 中")
        return None
    except subprocess.TimeoutExpired:
        logger.error(f"ffmpeg 轉換逾時 ({file_path.name})")
        return None
    except Exception as e:
        logger.error(f"音訊轉換時發生未知錯誤 ({file_path.name}): {e}")
        return None
