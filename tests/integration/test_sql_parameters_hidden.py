"""SQLAlchemy 的例外文字預設附上 SQL 參數。
Postgres 在例外訊息第一行之後附上的 DETAIL 是寫不進去的整列
"""
import json
import traceback
import uuid
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import main
from app.api.transcription import SUBMISSION_FAILED_TEXT
from app.core.error_codes import ErrorCode
from app.core.task_status import TaskStatus
from app.database import session
from app.database.models import BatchJob, ModelConfiguration, TranscriptionLog
from app.exceptions import TaskDatabaseError
from app.tasks.transcribe_core import abandon_transcription, run_transcription
from tests.support.db_faults import (
    DISK_FULL,
    NOT_NULL,
    assert_logged_without,
    rejected_row,
    writes_fail,
)
from tests.support.fake_provider import FAKE_MODEL, FakeProvider
from tests.support.task_api import post_task, upload

KEY = "AIzaSyLEAK-0123456789-abcdefghij-QRST"


NOT_NULL_WITH_ROW = rejected_row(
    "model_configurations", f'Leak157Row, ["{KEY}"], null, null, 2026-10-20 12:00:00')


def _save(client: TestClient, provider: str, key: str):
    return client.post("/api/v1/setting/models", json={
        "provider": provider,
        "apiKeys": [key],
        "model": "gemini-4-hydrogen",
    })


@pytest.fixture(params=["INSERT", "UPDATE"])
def blocked_save(request, client: TestClient, db_session):
    statement = request.param
    provider = f"Leak157{statement.title()}"
    if statement == "UPDATE":
        assert _save(client, provider, "old-key-for-test-0000").status_code == 200
    yield provider, statement
    db_session.query(ModelConfiguration).filter_by(provider=provider).delete()
    db_session.commit()


class TestSavingSettingsFails:
    def test_response_is_a_fixed_message_without_the_key(
            self, client: TestClient, test_engine, blocked_save):
        provider, statement = blocked_save
        with writes_fail(test_engine, "model_configurations", statement):
            response = _save(client, provider, KEY)

        assert response.status_code == 500
        assert KEY not in response.text
        assert DISK_FULL not in response.text

    def test_log_names_the_error_without_the_key(
            self, client: TestClient, test_engine, blocked_save, app_log):
        provider, statement = blocked_save
        with writes_fail(test_engine, "model_configurations", statement):
            _save(client, provider, KEY)

        log = "\n".join(app_log)
        assert KEY not in log
        assert "IntegrityError" in log
        assert DISK_FULL in log

    def test_log_keeps_the_reason_but_not_the_row_the_database_attached(
            self, client: TestClient, test_engine, app_log):
        with writes_fail(test_engine, "model_configurations", "INSERT", NOT_NULL_WITH_ROW):
            response = _save(client, "Leak157Row", KEY)

        log = "\n".join(app_log)
        assert KEY not in response.text
        assert KEY not in log
        assert "violates not-null constraint" in log


@contextmanager
def table_missing(engine, table: str):
    with engine.begin() as conn:
        conn.exec_driver_sql(f"ALTER TABLE {table} RENAME TO {table}_away")
    try:
        yield
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f"ALTER TABLE {table}_away RENAME TO {table}")


class TestReadingSettingsFails:
    def test_response_is_a_fixed_message_and_the_reason_goes_to_the_log(
            self, client: TestClient, test_engine, app_log):
        with table_missing(test_engine, "model_configurations"):
            response = client.get("/api/v1/setting/models/Google")

        assert response.status_code == 500
        assert "model_configurations" not in response.text
        log = "\n".join(app_log)
        assert "OperationalError" in log
        assert "no such table" in log


FILENAME = "社長との面談_極秘.wav"
TRANSCRIPT = "来期の人事はまだ内密に。"
SAMPLE_RATE = 16000


@pytest.fixture
def broadcasts(in_process_run_mode, monkeypatch):
    messages: list[dict] = []
    monkeypatch.setattr(in_process_run_mode, "publish", messages.append)
    return messages


