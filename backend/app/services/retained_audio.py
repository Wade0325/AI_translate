from collections.abc import Iterable

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database.models import AudioMarkedForDeletion, TranscriptionLog
from app.database.session import without_db_details
from app.services import audio_store
from app.utils.logger import setup_logger

logger = setup_logger(__name__)


def mark_for_deletion(db: Session, filenames: Iterable[str]) -> None:
    """和刪掉紀錄、或清空它的 ``audio_filename`` 在同一個交易裡，commit 之後再叫 :func:`delete_marked`。"""
    for name in filenames:
        db.merge(AudioMarkedForDeletion(audio_filename=name))


def delete_marked(db: Session) -> None:
    marked = AudioMarkedForDeletion.audio_filename
    in_use = select(TranscriptionLog.audio_filename).where(TranscriptionLog.audio_filename.is_not(None))
    try:
        names = db.scalars(select(marked).where(marked.not_in(in_use))).all()
        for name in names:
            audio_store.delete(name)
        gone = [name for name in names if audio_store.resolve(name) is None]
        db.execute(delete(AudioMarkedForDeletion).where(marked.in_(gone)))
        db.commit()
    except Exception as e:
        db.rollback()
        logger.warning(f"清理已刪掉紀錄的保留音檔失敗，下次再試: {without_db_details(e)}")
