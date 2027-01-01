from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Set, Tuple

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database.models import AudioMarkedForDeletion, MeetingFile, TranscriptionLog
from app.database.session import without_db_details
from app.services import audio_store
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


def mark_for_deletion(db: Session, filenames: Iterable[str]) -> None:
    """和刪掉紀錄、或清空它的 ``audio_filename`` 在同一個交易裡，commit 之後再叫 :func:`delete_marked`。"""
    for name in filenames:
        db.merge(AudioMarkedForDeletion(audio_filename=name))


def delete_marked(db: Session) -> None:
    try:
        names = _marked(db)
        for name in names:
            audio_store.delete(name)
        gone = [name for name in names if audio_store.resolve(name) is None]
        db.execute(delete(AudioMarkedForDeletion).where(AudioMarkedForDeletion.audio_filename.in_(gone)))
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning(f"清理已刪掉紀錄的保留音檔失敗，下次再試: {without_db_details(e)}")


def usage(db: Session) -> Tuple[audio_store.Usage, audio_store.Usage]:
    """不是會議的，和會議的。"""
    return audio_store.usage(_meeting_tasks(db))


def delete_all(db: Session) -> audio_store.Deleted:
    return audio_store.delete_all(_meeting_tasks(db))


def purge_expired(db: Session) -> None:
    audio_store.purge_expired(_meeting_tasks(db))


def _marked(db: Session) -> Sequence[str]:
    marked = AudioMarkedForDeletion.audio_filename
    in_use = select(TranscriptionLog.audio_filename).where(TranscriptionLog.audio_filename.is_not(None))
    return db.scalars(select(marked).where(marked.not_in(in_use))).all()


def _meeting_tasks(db: Session) -> Set[str]:
    """使用者已經刪掉錄音、只是當時刪不掉的，不算。"""
    tasks = {str(task_uuid) for task_uuid in db.scalars(select(MeetingFile.task_uuid))}
    return tasks - {Path(name).stem for name in _marked(db)}