def task_params(uploads) -> dict:
    t = np.arange(SAMPLE_RATE) / SAMPLE_RATE
    audio = uploads / "upload-0001.wav"
    sf.write(audio, (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), SAMPLE_RATE)
    return {
        "file_path": str(audio),
        "provider": "fake",
        "model": FAKE_MODEL,
        "api_keys": "",
        "source_lang": "ja",
        "original_filename": FILENAME,
        "client_id": "uid-157",
        "file_uid": "uid-157",
    }


def run_task(uploads, fake: FakeProvider, task_uuid: str | None = None) -> None:
    fake.script = [[(0.2, 0.8, 0, TRANSCRIPT)]]
    run_transcription(task_params(uploads), task_uuid or str(uuid.uuid4()))


def failure_shown(broadcasts: list[dict]) -> dict:
    [failed] = [m for m in broadcasts if m["status_code"] == TaskStatus.FAILED]
    return failed


def assert_only_the_error_code(status_text: str, error_code, error_message) -> None:
    assert (error_code, error_message) == (ErrorCode.DATABASE, None)
    assert "INSERT" not in status_text
    assert "UPDATE" not in status_text
    assert NOT_NULL not in status_text
    assert DISK_FULL not in status_text


class TestTaskRecordCannotBeWritten:
    @pytest.mark.parametrize("statement, private", [
        pytest.param("INSERT", FILENAME, id="start-filename"),
        pytest.param("UPDATE", TRANSCRIPT, id="complete-transcript"),
    ])
    def test_log_has_the_failure_but_not_the_sql_parameters(
            self, uploads, task_db, in_process_run_mode, fake, test_engine, app_log,
            statement, private):
        with writes_fail(test_engine, "transcription_logs", statement):
            with pytest.raises(TaskDatabaseError):
                run_task(uploads, fake)

        log = "\n".join(app_log)
        assert DISK_FULL in log
        assert private not in log

    @pytest.mark.parametrize("statement, private", [
        pytest.param("INSERT", FILENAME, id="start-filename"),
        pytest.param("UPDATE", TRANSCRIPT, id="complete-transcript"),
    ])
    def test_log_keeps_the_reason_but_not_the_row_the_database_attached(
            self, uploads, task_db, in_process_run_mode, fake, test_engine, app_log,
            statement, private):
        row = rejected_row("transcription_logs", f"0f5c, PROCESSING, {private}, null")
        with writes_fail(test_engine, "transcription_logs", statement, row):
            with pytest.raises(TaskDatabaseError):
                run_task(uploads, fake)

        log = "\n".join(app_log)
        assert private not in log
        assert "[SQL:" not in log
        assert "IntegrityError" in log
        assert NOT_NULL in log

    @pytest.mark.parametrize("statement", ["INSERT", "UPDATE"])
    def test_user_sees_a_fixed_message(
            self, uploads, task_db, broadcasts, fake, test_engine, statement):
        with writes_fail(test_engine, "transcription_logs", statement):
            with pytest.raises(TaskDatabaseError):
                run_task(uploads, fake)

        failed = failure_shown(broadcasts)
        assert_only_the_error_code(
            failed["status_text"], failed["error_code"], failed["error_message"])

    def test_task_that_never_started_logs_the_reason_but_not_the_row(
            self, uploads, task_db, in_process_run_mode, test_engine, app_log):
        row = rejected_row("transcription_logs", f"0f5c, CANCELLED, {FILENAME}, null")
        with writes_fail(test_engine, "transcription_logs", "INSERT", row):
            abandon_transcription(task_params(uploads), str(uuid.uuid4()), cancelled=True)

        log = "\n".join(app_log)
        assert FILENAME not in log
        assert "[SQL:" not in log
        assert NOT_NULL in log


SEGMENT_ROW = rejected_row("transcript_segments", f"1, 0f5c, 0-0, 0, 0.2, 0.8, S0, {TRANSCRIPT}")


