"""改欄位前先看：session.py 的自動遷移只會補上缺少的欄位（ADD COLUMN，不帶 NOT NULL）與索引。改型別、
改約束或刪欄都不會自動套用：Postgres 要在 migrations/ 手寫 SQL；免安裝版的 SQLite（data/app.db 會跨版本保留）
沒有對應的遷移，要另外確認舊資料庫的升級路徑。
"""

import uuid
from datetime import datetime
from typing import Optional, cast

from sqlalchemy import (
    Boolean,
    Column,
    ColumnElement,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UUID,
    UniqueConstraint,
    event,
    func,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class ModelConfiguration(Base):
    __tablename__ = 'model_configurations'

    provider = Column(String, primary_key=True)
    api_keys = Column(Text)
    model = Column(String)
    prompt = Column(Text)
    # Postgres 容器與 SQLite 的 CURRENT_TIMESTAMP 時區行為不同，統一在應用層產生，
    # 查詢端才能一致用 datetime.now() 比較
    last_updated = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class BatchJob(Base):
    __tablename__ = 'batch_jobs'

    batch_id = Column(String, primary_key=True)
    session_id = Column(String, nullable=True, index=True)
    gemini_job_name = Column(String, nullable=True)
    status = Column(String, default="UPLOADING", index=True)
    task_params_json = Column(Text, nullable=True)
    file_mapping_json = Column(Text, nullable=True)
    file_durations_json = Column(Text, nullable=True)
    file_log_uuids_json = Column(Text, nullable=True)
    results_json = Column(Text, nullable=True)
    celery_task_id = Column(String, nullable=True, index=True)
    file_count = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class BatchFile(Base):
    """不設外鍵到 transcription_logs：這些列寫進來時還沒有任務紀錄，Postgres 會拒絕；
    測試用的 SQLite 預設不強制外鍵，看不出來。
    """
    __tablename__ = 'batch_files'
    __table_args__ = (
        UniqueConstraint('batch_id', 'seq', name='uq_batch_files_seq'),
    )

    task_uuid = Column(UUID(as_uuid=True), primary_key=True)
    batch_id = Column(String, ForeignKey("batch_jobs.batch_id"), nullable=False, index=True)
    seq = Column(Integer, nullable=False)
    file_uid = Column(String, nullable=False)
    original_filename = Column(String, nullable=False)
    file_path = Column(String, nullable=True)
    audio_duration_seconds = Column(Float, nullable=True)
    speech_view_json = Column(Text, nullable=True)
    silences_json = Column(Text, nullable=True)
    request_index = Column(Integer, nullable=True)
    status = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class TranscriptionLog(Base):
    __tablename__ = 'transcription_logs'

    task_uuid = Column(UUID(as_uuid=True),
                       primary_key=True, default=uuid.uuid4)
    request_timestamp = Column(DateTime, default=datetime.now, index=True)
    started_at = Column(DateTime, nullable=True)
    status = Column(String, index=True)
    original_filename = Column(String)
    audio_duration_seconds = Column(Float, nullable=True)
    processing_time_seconds = Column(Float, nullable=True)
    model_used = Column(String)
    source_language = Column(String, nullable=True)
    total_tokens = Column(Integer, nullable=True)
    cost = Column(Float, nullable=True)
    error_message = Column(Text, nullable=True)
    error_code = Column(String, nullable=True)
    is_batch = Column(Boolean, default=False, nullable=True)
    batch_id = Column(
        String,
        ForeignKey("batch_jobs.batch_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    provider = Column(String, nullable=True)
    target_language = Column(String, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    lrc_content = Column(Text, nullable=True)
    file_uid = Column(String, nullable=True, index=True)
    session_id = Column(String, nullable=True, index=True)
    upload_filename = Column(String, nullable=True)
    service_tier_used = Column(String, nullable=True)
    audio_filename = Column(String, nullable=True)
    multi_speaker = Column(Boolean, nullable=True)
    speaker_count = Column(String(8), nullable=True)
    tail_loss_from_seconds = Column(Float, nullable=True)
    transcription_environment = Column(Text, nullable=True)
    sent_prompt = Column(Text, nullable=True)
    user_supplied_text_attached = Column(Boolean, nullable=True)
    recorded_at = Column(DateTime, nullable=True)
    file_modified_at = Column(DateTime, nullable=True)
    needs_attention = Column(Boolean, nullable=True, index=True)

    @hybrid_property
    def began_at(self) -> Optional[datetime]:
        return cast(Optional[datetime], self.request_timestamp if self.started_at is None else self.started_at)

    @began_at.inplace.expression
    @classmethod
    def _began_at(cls) -> ColumnElement[datetime]:
        return func.coalesce(cls.started_at, cls.request_timestamp)


class AudioMarkedForDeletion(Base):
    __tablename__ = 'audio_marked_for_deletion'

    audio_filename = Column(String, primary_key=True)


class TranscriptSegment(Base):
    __tablename__ = 'transcript_segments'
    __table_args__ = (
        UniqueConstraint('task_uuid', 'seg_key', name='uq_transcript_segments_key'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_uuid = Column(
        UUID(as_uuid=True),
        ForeignKey("transcription_logs.task_uuid", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    seg_key = Column(String, nullable=False)
    seq = Column(Integer, nullable=False)
    start_sec = Column(Float, nullable=False)
    end_sec = Column(Float, nullable=True)
    speaker = Column(String, nullable=True)
    text = Column(Text, nullable=True)
    text_alt = Column(Text, nullable=True)
    source = Column(String, nullable=True)
    words_json = Column(Text, nullable=True)
    speaker_confidence = Column("confidence", Float, nullable=True)
    review_state = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class CorrectionRecord(Base):
    __tablename__ = 'correction_records'

    id = Column(Integer, primary_key=True, autoincrement=True)
    # SQLite 預設不強制外鍵
    task_uuid = Column(
        UUID(as_uuid=True),
        ForeignKey("transcription_logs.task_uuid", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target = Column(String, nullable=False)
    field = Column(String, nullable=False)
    old_value = Column(Text, nullable=True)
    new_value = Column(Text, nullable=True)
    operation_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)


@event.listens_for(CorrectionRecord, "before_update")
@event.listens_for(CorrectionRecord, "before_delete")
def _correction_records_are_append_only(_mapper, _connection, _target):
    raise RuntimeError("校正紀錄寫入後不改、不刪（ADR 0011）")


class Meeting(Base):
    __tablename__ = 'meetings'

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title = Column(Text, nullable=False)
    held_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.now)


class MeetingFile(Base):
    __tablename__ = 'meeting_files'
    __table_args__ = (
        UniqueConstraint('task_uuid', name='uq_meeting_files_task'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    meeting_id = Column(UUID(as_uuid=True), ForeignKey("meetings.id"), nullable=False, index=True)
    task_uuid = Column(UUID(as_uuid=True), ForeignKey("transcription_logs.task_uuid"), nullable=False)
    seq = Column(Integer, nullable=False)


class MeetingMinutes(Base):
    __tablename__ = 'meeting_minutes'
    __table_args__ = (
        UniqueConstraint('meeting_id', 'version', name='uq_meeting_minutes_version'),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    meeting_id = Column(UUID(as_uuid=True), ForeignKey("meetings.id"), nullable=False)
    version = Column(Integer, nullable=False)
    status = Column(String, nullable=False, index=True)
    error_code = Column(String, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.now)
    requested_at = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
    language_model = Column(String, nullable=True)
    prompt_version = Column(String, nullable=True)
    chunking = Column(Text, nullable=True)
    custom_vocabulary = Column(Text, nullable=True)
    language = Column(String, nullable=True)


class MinutesFile(Base):
    __tablename__ = 'minutes_files'
    __table_args__ = (
        UniqueConstraint('minutes_id', 'task_uuid', name='uq_minutes_files_task'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    minutes_id = Column(UUID(as_uuid=True), ForeignKey("meeting_minutes.id"), nullable=False)
    task_uuid = Column(UUID(as_uuid=True), nullable=False, index=True)
    seq = Column(Integer, nullable=False)


class MinutesParticipant(Base):
    __tablename__ = 'minutes_participants'
    __table_args__ = (
        UniqueConstraint('minutes_id', 'code', name='uq_minutes_participants_code'),
        UniqueConstraint('minutes_id', 'task_uuid', 'speaker', name='uq_minutes_participants_speaker'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    minutes_id = Column(UUID(as_uuid=True), ForeignKey("meeting_minutes.id"), nullable=False)
    code = Column(String, nullable=False)
    task_uuid = Column(UUID(as_uuid=True), nullable=False, index=True)
    speaker = Column(String, nullable=False)


class MinutesOutput(Base):
    __tablename__ = 'minutes_outputs'
    __table_args__ = (
        UniqueConstraint('minutes_id', 'step', 'seq', name='uq_minutes_outputs_step'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    minutes_id = Column(UUID(as_uuid=True), ForeignKey("meeting_minutes.id"), nullable=False)
    step = Column(String, nullable=False)
    seq = Column(Integer, nullable=False)
    first_task_uuid = Column(UUID(as_uuid=True), nullable=True)
    first_seg_key = Column(String, nullable=True)
    last_task_uuid = Column(UUID(as_uuid=True), nullable=True)
    last_seg_key = Column(String, nullable=True)
    raw = Column(Text, nullable=True)
    error_code = Column(String, nullable=True)


class MinutesItem(Base):
    __tablename__ = 'minutes_items'
    __table_args__ = (
        UniqueConstraint('minutes_id', 'seq', name='uq_minutes_items_seq'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    minutes_id = Column(UUID(as_uuid=True), ForeignKey("meeting_minutes.id"), nullable=False)
    seq = Column(Integer, nullable=False)
    kind = Column(String, nullable=False)
    text = Column(Text, nullable=False)
    matter = Column(Text, nullable=True)
    aspect = Column(String, nullable=True)
    value_text = Column(Text, nullable=True)
    value_number = Column(Float, nullable=True)
    value_unit = Column(String, nullable=True)
    settled = Column(String, nullable=True)
    assignee_code = Column(String, nullable=True)
    assignee_name = Column(Text, nullable=True)
    assignee_basis = Column(String, nullable=True)
    due_text = Column(Text, nullable=True)
    due_date = Column(Date, nullable=True)
    author = Column(String, nullable=False)


class MinutesCitation(Base):
    __tablename__ = 'minutes_citations'
    __table_args__ = (
        UniqueConstraint('item_id', 'task_uuid', 'seg_key', 'supports', name='uq_minutes_citations_segment'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    item_id = Column(Integer, ForeignKey("minutes_items.id"), nullable=False)
    seq = Column(Integer, nullable=False)
    task_uuid = Column(UUID(as_uuid=True), nullable=False, index=True)
    seg_key = Column(String, nullable=False)
    supports = Column(String, nullable=False)
    quote = Column(Text, nullable=False)
    speaker = Column(String, nullable=True)
