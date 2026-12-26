import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.database.models import TranscriptionLog
from app.repositories.model_manager_repository import ModelSettingsRepository
from app.repositories.history_repository import HistoryRepository
from app.schemas.schemas import ModelConfigurationSchema


def _create_transcription_log(db: Session, **kwargs) -> TranscriptionLog:
    defaults = {
        "task_uuid": uuid.uuid4(),
        "status": "COMPLETED",
        "original_filename": "audio.m4a",
        "audio_duration_seconds": 60.0,
        "processing_time_seconds": 10.0,
        "model_used": "gemini-4-hydrogen",
        "provider": "Google",
        "total_tokens": 5000,
        "cost": 0.005,
        "is_batch": False,
    }
    defaults.update(kwargs)
    log = TranscriptionLog(**defaults)
    db.add(log)
    db.commit()
    db.refresh(log)
    return log


@pytest.fixture
def empty_db(own_database):
    with sessionmaker(bind=own_database)() as session:
        yield session


class TestModelSettingsRepository:
    def setup_method(self):
        self.repo = ModelSettingsRepository()

    def test_save_new_config(self, db_session: Session):
        schema = ModelConfigurationSchema(
            provider="TestSaveProvider",
            api_keys='["key1", "key2"]',
            model="gemini-4-hydrogen",
            prompt="Test prompt",
        )
        result = self.repo.save(db_session, schema)
        assert result.provider == "TestSaveProvider"
        assert result.model == "gemini-4-hydrogen"

    def test_get_by_name_existing(self, db_session: Session):
        schema = ModelConfigurationSchema(
            provider="TestGetProvider",
            api_keys='["key"]',
            model="test-model",
        )
        self.repo.save(db_session, schema)
        result = self.repo.get_by_name(db_session, "TestGetProvider")
        assert result is not None
        assert result.provider == "TestGetProvider"
        assert result.model == "test-model"

    def test_get_by_name_nonexistent_returns_none(self, db_session: Session):
        result = self.repo.get_by_name(db_session, "NonExistentXYZ999")
        assert result is None

    def test_update_existing_config(self, db_session: Session):
        initial = ModelConfigurationSchema(
            provider="TestUpdateRepo",
            api_keys='["old_key"]',
            model="old-model",
        )
        self.repo.save(db_session, initial)

        updated = ModelConfigurationSchema(
            provider="TestUpdateRepo",
            api_keys='["new_key"]',
            model="new-model",
            prompt="Updated prompt",
        )
        self.repo.save(db_session, updated)

        result = self.repo.get_by_name(db_session, "TestUpdateRepo")
        assert result.model == "new-model"
        assert result.prompt == "Updated prompt"

    def test_save_with_null_prompt(self, db_session: Session):
        schema = ModelConfigurationSchema(
            provider="TestNullPrompt",
            api_keys='["k"]',
            model="m",
            prompt=None,
        )
        result = self.repo.save(db_session, schema)
        assert result.prompt is None

    def test_save_returns_model_configuration_schema(self, db_session: Session):
        schema = ModelConfigurationSchema(
            provider="TestReturnType",
            api_keys='["k"]',
            model="m",
        )
        result = self.repo.save(db_session, schema)
        assert isinstance(result, ModelConfigurationSchema)