class TestSegmentsCannotBeWritten:
    def test_log_keeps_the_reason_but_not_the_row_or_the_sql(
            self, uploads, task_db, in_process_run_mode, fake, test_engine, app_log):
        with writes_fail(test_engine, "transcript_segments", "INSERT", SEGMENT_ROW):
            with pytest.raises(TaskDatabaseError):
                run_task(uploads, fake)

        log = "\n".join(app_log)
        assert TRANSCRIPT not in log
        assert "[SQL:" not in log
        assert "INSERT INTO" not in log
        assert "IntegrityError" in log
        assert NOT_NULL in log

    def test_user_sees_a_fixed_message_on_screen_and_in_the_task_record(
            self, uploads, task_db, broadcasts, fake, test_engine, db_session):
        task_uuid = str(uuid.uuid4())
        with writes_fail(test_engine, "transcript_segments", "INSERT", SEGMENT_ROW):
            with pytest.raises(TaskDatabaseError):
                run_task(uploads, fake, task_uuid)

        record = db_session.get(TranscriptionLog, uuid.UUID(task_uuid))
        assert record.status == TaskStatus.FAILED
        failed = failure_shown(broadcasts)
        assert TRANSCRIPT not in failed["status_text"]
        assert_only_the_error_code(
            failed["status_text"], failed["error_code"], failed["error_message"])
        assert_only_the_error_code("", record.error_code, record.error_message)


# Docker 模式的 Celery worker 連同 traceback 寫進 log，也存進結果後端
@pytest.mark.parametrize("table, statement, private", [
    pytest.param("transcription_logs", "INSERT", FILENAME, id="start-filename"),
    pytest.param("transcription_logs", "UPDATE", TRANSCRIPT, id="complete-transcript"),
    pytest.param("transcript_segments", "INSERT", TRANSCRIPT, id="segments-transcript"),
])
def test_run_mode_gets_the_reason_but_not_the_row_or_the_sql(
        uploads, task_db, in_process_run_mode, fake, test_engine, table, statement, private):
    with writes_fail(test_engine, table, statement, rejected_row(table, f"0f5c, {private}")):
        with pytest.raises(TaskDatabaseError) as raised:
            run_task(uploads, fake)

    reported = "".join(traceback.format_exception(raised.value))
    assert private not in reported
    assert "[SQL:" not in reported
    assert NOT_NULL in reported


class TestBackfillingTheStoredLrcFails:
    def test_download_still_works_and_the_log_keeps_the_reason_but_not_the_row(
            self, client: TestClient, db_session, test_engine, app_log):
        task_uuid = uuid.uuid4()
        batch_id = f"batch-{task_uuid.hex[:8]}"
        lrc = f"[00:00.20]{TRANSCRIPT}"
        db_session.add(BatchJob(
            batch_id=batch_id,
            results_json=json.dumps({"f1": {"transcripts": {"lrc": lrc}}}, ensure_ascii=False),
            file_log_uuids_json=json.dumps({"f1": str(task_uuid)})))
        db_session.commit()
        db_session.add(TranscriptionLog(task_uuid=task_uuid, status=TaskStatus.COMPLETED,
                                        original_filename=FILENAME, is_batch=True,
                                        batch_id=batch_id))
        db_session.commit()

        row = rejected_row("transcription_logs", f"{task_uuid}, COMPLETED, {FILENAME}, {lrc}")
        with writes_fail(test_engine, "transcription_logs", "UPDATE", row):
            response = client.get(f"/api/v1/history/{task_uuid}/download/lrc")

        assert response.status_code == 200
        assert response.text == lrc
        assert_logged_without(app_log, FILENAME, TRANSCRIPT)


@pytest.fixture
def stale_task(db_session):
    task_uuid = uuid.uuid4()
    db_session.add(TranscriptionLog(
        task_uuid=task_uuid, status=TaskStatus.PROCESSING, original_filename=FILENAME,
        is_batch=False, request_timestamp=datetime.now() - timedelta(days=30)))
    db_session.commit()
    yield task_uuid
    db_session.query(TranscriptionLog).filter_by(task_uuid=task_uuid).delete()
    db_session.commit()


def test_startup_sweep_logs_the_reason_but_not_the_row(task_db, stale_task, test_engine, app_log):
    row = rejected_row("transcription_logs", f"{stale_task}, FAILED, {FILENAME}, null")
    with writes_fail(test_engine, "transcription_logs", "UPDATE", row):
        main.end_unfinished_tasks()

    assert_logged_without(app_log, FILENAME)


