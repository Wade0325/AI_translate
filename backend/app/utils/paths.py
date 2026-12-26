import re
from pathlib import Path
from typing import Iterable

from app.core.config import get_settings
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")

UNSAFE_UPLOAD_FILENAME_MESSAGE = "檔案名稱不合法（不可包含路徑），請重新上傳檔案後再試。"
MISSING_UPLOAD_MESSAGE = "找不到上傳的檔案，請重新上傳檔案後再試。"


class UnsafeUploadFilenameError(ValueError):
    def __init__(self, filename):
        self.filename = filename
        super().__init__(UNSAFE_UPLOAD_FILENAME_MESSAGE)


class MissingUploadError(ValueError):
    def __init__(self, filename):
        self.filename = filename
        super().__init__(MISSING_UPLOAD_MESSAGE)


def is_within(path, root) -> bool:
    try:
        return Path(root).resolve() in Path(path).resolve().parents
    except (OSError, ValueError):
        return False


def is_temp_upload(path) -> bool:
    return is_within(path, get_settings().temp_uploads_path)


def delete_temp_files(paths: Iterable[Path]) -> None:
    for path in dict.fromkeys(paths):
        try:
            if not path.exists():
                continue
            if is_temp_upload(path):
                path.unlink()
                logger.info(f"已清理暫存檔案: {path.name}")
            else:
                logger.warning(f"已跳過清理不在 temp_uploads 目錄中的檔案: {path}")
        except Exception as e:
            logger.warning(f"清理本機檔案 {path} 失敗: {e}")


def resolve_upload_path(filename, base_dir=None) -> Path:
    """``base / name`` 遇到絕對路徑會丟掉 base，所以不能直接拼接；再以 resolve() 確認結果就在 temp_uploads 底下，
    擋掉符號連結與 Windows 路徑正規化（如結尾的 ``.``）的漏網之魚。
    """
    base = Path(base_dir) if base_dir is not None else get_settings().temp_uploads_path
    if (not isinstance(filename, str)
            or filename in ("", ".", "..")
            or "/" in filename
            or "\\" in filename
            or "\x00" in filename
            or _DRIVE_PREFIX.match(filename)):
        raise UnsafeUploadFilenameError(filename)

    try:
        root = base.resolve()
        resolved = (root / filename).resolve()
    except (OSError, ValueError) as e:
        raise UnsafeUploadFilenameError(filename) from e
    if resolved.parent != root:
        raise UnsafeUploadFilenameError(filename)
    return base / filename


def existing_upload_path(filename, base_dir=None) -> Path:
    path = resolve_upload_path(filename, base_dir)
    if not path.is_file():
        raise MissingUploadError(filename)
    return path