class TestHistoryRepository:
    def setup_method(self):
        self.repo = HistoryRepository()

    def test_get_log_by_uuid_existing(self, db_session: Session):
        log = _create_transcription_log(db_session, original_filename="repo_uuid_test.mp3")
        result = self.repo.get_log_by_uuid(db_session, log.task_uuid)
        assert result is not None
        assert str(result.task_uuid) == str(log.task_uuid)

    def test_get_log_by_uuid_with_string(self, db_session: Session):
        log = _create_transcription_log(db_session, original_filename="repo_uuid_str_test.mp3")
        result = self.repo.get_log_by_uuid(db_session, str(log.task_uuid))
        assert result is not None

    def test_get_log_by_uuid_nonexistent_returns_none(self, db_session: Session):
        result = self.repo.get_log_by_uuid(db_session, uuid.uuid4())
        assert result is None

    def test_delete_log_existing(self, db_session: Session):
        log = _create_transcription_log(db_session, original_filename="repo_del_test.mp3")
        result = self.repo.delete_log(db_session, log.task_uuid)
        assert result is True

        after = self.repo.get_log_by_uuid(db_session, log.task_uuid)
        assert after is None

    def test_delete_log_nonexistent_returns_false(self, db_session: Session):
        result = self.repo.delete_log(db_session, uuid.uuid4())
        assert result is False

    def test_get_logs_paginated_returns_tuple(self, db_session: Session):
        logs, total = self.repo.get_logs_paginated(db_session)
        assert isinstance(logs, list)
        assert isinstance(total, int)

    def test_get_logs_paginated_respects_page_size(self, db_session: Session):
        for i in range(5):
            _create_transcription_log(db_session, original_filename=f"ps_test_{i}.mp3")
        logs, total = self.repo.get_logs_paginated(db_session, page=1, page_size=2)
        assert len(logs) <= 2

    def test_get_logs_paginated_filter_by_status(self, db_session: Session):
        _create_transcription_log(db_session, status="COMPLETED",
                                  original_filename="filter_c.mp3")
        _create_transcription_log(db_session, status="FAILED",
                                  original_filename="filter_f.mp3")
        logs, total = self.repo.get_logs_paginated(db_session, status="COMPLETED")
        assert all(log.status == "COMPLETED" for log in logs)

    def test_get_logs_paginated_filter_by_is_batch(self, db_session: Session):
        _create_transcription_log(db_session, is_batch=True,
                                  original_filename="batch_f.mp3",
                                  batch_id="b-001")
        _create_transcription_log(db_session, is_batch=False,
                                  original_filename="single_f.mp3")
        logs, _ = self.repo.get_logs_paginated(db_session, is_batch=True)
        assert all(log.is_batch is True for log in logs)

    def test_get_logs_paginated_keyword_search(self, db_session: Session):
        _create_transcription_log(db_session, original_filename="special_kw_audio.mp3")
        logs, total = self.repo.get_logs_paginated(db_session, keyword="special_kw_audio")
        assert total >= 1
        assert any("special_kw_audio" in log.original_filename for log in logs)

    def test_get_logs_paginated_keyword_no_match(self, db_session: Session):
        logs, total = self.repo.get_logs_paginated(
            db_session, keyword="IMPOSSIBLE_KW_ZZZZ999"
        )
        assert total == 0

    def test_get_stats_structure(self, db_session: Session):
        stats = self.repo.get_stats(db_session)
        required_keys = [
            "total_tasks", "completed_tasks", "failed_tasks",
            "success_rate", "total_cost", "total_tokens",
            "total_audio_duration_seconds", "avg_processing_time_seconds",
        ]
        for key in required_keys:
            assert key in stats, f"Missing key: {key}"
        assert stats["total_tasks"] >= 0
        assert 0 <= stats["success_rate"] <= 100
        assert stats["total_cost"] >= 0

    def test_get_stats_with_data(self, db_session: Session):
        _create_transcription_log(
            db_session, status="COMPLETED", cost=0.001, total_tokens=1000,
            audio_duration_seconds=60.0, processing_time_seconds=10.0,
            original_filename="stats1.mp3",
        )
        _create_transcription_log(
            db_session, status="FAILED", cost=0.002, total_tokens=2000,
            audio_duration_seconds=30.0, processing_time_seconds=5.0,
            original_filename="stats2.mp3",
        )
        stats = self.repo.get_stats(db_session)
        assert stats["total_tasks"] >= 2
        assert stats["completed_tasks"] >= 1
        assert stats["failed_tasks"] >= 1
        assert stats["total_cost"] >= 0.001

    def test_success_rate_counts_only_finished_tasks(self, empty_db: Session):
        for status in ["COMPLETED"] * 3 + ["FAILED", "PROCESSING", "CANCELLED", "CANCELLED"]:
            _create_transcription_log(empty_db, status=status)

        stats = self.repo.get_stats(empty_db)

        assert stats["total_tasks"] == 7
        assert stats["success_rate"] == 75.0

    def test_a_queued_task_is_counted_once_it_starts(self, empty_db: Session):
        for status in ["QUEUED", "PROCESSING"]:
            _create_transcription_log(empty_db, status=status)

        assert self.repo.get_stats(empty_db)["total_tasks"] == 1

    def test_success_rate_is_zero_before_any_task_finishes(self, empty_db: Session):
        _create_transcription_log(empty_db, status="PROCESSING")

        assert self.repo.get_stats(empty_db)["success_rate"] == 0

    def test_get_logs_ordered_by_timestamp_desc(self, db_session: Session):
        import time
        log1 = _create_transcription_log(db_session, original_filename="old.mp3")
        time.sleep(0.01)
        _create_transcription_log(db_session, original_filename="new.mp3")

        logs, _ = self.repo.get_logs_paginated(db_session, keyword="old.mp3")
        uuids = [str(log.task_uuid) for log in logs]
        assert str(log1.task_uuid) in uuids

    def test_pagination_second_page(self, db_session: Session):
        for i in range(4):
            _create_transcription_log(db_session,
                                      original_filename=f"page_test_{i}.mp3",
                                      task_uuid=uuid.uuid4())
        page1_logs, _ = self.repo.get_logs_paginated(db_session, page=1, page_size=2)
        page2_logs, _ = self.repo.get_logs_paginated(db_session, page=2, page_size=2)
        page1_uuids = {str(log.task_uuid) for log in page1_logs}
        page2_uuids = {str(log.task_uuid) for log in page2_logs}
        assert len(page1_uuids & page2_uuids) == 0