@pytest.fixture
def finished_batch(db_session):
    batch_id = f"batch-{uuid.uuid4().hex[:8]}"
    db_session.add(BatchJob(
        batch_id=batch_id, status="COMPLETED",
        task_params_json=json.dumps({"files": [{"original_filename": FILENAME}]},
                                    ensure_ascii=False),
        results_json=json.dumps({"f1": {"transcripts": {"lrc": TRANSCRIPT}}}, ensure_ascii=False)))
    db_session.commit()
    return batch_id


class TestEndpointHitsADatabaseError:
    """例外離開應用程式時，uvicorn 把它連同 traceback 記進 log。
    TestClient 則把離開應用程式的例外拋回測試，所以這裡的請求沒有拋出例外，就表示 uvicorn 不會記下它。
    """

    def test_dismissing_a_batch_gives_a_fixed_message_and_logs_the_reason_but_not_the_row(
            self, client: TestClient, finished_batch, test_engine, app_log):
        row = rejected_row("batch_jobs", f"{finished_batch}, RETRIEVED, {FILENAME}, {TRANSCRIPT}")
        with writes_fail(test_engine, "batch_jobs", "UPDATE", row):
            response = client.post(f"/api/v1/batch/{finished_batch}/dismiss")

        assert response.status_code == 500
        for leaked in (FILENAME, TRANSCRIPT, NOT_NULL, "UPDATE", "batch_jobs"):
            assert leaked not in response.text
        assert_logged_without(app_log, FILENAME, TRANSCRIPT)

    def test_deleting_a_record_gives_a_fixed_message_and_logs_the_reason(
            self, client: TestClient, stale_task, in_process_run_mode, test_engine, app_log):
        with writes_fail(test_engine, "transcription_logs", "DELETE",
                         rejected_row("transcription_logs", str(stale_task))):
            response = client.delete(f"/api/v1/history/{stale_task}")

        assert response.status_code == 500
        assert "DELETE" not in response.text
        assert NOT_NULL not in response.text
        assert_logged_without(app_log, FILENAME)


def assert_the_reason_is_logged_without_the_sql(app_log) -> None:
    log = "\n".join(app_log)
    assert "OperationalError" in log
    assert "no such table" in log
    assert "[SQL:" not in log
    assert "SELECT" not in log


def test_sending_a_file_logs_the_reason_but_not_the_sql(api, fake, test_engine, app_log):
    filename = upload(api)
    with table_missing(test_engine, "model_configurations"):
        response = post_task(api, "uid-178", filename=filename)

    assert (response.status_code, response.json()["detail"]) == (500, SUBMISSION_FAILED_TEXT)
    assert_the_reason_is_logged_without_the_sql(app_log)


def test_sending_a_batch_logs_the_reason_but_not_the_sql(api, fake, test_engine, app_log):
    fake.model_capabilities = replace(fake.model_capabilities, supports_batch=True)
    filename = upload(api, "ws-178.wav")
    payload = {"files": [{"filename": filename, "original_filename": "ws-178.wav", "file_uid": "uid-178"}],
               "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja"}
    with table_missing(test_engine, "model_configurations"):
        with api.websocket_connect("/api/v1/batch/ws/batch-178") as ws:
            ws.send_json(payload)
            message = ws.receive_json()
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()

    assert message["status_code"] == TaskStatus.FAILED
    assert message["status_text"] == SUBMISSION_FAILED_TEXT
    assert_the_reason_is_logged_without_the_sql(app_log)


@pytest.mark.parametrize("url", [
    pytest.param("sqlite://", id="standalone-sqlite"),
    pytest.param("postgresql://user:password@localhost:5432/db", id="docker-postgres"),
])
def test_engine_of_each_run_mode_hides_sql_parameters(url):
    engine = session._create_engine(url)
    try:
        assert engine.hide_parameters
    finally:
        engine.dispose()


def test_celery_result_backend_hides_sql_parameters(tmp_path):
    """Docker 模式的 Celery 用自己建的 engine 存任務的回傳值（含轉錄結果）。
    寫入失敗時 Celery 會把例外連同 traceback 記進 worker 的 log。
    """
    from celery.backends.database import DatabaseBackend

    from app.celery.celery import celery_app

    backend = DatabaseBackend(
        app=celery_app, url=f"sqlite:///{(tmp_path / 'results.db').as_posix()}")
    results = backend.ResultSession()
    try:
        assert results.get_bind().hide_parameters
    finally:
        results.close()
