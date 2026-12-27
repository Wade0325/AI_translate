from __future__ import annotations

import os
import shutil
import time
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.core.config import get_settings
from app.utils.logger import setup_logger
from app.utils.paths import UnsafeUploadFilenameError, is_within, resolve_upload_path

logger = setup_logger(__name__)


def store_path() -> Path:
    return get_settings().audio_store_path


def enabled() -> bool:
    return get_settings().retain_audio


def retain(source: Path, task_uuid) -> Optional[str]:
    """未啟用或失敗時回傳 None。
    開著卻回 None 時，來源檔還在原處：呼叫端不能把它當成可以刪的副本。
    保留成功時來源也可能還在（搬不動、改用複製），由呼叫端刪。
    """
    settings = get_settings()
    if not enabled():
        return None
    try:
        source = Path(source)
        if not source.exists():
            logger.warning(f"音檔保留失敗：來源不存在 {source}")
            return None
        dest_dir = store_path()
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{task_uuid}{source.suffix.lower()}"
        if source.resolve() == dest.resolve():
            return dest.name
        in_store = source.resolve().parent == dest_dir.resolve()
        if not in_store and not is_within(source, settings.temp_uploads_path):
            logger.warning(f"音檔保留略過：來源不在 temp_uploads 內，不搬移 {source}")
            return None
        _move_or_copy(source, dest)
        logger.info(f"已保留原始音檔: {dest.name}")
        return dest.name
    except Exception as e:
        logger.warning(f"音檔保留失敗 ({source}): {e}")
        return None


def _move_or_copy(source: Path, dest: Path) -> None:
    try:
        os.replace(source, dest)
    except OSError:  # 在另一個磁碟，或在 Windows 上正被別的程式開著
        try:
            shutil.copy2(source, dest)
        except BaseException:
            if source.exists():  # 不見了，就是另一個「恢復」剛搬走，dest 是它保留好的
                dest.unlink(missing_ok=True)
            raise


def resolve(filename: Optional[str]) -> Optional[Path]:
    if not filename:
        return None
    name = Path(filename).name
    if name != filename:
        logger.warning(f"拒絕可疑的音檔名: {filename}")
        return None
    path = store_path() / name
    return path if path.exists() else None


def restart_retention(filename: Optional[str]) -> bool:
    try:
        path = resolve(filename)
        if path is None:
            return False
        os.utime(path)  # 不用 Path.touch：檔案剛好被刪掉時它會建出一個空檔
        return True
    except FileNotFoundError:
        return False
    except Exception as e:
        logger.warning(f"保留音檔的保留天數沒能重新起算 ({filename}): {e}")
        return False


def delete(filename: Optional[str]) -> bool:
    path = resolve(filename)
    if path is None:
        return False
    try:
        path.unlink()
        return True
    except OSError as e:
        logger.warning(f"刪除保留音檔失敗 ({path}): {e}")
        return False


def discard_upload(filename: str, base_dir: Optional[Path] = None) -> None:
    try:
        path = resolve_upload_path(filename, base_dir)
        if path.is_file():
            path.unlink()
            logger.info(f"已刪除被拒絕的請求的上傳檔: {path.name}")
    except UnsafeUploadFilenameError:
        return
    except OSError as e:
        logger.warning(f"刪除上傳檔失敗 ({filename}): {e}")


def _derived_from(audio_name: str, name: str) -> bool:
    """轉錄時寫出的檔案，檔名都是音檔的主檔名（上傳檔是隨機的，保留音檔是任務 id）再接 ``_`` 或 ``.``。"""
    stem = Path(audio_name).stem
    return name != audio_name and name.startswith((f"{stem}_", f"{stem}."))


def temporary_files() -> list[str]:
    return [path.name for path in _files_in(get_settings().temp_uploads_path)]


def delete_temporary_files(audio_name: str, *, keep_upload: bool = False) -> None:
    for path in _files_in(get_settings().temp_uploads_path):
        if _derived_from(audio_name, path.name) or (path.name == audio_name and not keep_upload):
            _delete_temporary(path)
    # 本機轉錄時，單聲道的副本寫在音檔旁邊。只認 ``_``，才不會刪到保留音檔本身
    for path in store_path().glob(f"{Path(audio_name).stem}_*"):
        _delete_temporary(path)


def _delete_temporary(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
        logger.info(f"已刪除暫存音檔: {path.name}")
    except OSError as e:
        logger.warning(f"暫存音檔刪不掉，留給下次啟動 ({path.name}): {e}")


@dataclass(frozen=True)
class Usage:
    file_count: int
    total_bytes: int


@dataclass(frozen=True)
class Deleted:
    deleted: int
    failed: int


def _files_in(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return [path for path in directory.iterdir() if path.is_file()]


def _stored_files() -> list[Path]:
    return _files_in(store_path())


def usage() -> Usage:
    count = total = 0
    for path in _stored_files():
        try:
            total += path.stat().st_size
        except OSError:
            continue
        count += 1
    return Usage(file_count=count, total_bytes=total)


def delete_all() -> Deleted:
    deleted = failed = 0
    for path in _stored_files():
        try:
            path.unlink()
            deleted += 1
        except OSError as e:
            failed += 1
            logger.warning(f"刪除保留音檔失敗 ({path.name}): {e}")
    logger.info(f"使用者刪除全部保留音檔：刪掉 {deleted} 個，{failed} 個刪不掉")
    return Deleted(deleted=deleted, failed=failed)


def purge_expired() -> int:
    settings = get_settings()
    directory = store_path()
    if not directory.is_dir() or settings.audio_retention_days <= 0:
        return 0
    cutoff = time.time() - settings.audio_retention_days * 86400
    removed = 0
    for path in directory.iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError as e:
            logger.warning(f"清理過期音檔失敗 ({path}): {e}")
    if removed:
        logger.info(f"已清理 {removed} 個超過 {settings.audio_retention_days} 天的音檔")
    return removed


def purge_unused_uploads(in_use: Collection[str]) -> None:
    """只能在沒有任何轉錄在跑的時候用。"""
    for path in _files_in(get_settings().temp_uploads_path):
        if path.name not in in_use:
            _delete_temporary(path)


def purge_stale_uploads(in_use: Collection[str] = ()) -> int:
    settings = get_settings()
    hours = settings.temp_uploads_max_age_hours
    if hours <= 0:
        return 0
    cutoff = time.time() - hours * 3600
    removed = 0
    for path in _files_in(settings.temp_uploads_path):
        used = path.name in in_use or any(_derived_from(audio_name, path.name) for audio_name in in_use)
        try:
            if not used and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError as e:
            logger.warning(f"清理暫存上傳檔失敗 ({path}): {e}")
    if removed:
        logger.info(f"已清理暫存區裡 {removed} 個超過 {hours} 小時的上傳檔")
    return removed