class TestTranscriptionLogRepositoryStaleSweep:
    @pytest.fixture(autouse=True)
    def count_only_own_records(self, db_session: Session):
        from app.repositories.transcription_log_repository import TranscriptionLogRepository
        self.repo = TranscriptionLogRepository()
        self.repo.mark_stale_processing_failed(db_session, max_age_hours=12)

    def test_stale_processing_marked_failed(self, db_session: Session):
        stale = _create_transcription_log(
            db_session, status="PROCESSING",
            request_timestamp=datetime.now() - timedelta(hours=13))

        swept = self.repo.mark_stale_processing_failed(db_session, max_age_hours=12)

        assert swept == 1
        db_session.refresh(stale)
        assert stale.status == "FAILED"
        assert stale.error_message
        assert stale.completed_at is not None
        assert stale.unseen is True

    def test_recent_processing_untouched(self, db_session: Session):
        recent = _create_transcription_log(
            db_session, status="PROCESSING",
            request_timestamp=datetime.now() - timedelta(hours=1))

        swept = self.repo.mark_stale_processing_failed(db_session, max_age_hours=12)

        assert swept == 0
        db_session.refresh(recent)
        assert recent.status == "PROCESSING"

    def test_time_spent_queued_does_not_count(self, db_session: Session):
        sent = datetime.now() - timedelta(hours=20)
        running, stuck = (
            _create_transcription_log(
                db_session, status="PROCESSING", request_timestamp=sent,
                started_at=datetime.now() - timedelta(hours=hours))
            for hours in (1, 13))

        assert self.repo.mark_stale_processing_failed(db_session, max_age_hours=12) == 1

        assert self.repo.current_status(db_session, running.task_uuid) == "PROCESSING"
        assert self.repo.current_status(db_session, stuck.task_uuid) == "FAILED"

    def test_queued_untouched(self, db_session: Session):
        queued = _create_transcription_log(
            db_session, status="QUEUED", request_timestamp=datetime.now() - timedelta(hours=48))

        assert self.repo.mark_stale_processing_failed(db_session, max_age_hours=12) == 0
        assert self.repo.current_status(db_session, queued.task_uuid) == "QUEUED"

    def test_batch_processing_untouched(self, db_session: Session):
        batch = _create_transcription_log(
            db_session, status="PROCESSING", is_batch=True,
            request_timestamp=datetime.now() - timedelta(hours=48))

        swept = self.repo.mark_stale_processing_failed(db_session, max_age_hours=12)

        assert swept == 0
        db_session.refresh(batch)
        assert batch.status == "PROCESSING"

    def test_completed_untouched(self, db_session: Session):
        done = _create_transcription_log(
            db_session, status="COMPLETED",
            request_timestamp=datetime.now() - timedelta(hours=48))

        swept = self.repo.mark_stale_processing_failed(db_session, max_age_hours=12)

        assert swept == 0
        db_session.refresh(done)
        assert done.status == "COMPLETED"

    def test_null_is_batch_treated_as_single_file(self, db_session: Session):
        legacy = _create_transcription_log(
            db_session, status="PROCESSING", is_batch=None,
            request_timestamp=datetime.now() - timedelta(hours=13))

        swept = self.repo.mark_stale_processing_failed(db_session, max_age_hours=12)

        assert swept == 1
        db_session.refresh(legacy)
        assert legacy.status == "FAILED"


class TestTranscriptionLogRepositoryCancelling:
    def setup_method(self):
        from app.repositories.transcription_log_repository import TranscriptionLogRepository
        self.repo = TranscriptionLogRepository()

    @pytest.mark.parametrize("fields", [
        {"status": "COMPLETED"}, {"status": "FAILED"}, {"status": "CANCELLED"},
        {"status": "PROCESSING", "is_batch": True},
    ], ids=["completed", "failed", "cancelled", "file-of-a-batch"])
    def test_a_finished_task_or_a_file_of_a_batch_is_left_alone(self, db_session: Session, fields):
        log = _create_transcription_log(db_session, **fields)

        assert self.repo.cancel(db_session, log.task_uuid) == []
        assert self.repo.current_status(db_session, log.task_uuid) == fields["status"]

    def test_status_is_read_from_the_database_not_the_session(
            self, db_session: Session, test_engine):
        log = _create_transcription_log(db_session, status="PROCESSING")
        with sessionmaker(bind=test_engine)() as endpoint:
            assert self.repo.cancel(endpoint, log.task_uuid)

        assert self.repo.current_status(db_session, log.task_uuid) == "CANCELLED"

    @pytest.mark.parametrize("saved", [True, False], ids=["saved", "rolled-back"])
    def test_a_cancel_waits_for_the_completion_that_is_being_saved(
            self, db_session: Session, test_engine, saved):
        log = _create_transcription_log(db_session, status="PROCESSING")
        assert self.repo.update_log_unless_cancelled(
            db_session, log.task_uuid, {"status": "COMPLETED"}, commit=False)

        def cancel() -> list:
            with sessionmaker(bind=test_engine)() as endpoint:
                return self.repo.cancel(endpoint, log.task_uuid)

        with ThreadPoolExecutor(1) as endpoint_thread:
            pressed = endpoint_thread.submit(cancel)
            if saved:
                db_session.commit()
            else:
                db_session.rollback()
            cancelled = pressed.result(timeout=30)

        assert bool(cancelled) is not saved
        assert self.repo.current_status(db_session, log.task_uuid) == ("COMPLETED" if saved else "CANCELLED")
