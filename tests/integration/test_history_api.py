import json
import uuid
from datetime import datetime, timedelta
from typing import Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database.models import BatchJob, TranscriptionLog
from app.repositories.correction_repository import Correction, CorrectionField, CorrectionRepository
from app.repositories.transcript_segment_repository import TranscriptSegmentRepository
from tests.support.run_modes import run_mode_with


def _create_log(db: Session, **kwargs) -> TranscriptionLog:
    defaults = {
        "task_uuid": uuid.uuid4(),
        "status": "COMPLETED",
        "original_filename": "test_audio.m4a",
        "audio_duration_seconds": 60.0,
        "processing_time_seconds": 10.0,
        "model_used": "gemini-4-hydrogen",
        "provider": "Google",
        "source_language": "ja-JP",
        "target_language": None,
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


def _noon_days_ago(days: int) -> datetime:
    return datetime.now().replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=days)


class TestHistoryStats:
    def test_stats_returns_200(self, client: TestClient):
        response = client.get("/api/v1/history/stats")
        assert response.status_code == 200

    def test_stats_has_required_fields(self, client: TestClient):
        response = client.get("/api/v1/history/stats")
        data = response.json()
        required_fields = [
            "total_tasks", "completed_tasks", "failed_tasks",
            "success_rate", "total_cost", "total_tokens",
            "total_audio_duration_seconds", "avg_processing_time_seconds",
        ]
        for field in required_fields:
            assert field in data, f"Missing field: {field}"

    def test_stats_numeric_fields_non_negative(self, client: TestClient):
        response = client.get("/api/v1/history/stats")
        data = response.json()
        assert data["total_tasks"] >= 0
        assert data["completed_tasks"] >= 0
        assert data["failed_tasks"] >= 0
        assert data["success_rate"] >= 0
        assert data["total_cost"] >= 0


class TestHistoryList:
    def test_empty_history_returns_200(self, client: TestClient):
        response = client.get("/api/v1/history")
        assert response.status_code == 200

    def test_history_response_structure(self, client: TestClient):
        response = client.get("/api/v1/history")
        data = response.json()
        assert "items" in data
        assert "total" in data
        assert "page" in data
        assert "page_size" in data
        assert "total_pages" in data

    def test_default_pagination(self, client: TestClient):
        response = client.get("/api/v1/history")
        data = response.json()
        assert data["page"] == 1
        assert data["page_size"] == 20

    def test_custom_pagination(self, client: TestClient):
        response = client.get("/api/v1/history?page=2&page_size=5")
        data = response.json()
        assert data["page"] == 2
        assert data["page_size"] == 5

    def test_page_size_must_be_at_least_1(self, client: TestClient):
        response = client.get("/api/v1/history?page_size=0")
        assert response.status_code == 422

    def test_page_must_be_at_least_1(self, client: TestClient):
        response = client.get("/api/v1/history?page=0")
        assert response.status_code == 422

    def test_page_size_max_100(self, client: TestClient):
        response = client.get("/api/v1/history?page_size=101")
        assert response.status_code == 422

    def test_filter_by_status_completed(self, client: TestClient, db_session: Session):
        _create_log(db_session, status="COMPLETED", original_filename="completed.mp3")
        _create_log(db_session, status="FAILED", original_filename="failed.mp3")

        response = client.get("/api/v1/history?status=COMPLETED")
        data = response.json()
        for item in data["items"]:
            assert item["status"] == "COMPLETED"

    def test_filter_by_status_failed(self, client: TestClient, db_session: Session):
        _create_log(db_session, status="FAILED", original_filename="err.mp3")
        response = client.get("/api/v1/history?status=FAILED")
        data = response.json()
        for item in data["items"]:
            assert item["status"] == "FAILED"

    def test_filter_by_is_batch_false(self, client: TestClient, db_session: Session):
        _create_log(db_session, is_batch=False, original_filename="single.mp3")
        _create_log(db_session, is_batch=True, original_filename="batch.mp3",
                    batch_id="batch-001")
        response = client.get("/api/v1/history?is_batch=false")
        data = response.json()
        for item in data["items"]:
            assert item.get("is_batch") is False or item.get("is_batch") is None

    def test_keyword_search_by_filename(self, client: TestClient, db_session: Session):
        _create_log(db_session, original_filename="unique_keyword_xyzabc.mp3")
        response = client.get("/api/v1/history?keyword=unique_keyword_xyzabc")
        data = response.json()
        assert data["total"] >= 1
        filenames = [item["original_filename"] for item in data["items"]]
        assert any("unique_keyword_xyzabc" in fn for fn in filenames)

    def test_keyword_no_match_returns_empty(self, client: TestClient):
        response = client.get("/api/v1/history?keyword=IMPOSSIBLE_MATCH_ZZZZZ9999")
        data = response.json()
        assert data["total"] == 0
        assert data["items"] == []

    def test_items_is_list(self, client: TestClient):
        response = client.get("/api/v1/history")
        data = response.json()
        assert isinstance(data["items"], list)

    def test_total_pages_calculation(self, client: TestClient, db_session: Session):
        for i in range(5):
            _create_log(db_session, original_filename=f"pages_test_{i}.mp3",
                       task_uuid=uuid.uuid4())

        response = client.get("/api/v1/history?page_size=2")
        data = response.json()
        assert data["total_pages"] >= 3


class TestHistoryDetail:
    def test_get_existing_log(self, client: TestClient, db_session: Session):
        log = _create_log(db_session, original_filename="detail_test.mp3")
        task_uuid = str(log.task_uuid)

        response = client.get(f"/api/v1/history/{task_uuid}")
        assert response.status_code == 200
        data = response.json()
        assert data["task_uuid"] == task_uuid
        assert data["original_filename"] == "detail_test.mp3"
        assert data["status"] == "COMPLETED"

    def test_get_nonexistent_log_returns_404(self, client: TestClient):
        fake_uuid = str(uuid.uuid4())
        response = client.get(f"/api/v1/history/{fake_uuid}")
        assert response.status_code == 404

    def test_response_contains_model_used(self, client: TestClient, db_session: Session):
        log = _create_log(db_session, model_used="gemini-4-hydrogen")
        response = client.get(f"/api/v1/history/{log.task_uuid}")
        data = response.json()
        assert data["model_used"] == "gemini-4-hydrogen"

    def test_response_contains_cost(self, client: TestClient, db_session: Session):
        log = _create_log(db_session, cost=0.00123)
        response = client.get(f"/api/v1/history/{log.task_uuid}")
        data = response.json()
        assert abs(data["cost"] - 0.00123) < 1e-6

    def test_response_contains_audio_duration(self, client: TestClient, db_session: Session):
        log = _create_log(db_session, audio_duration_seconds=180.5)
        response = client.get(f"/api/v1/history/{log.task_uuid}")
        data = response.json()
        assert abs(data["audio_duration_seconds"] - 180.5) < 0.01


class TestHistoryDelete:
    def test_delete_existing_log(self, client: TestClient, db_session: Session):
        log = _create_log(db_session, original_filename="to_delete.mp3")
        task_uuid = str(log.task_uuid)

        response = client.delete(f"/api/v1/history/{task_uuid}")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True

    def test_delete_nonexistent_log_returns_404(self, client: TestClient):
        fake_uuid = str(uuid.uuid4())
        response = client.delete(f"/api/v1/history/{fake_uuid}")
        assert response.status_code == 404

    def test_delete_then_get_returns_404(self, client: TestClient, db_session: Session):
        log = _create_log(db_session, original_filename="delete_then_get.mp3")
        task_uuid = str(log.task_uuid)

        client.delete(f"/api/v1/history/{task_uuid}")
        response = client.get(f"/api/v1/history/{task_uuid}")
        assert response.status_code == 404

    def test_delete_reduces_total_count(self, client: TestClient, db_session: Session):
        log = _create_log(db_session, original_filename="count_test.mp3")
        task_uuid = str(log.task_uuid)

        before = client.get("/api/v1/history").json()["total"]
        client.delete(f"/api/v1/history/{task_uuid}")
        after = client.get("/api/v1/history").json()["total"]
        assert after == before - 1

    @pytest.mark.parametrize("status", ["QUEUED", "PROCESSING"])
    @pytest.mark.parametrize("is_alive", [True, None], ids=["alive", "unknown"])
    def test_an_unfinished_task_cannot_be_deleted(
            self, client: TestClient, db_session: Session, in_process_run_mode, status, is_alive):
        task_uuid = str(_create_log(db_session, status=status).task_uuid)

        with run_mode_with(is_alive=lambda task_id: is_alive):
            response = client.delete(f"/api/v1/history/{task_uuid}")

        assert (response.status_code, response.json()["detail"]) == (409, "任務還沒結束，結束或取消之後才能刪除")
        assert client.get(f"/api/v1/history/{task_uuid}").json()["status"] == status

    @pytest.mark.parametrize("status", ["QUEUED", "PROCESSING"])
    def test_an_unfinished_task_that_is_no_longer_running_can_be_deleted(
            self, client: TestClient, db_session: Session, in_process_run_mode, status):
        task_uuid = str(_create_log(db_session, status=status).task_uuid)

        assert client.delete(f"/api/v1/history/{task_uuid}").status_code == 200
        assert client.get(f"/api/v1/history/{task_uuid}").status_code == 404

    def test_an_unfinished_file_of_a_batch_can_be_deleted(
            self, client: TestClient, db_session: Session, in_process_run_mode):
        task_uuid = str(_create_log(db_session, status="PROCESSING", is_batch=True).task_uuid)

        with run_mode_with(is_alive=lambda task_id: None):
            assert client.delete(f"/api/v1/history/{task_uuid}").status_code == 200
        assert client.get(f"/api/v1/history/{task_uuid}").status_code == 404


class TestActiveTasks:
    @staticmethod
    def _listed(client: TestClient, *logs: TranscriptionLog) -> list[bool]:
        active = {task["task_uuid"] for task in client.get("/api/v1/history/active").json()}
        return [str(log.task_uuid) in active for log in logs]

    def test_unfinished_tasks_are_listed_however_long_ago_they_were_sent(
            self, client: TestClient, db_session: Session):
        sent = datetime.now() - timedelta(hours=8)
        queued, running = (_create_log(db_session, status=status, request_timestamp=sent)
                           for status in ("QUEUED", "PROCESSING"))

        assert self._listed(client, queued, running) == [True, True]

    @pytest.mark.parametrize("status", ["COMPLETED", "FAILED"])
    def test_finished_tasks_are_listed_for_hours_after_they_ended(
            self, client: TestClient, db_session: Session, status):
        now = datetime.now()
        just_ended, ended_long_ago = (
            _create_log(db_session, status=status, request_timestamp=now - timedelta(hours=20),
                        completed_at=now - timedelta(hours=hours))
            for hours in (1, 7))

        assert self._listed(client, just_ended, ended_long_ago) == [True, False]

    def test_a_failure_without_an_end_time_is_listed_by_the_time_of_its_record(
            self, client: TestClient, db_session: Session):
        recent, old = (
            _create_log(db_session, status="FAILED", request_timestamp=datetime.now() - timedelta(hours=hours))
            for hours in (1, 7))

        assert self._listed(client, recent, old) == [True, False]


class TestHistoryDownload:
    _SAMPLE_LRC = "[00:01.00]Hello\n[00:03.00]World"

    def test_download_without_lrc_returns_404(self, client: TestClient, db_session: Session):
        log = _create_log(db_session, status="COMPLETED", lrc_content=None)
        response = client.get(f"/api/v1/history/{log.task_uuid}/download/lrc")
        assert response.status_code == 404

    def test_download_failed_task_returns_400(self, client: TestClient, db_session: Session):
        log = _create_log(
            db_session,
            status="FAILED",
            lrc_content=self._SAMPLE_LRC,
        )
        response = client.get(f"/api/v1/history/{log.task_uuid}/download/lrc")
        assert response.status_code == 400

    def test_download_invalid_format_returns_400(self, client: TestClient, db_session: Session):
        log = _create_log(
            db_session,
            status="COMPLETED",
            lrc_content=self._SAMPLE_LRC,
        )
        response = client.get(f"/api/v1/history/{log.task_uuid}/download/xyz")
        assert response.status_code == 400


SEGMENTS = [
    {"seg_key": "0000", "start": 1.5, "end": 2.8, "speaker": "S0", "text": "おはよう。"},
    {"seg_key": "0001", "start": 3.25, "end": 4.0, "speaker": "S1", "text": "こんにちは。"},
]
FROM_SEGMENTS = {
    "lrc": "[00:01.50][S0] おはよう。\n[00:03.25][S1] こんにちは。",
    "srt": ("1\n00:00:01,500 --> 00:00:02,800\n[S0] おはよう。\n\n"
            "2\n00:00:03,250 --> 00:00:04,050\n<font color=\"#FFDD55\">[S1] こんにちは。</font>\n"),
    "vtt": ("WEBVTT\n\n00:00:01.500 --> 00:00:02.800\n[S0] おはよう。\n\n"
            "00:00:03.250 --> 00:00:04.050\n<c.yellow>[S1] こんにちは。</c>\n"),
    "txt": "[S0] おはよう。\n[S1] こんにちは。",
}


def _with_segments(db: Session, log: TranscriptionLog, segments=SEGMENTS) -> TranscriptionLog:
    TranscriptSegmentRepository.replace_for_task(db, log.task_uuid, segments)
    db.commit()
    return log


class TestDownloadFromSegments:
    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_every_format_comes_from_segments_not_the_stored_lrc(
            self, client: TestClient, db_session: Session, fmt):
        log = _create_log(db_session, lrc_content="[00:00.00]凍結的原始轉錄副本")
        TranscriptSegmentRepository.replace_for_task(db_session, log.task_uuid, SEGMENTS)
        db_session.commit()

        response = client.get(f"/api/v1/history/{log.task_uuid}/download/{fmt}")
        assert response.status_code == 200
        assert response.text == FROM_SEGMENTS[fmt]


STORED_LRC = ("[00:01.50]Speaker A: Hello\n[00:03.123]Speaker B: World\n"
              "這行沒有時間戳\n[61:02.00]Final line")
FROM_STORED_LRC = {
    "lrc": STORED_LRC,
    "srt": ("1\n00:00:01,500 --> 00:00:03,123\nHello\n\n"
            "2\n00:00:03,123 --> 01:01:02,000\nWorld\n\n"
            "3\n01:01:02,000 --> 01:01:07,000\nFinal line\n"),
    "vtt": ("WEBVTT\n\n00:00:01.500 --> 00:00:03.123\nHello\n\n"
            "00:00:03.123 --> 01:01:02.000\nWorld\n\n"
            "01:01:02.000 --> 01:01:07.000\nFinal line\n"),
    "txt": "Hello\nWorld\nFinal line",
}
BATCH_LRC = "[00:02.00]批次的結果"
FROM_BATCH_LRC = {
    "lrc": BATCH_LRC,
    "srt": "1\n00:00:02,000 --> 00:00:07,000\n批次的結果\n",
    "vtt": "WEBVTT\n\n00:00:02.000 --> 00:00:07.000\n批次的結果\n",
    "txt": "批次的結果",
}


class TestDownloadWithoutSegments:
    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_task_without_segments_converts_the_stored_lrc_as_before(
            self, client: TestClient, db_session: Session, fmt):
        log = _create_log(db_session, lrc_content=STORED_LRC)

        response = client.get(f"/api/v1/history/{log.task_uuid}/download/{fmt}")
        assert response.status_code == 200
        assert response.text == FROM_STORED_LRC[fmt]

    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_task_in_a_batch_without_stored_lrc_uses_the_batch_result(
            self, client: TestClient, db_session: Session, fmt):
        task_uuid = uuid.uuid4()
        batch_id = f"batch-{task_uuid.hex[:8]}"
        db_session.add(BatchJob(
            batch_id=batch_id,
            results_json=json.dumps({"f1": {"transcripts": {"lrc": BATCH_LRC}}}),
            file_log_uuids_json=json.dumps({"f1": str(task_uuid)}),
        ))
        db_session.commit()
        _create_log(db_session, task_uuid=task_uuid, is_batch=True, batch_id=batch_id)

        response = client.get(f"/api/v1/history/{task_uuid}/download/{fmt}")
        assert response.status_code == 200
        assert response.text == FROM_BATCH_LRC[fmt]

    def test_stored_lrc_without_timestamps_has_no_subtitles(
            self, client: TestClient, db_session: Session):
        log = _create_log(db_session, lrc_content="沒有任何時間戳")

        assert client.get(f"/api/v1/history/{log.task_uuid}/download/lrc").text == "沒有任何時間戳"
        response = client.get(f"/api/v1/history/{log.task_uuid}/download/srt")
        assert response.status_code == 404
        assert response.json()["detail"] == "無法產生此格式的字幕內容"


STARTED_FIELDS = {
    "transcription_environment": json.dumps({"app_version": "v0.2.0", "model": "gemini-4-hydrogen"}),
    "sent_prompt": "請轉錄日文音檔。\n\n王小明的會議，人名照寫",
    "user_supplied_text_attached": True,
}


class TestStartedFields:
    def _pair(self, db_session: Session, name: str):
        old = _create_log(db_session, original_filename=f"{name}-old.m4a")
        new = _create_log(db_session, original_filename=f"{name}-new.m4a", **STARTED_FIELDS)
        for log in (old, new):
            TranscriptSegmentRepository.replace_for_task(db_session, log.task_uuid, SEGMENTS)
        db_session.commit()
        assert (old.transcription_environment, old.sent_prompt, old.user_supplied_text_attached) == (
            None, None, None)
        return old, new

    def test_history_shows_neither_the_environment_nor_the_prompt(
            self, client: TestClient, db_session: Session):
        old, new = self._pair(db_session, "started-fields-shown")

        listed = client.get("/api/v1/history", params={"keyword": "started-fields-shown"}).json()["items"]
        details = [client.get(f"/api/v1/history/{log.task_uuid}").json() for log in (old, new)]

        assert len(listed) == 2
        for item in (*listed, *details):
            assert not set(item) & set(STARTED_FIELDS)
            assert "王小明" not in json.dumps(item, ensure_ascii=False)
        ignored = {"task_uuid", "original_filename", "request_timestamp"}
        assert ({k: v for k, v in details[0].items() if k not in ignored}
                == {k: v for k, v in details[1].items() if k not in ignored})

    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_downloads_do_not_change(self, client: TestClient, db_session: Session, fmt):
        old, new = self._pair(db_session, f"started-fields-download-{fmt}")

        for log in (old, new):
            response = client.get(f"/api/v1/history/{log.task_uuid}/download/{fmt}")
            assert response.status_code == 200
            assert response.text == FROM_SEGMENTS[fmt]


FOUR_SEGMENTS = [
    {"seg_key": "0000", "start": 1.0, "end": 2.0, "speaker": "S0", "text": "おはよう。"},
    {"seg_key": "0001", "start": 3.0, "end": 4.0, "speaker": "S1", "text": "えーと。"},
    {"seg_key": "0002", "start": 5.0, "end": 6.0, "speaker": "S1", "text": "こんにちは。"},
    {"seg_key": "0003", "start": 7.0, "end": 8.0, "speaker": "S0", "text": "さようなら。"},
]
FOUR_ORIGINAL = {
    "lrc": ("[00:01.00][S0] おはよう。\n[00:03.00][S1] えーと。\n"
            "[00:05.00][S1] こんにちは。\n[00:07.00][S0] さようなら。"),
    "srt": ("1\n00:00:01,000 --> 00:00:02,000\n[S0] おはよう。\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\n<font color=\"#FFDD55\">[S1] えーと。</font>\n\n"
            "3\n00:00:05,000 --> 00:00:06,000\n<font color=\"#FFDD55\">[S1] こんにちは。</font>\n\n"
            "4\n00:00:07,000 --> 00:00:08,000\n[S0] さようなら。\n"),
    "vtt": ("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n[S0] おはよう。\n\n"
            "00:00:03.000 --> 00:00:04.000\n<c.yellow>[S1] えーと。</c>\n\n"
            "00:00:05.000 --> 00:00:06.000\n<c.yellow>[S1] こんにちは。</c>\n\n"
            "00:00:07.000 --> 00:00:08.000\n[S0] さようなら。\n"),
    "txt": "[S0] おはよう。\n[S1] えーと。\n[S1] こんにちは。\n[S0] さようなら。",
}
FOUR_CORRECTED = {
    "lrc": "[00:01.00][S0] おはようございます。\n[00:05.00][S2] こんにちは。\n[00:07.00][S0] さようなら。",
    "srt": ("1\n00:00:01,000 --> 00:00:02,000\n[S0] おはようございます。\n\n"
            "2\n00:00:05,000 --> 00:00:06,000\n<font color=\"#66CCFF\">[S2] こんにちは。</font>\n\n"
            "3\n00:00:07,000 --> 00:00:08,000\n[S0] さようなら。\n"),
    "vtt": ("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n[S0] おはようございます。\n\n"
            "00:00:05.000 --> 00:00:06.000\n<c.cyan>[S2] こんにちは。</c>\n\n"
            "00:00:07.000 --> 00:00:08.000\n[S0] さようなら。\n"),
    "txt": "[S0] おはようございます。\n[S2] こんにちは。\n[S0] さようなら。",
}
FOUR_CORRECTIONS = [
    Correction("0000", CorrectionField.TEXT, "おはようございます。"),
    Correction("0001", CorrectionField.TEXT, ""),
    Correction("0002", CorrectionField.SPEAKER, "S2"),
]


FOUR_NAMED = {
    "lrc": ("[00:01.00][田中] おはよう。\n[00:03.00][S1] えーと。\n"
            "[00:05.00][S1] こんにちは。\n[00:07.00][田中] さようなら。"),
    "srt": ("1\n00:00:01,000 --> 00:00:02,000\n[田中] おはよう。\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\n<font color=\"#FFDD55\">[S1] えーと。</font>\n\n"
            "3\n00:00:05,000 --> 00:00:06,000\n<font color=\"#FFDD55\">[S1] こんにちは。</font>\n\n"
            "4\n00:00:07,000 --> 00:00:08,000\n[田中] さようなら。\n"),
    "vtt": ("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n[田中] おはよう。\n\n"
            "00:00:03.000 --> 00:00:04.000\n<c.yellow>[S1] えーと。</c>\n\n"
            "00:00:05.000 --> 00:00:06.000\n<c.yellow>[S1] こんにちは。</c>\n\n"
            "00:00:07.000 --> 00:00:08.000\n[田中] さようなら。\n"),
    "txt": "[田中] おはよう。\n[S1] えーと。\n[S1] こんにちは。\n[田中] さようなら。",
}


def _download(client: TestClient, log: TranscriptionLog, fmt: str, version: Optional[str] = None):
    params = {"version": version} if version else {}
    return client.get(f"/api/v1/history/{log.task_uuid}/download/{fmt}", params=params)


def _corrected_task(db: Session, **kwargs) -> TranscriptionLog:
    log = _with_segments(db, _create_log(db, **kwargs), FOUR_SEGMENTS)
    CorrectionRepository.record_operation(db, log.task_uuid, FOUR_CORRECTIONS)
    return log


class TestDownloadVersions:
    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_corrected_version_is_the_default(self, client: TestClient, db_session: Session, fmt):
        log = _corrected_task(db_session)

        for version in (None, "corrected"):
            response = _download(client, log, fmt, version)
            assert response.status_code == 200
            assert response.text == FOUR_CORRECTED[fmt]

    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_original_version_is_the_same_as_before_corrections(
            self, client: TestClient, db_session: Session, fmt):
        log = _corrected_task(db_session)

        response = _download(client, log, fmt, "original")
        assert response.status_code == 200
        assert response.text == FOUR_ORIGINAL[fmt]

    @pytest.mark.parametrize("version", [None, "corrected", "original"])
    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_task_without_corrections_has_the_same_content_in_both_versions(
            self, client: TestClient, db_session: Session, fmt, version):
        log = _with_segments(db_session, _create_log(db_session), FOUR_SEGMENTS)

        assert _download(client, log, fmt, version).text == FOUR_ORIGINAL[fmt]

    @pytest.mark.parametrize("version", [None, "corrected", "original"])
    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_task_without_segments_gives_the_stored_lrc_in_both_versions(
            self, client: TestClient, db_session: Session, fmt, version):
        log = _create_log(db_session, lrc_content=STORED_LRC)

        assert _download(client, log, fmt, version).text == FROM_STORED_LRC[fmt]

    def test_corrections_do_not_change_the_frozen_copy(self, client: TestClient, db_session: Session):
        log = _corrected_task(db_session, lrc_content="[00:01.00][S0] おはよう。")

        db_session.expire_all()
        frozen = db_session.query(TranscriptionLog).filter_by(task_uuid=log.task_uuid).one().lrc_content
        assert frozen == "[00:01.00][S0] おはよう。"

    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_every_segment_deleted_has_nothing_to_download(
            self, client: TestClient, db_session: Session, fmt):
        log = _with_segments(db_session, _create_log(db_session), SEGMENTS)
        CorrectionRepository.record_operation(db_session, log.task_uuid, [
            Correction(seg["seg_key"], CorrectionField.TEXT, "") for seg in SEGMENTS])

        response = _download(client, log, fmt)
        assert response.status_code == 404
        assert response.json()["detail"] == "無法產生此格式的字幕內容"
        assert _download(client, log, fmt, "original").text == FROM_SEGMENTS[fmt]

    def test_corrected_version_follows_the_multi_speaker_switch_too(
            self, client: TestClient, db_session: Session):
        log = _corrected_task(db_session, multi_speaker=False)

        assert _download(client, log, "txt").text == "おはようございます。\nこんにちは。\nさようなら。"
        assert "color" not in _download(client, log, "srt").text

    def test_labels_follow_the_speakers_left_in_the_corrected_version(
            self, client: TestClient, db_session: Session):
        log = _with_segments(db_session, _create_log(db_session, speaker_count="auto"), FOUR_SEGMENTS)
        CorrectionRepository.record_operation(db_session, log.task_uuid, [
            Correction("0001", CorrectionField.SPEAKER, "S0"),
            Correction("0002", CorrectionField.SPEAKER, "S0")])

        assert _download(client, log, "txt").text == "おはよう。\nえーと。\nこんにちは。\nさようなら。"
        assert "color" not in _download(client, log, "srt").text
        assert _download(client, log, "lrc", "original").text == FOUR_ORIGINAL["lrc"]

    def test_completed_result_counts_speakers_in_the_corrected_version(self, db_session: Session):
        from app.tasks.lifecycle import completed_result

        log = _with_segments(db_session, _create_log(db_session, speaker_count="auto"), FOUR_SEGMENTS)
        CorrectionRepository.record_operation(db_session, log.task_uuid, [
            Correction("0001", CorrectionField.SPEAKER, "S0"),
            Correction("0002", CorrectionField.SPEAKER, "S0")])

        result = completed_result(db_session, log.task_uuid)
        assert result is not None
        assert (result["speaker_count"], result["selected_speaker_count"]) == (1, "auto")
        assert "[S" not in result["transcripts"]["lrc"]

    @pytest.mark.parametrize("fmt", ["lrc", "srt", "vtt", "txt"])
    def test_corrected_version_writes_speaker_names_and_the_original_stays(
            self, client: TestClient, db_session: Session, fmt):
        log = _with_segments(db_session, _create_log(db_session), FOUR_SEGMENTS)

        named = client.put(f"/api/v1/transcripts/{log.task_uuid}/speakers/S0/name", json={"name": "田中"})

        assert named.status_code == 200, named.text
        for version in (None, "corrected"):
            assert _download(client, log, fmt, version).text == FOUR_NAMED[fmt]
        assert _download(client, log, fmt, "original").text == FOUR_ORIGINAL[fmt]

    def test_unknown_version_is_rejected(self, client: TestClient, db_session: Session):
        log = _corrected_task(db_session)

        assert _download(client, log, "srt", "latest").status_code == 422


MEETING = "今天先請王小明報告進度。預算的部分，我們下週開會的時候再請財務部門一起仔細討論一下比較好。大家有沒有問題？"
REPLY = "好，沒有問題。"


def _timed(text: str, start: float, step: float = 0.3, pause: float = 0.8) -> list:
    words, time = [], start
    for char in text:
        if char in "。？":
            time += pause
        elif char != "，":
            words.append({"text": char, "start": round(time, 3), "end": round(time + step, 3)})
            time += step
    return words


MEETING_SEGMENTS = [
    {"seg_key": "0000", "seq": 0, "start": 10.0, "end": 30.0, "speaker": "S0", "text": MEETING,
     "words": _timed(MEETING, 10.2)},
    {"seg_key": "0001", "seq": 1, "start": 31.0, "end": 33.5, "speaker": "S1", "text": REPLY,
     "words": _timed(REPLY, 31.1)},
]
MEETING_ORIGINAL_SRT = """1
00:00:10,200 --> 00:00:13,500
[S0] 今天先請王小明報告進度。

2
00:00:14,300 --> 00:00:18,800
[S0] 預算的部分，我們下週開會的時候再

3
00:00:18,800 --> 00:00:23,600
[S0] 請財務部門一起仔細討論一下比較好。

4
00:00:24,400 --> 00:00:26,500
[S0] 大家有沒有問題？

5
00:00:31,100 --> 00:00:32,600
<font color="#FFDD55">[S1] 好，沒有問題。</font>
"""
MEETING_CORRECTED_SRT = """1
00:00:10,200 --> 00:00:13,500
[S0] 今天先請王曉明報告進度。

2
00:00:14,300 --> 00:00:18,800
[S0] 預算的部分，我們下週開會的時候再

3
00:00:18,800 --> 00:00:23,600
[S0] 請財務部門一起仔細討論一下比較好。

4
00:00:24,400 --> 00:00:26,500
[S0] 大家有沒有問題？

5
00:00:31,100 --> 00:00:32,600
<font color="#FFDD55">[S1] 好，沒有問題。</font>
"""


class TestCorrectedTextKeepsItsLineBreaks:
    def test_one_character_changed_still_breaks_by_sentence_at_the_original_times(
            self, client: TestClient, db_session: Session):
        log = _with_segments(db_session, _create_log(db_session), MEETING_SEGMENTS)
        CorrectionRepository.record_operation(db_session, log.task_uuid, [
            Correction("0000", CorrectionField.TEXT, MEETING.replace("王小明", "王曉明"))])

        assert _download(client, log, "srt").text == MEETING_CORRECTED_SRT
        assert _download(client, log, "srt", "original").text == MEETING_ORIGINAL_SRT

    def test_shortened_sentence_ends_at_its_last_remaining_word(
            self, client: TestClient, db_session: Session):
        log = _with_segments(db_session, _create_log(db_session), MEETING_SEGMENTS)
        CorrectionRepository.record_operation(db_session, log.task_uuid, [Correction(
            "0000", CorrectionField.TEXT, "今天先請王小明報告進度。預算的部分我們下週再討論。大家有沒有問題？")])

        assert _download(client, log, "lrc").text == (
            "[00:10.20][S0] 今天先請王小明報告進度。\n[00:14.30][S0] 預算的部分我們下週再討論。\n"
            "[00:24.40][S0] 大家有沒有問題？\n[00:31.10][S1] 好，沒有問題。")
        assert "00:00:14,300 --> 00:00:22,100\n[S0] 預算的部分我們下週再討論。" in _download(client, log, "srt").text


class TestDownloadFilename:
    @pytest.mark.parametrize("version, filename", [
        (None, "%E6%9C%83%E8%AD%B0.srt"),
        ("corrected", "%E6%9C%83%E8%AD%B0.srt"),
        ("original", "%E6%9C%83%E8%AD%B0.original.srt"),
    ])
    def test_original_version_has_original_before_the_extension(
            self, client: TestClient, db_session: Session, version, filename):
        log = _corrected_task(db_session, original_filename="會議.mp3")

        response = _download(client, log, "srt", version)
        assert response.headers["content-disposition"] == f"attachment; filename*=UTF-8''{filename}"

    def test_task_without_a_filename_is_named_transcript(self, client: TestClient, db_session: Session):
        log = _corrected_task(db_session, original_filename=None)

        response = _download(client, log, "txt", "original")
        assert response.headers["content-disposition"] == "attachment; filename*=UTF-8''transcript.original.txt"


class TestHistoryUsage:
    def test_usage_returns_200_with_structure(self, client: TestClient):
        response = client.get("/api/v1/history/usage")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data["daily"], list)
        assert isinstance(data["by_model"], list)
        assert isinstance(data["pricing"], list)

    def test_usage_counts_what_failed_and_cancelled_tasks_were_billed(
            self, client: TestClient, db_session: Session):
        model = "usage-test-model-alpha"
        noon = _noon_days_ago(100)
        for status, tokens, cost in [
            ("COMPLETED", 1000, 0.1),
            ("COMPLETED", 2000, 0.2),
            ("FAILED", 400, 0.04),
            ("CANCELLED", 500, 0.05),
            ("CANCELLED", None, None),
            ("PROCESSING", None, None),
        ]:
            _create_log(db_session, model_used=model, status=status, total_tokens=tokens,
                        cost=cost, request_timestamp=noon)

        data = client.get("/api/v1/history/usage").json()
        [day] = [d for d in data["daily"] if d["date"] == noon.date().isoformat()]
        [entry] = [m for m in data["by_model"] if m["model"] == model]
        for row in (day, entry):
            assert row["tokens"] == 3900
            assert row["cost"] == pytest.approx(0.39)
            assert row["files"] == 2

    def test_tasks_without_usage_add_no_rows(self, client: TestClient, db_session: Session):
        model = "usage-test-model-unbilled"
        noon = _noon_days_ago(101)
        _create_log(db_session, model_used=model, status="FAILED", total_tokens=0, cost=0.0,
                    request_timestamp=noon)
        _create_log(db_session, model_used=model, status="CANCELLED", total_tokens=None,
                    cost=None, request_timestamp=noon)

        data = client.get("/api/v1/history/usage").json()
        assert noon.date().isoformat() not in [d["date"] for d in data["daily"]]
        assert model not in [m["model"] for m in data["by_model"]]

    def test_usage_counts_a_task_on_the_day_its_transcription_started(
            self, client: TestClient, db_session: Session):
        model = "usage-test-model-past-midnight"
        sent, started = _noon_days_ago(106), _noon_days_ago(103)
        _create_log(db_session, model_used=model, total_tokens=700, cost=0.07,
                    request_timestamp=sent, started_at=started)

        data = client.get("/api/v1/history/usage?days=105").json()
        assert [d["tokens"] for d in data["daily"] if d["date"] == started.date().isoformat()] == [700]
        assert [m["tokens"] for m in data["by_model"] if m["model"] == model] == [700]

    def test_usage_daily_has_expected_fields(self, client: TestClient, db_session: Session):
        _create_log(db_session, model_used="usage-test-model-daily",
                    total_tokens=500, cost=0.05)
        data = client.get("/api/v1/history/usage").json()
        assert len(data["daily"]) > 0
        for entry in data["daily"]:
            assert set(entry.keys()) == {"date", "tokens", "cost", "files"}

    def test_usage_pricing_from_model_prices(self, client: TestClient):
        data = client.get("/api/v1/history/usage").json()
        models = [p["model"] for p in data["pricing"]]
        assert "gemini-4-hydrogen" in models
        assert "default" not in models
        for p in data["pricing"]:
            assert p["input_text"] >= 0
            assert p["input_audio"] >= 0
            assert p["output_text"] >= 0

    def test_usage_invalid_days_returns_422(self, client: TestClient):
        assert client.get("/api/v1/history/usage?days=0").status_code == 422
        assert client.get("/api/v1/history/usage?days=999").status_code == 422


def _listed(client: TestClient, log: TranscriptionLog) -> dict:
    items = client.get("/api/v1/history", params={"keyword": log.original_filename}).json()["items"]
    (item,) = [i for i in items if i["task_uuid"] == str(log.task_uuid)]
    return item


class TestCorrectable:
    def test_completed_task_with_segments_is_correctable(
            self, client: TestClient, db_session: Session):
        log = _with_segments(db_session, _create_log(db_session, original_filename="ok-347.wav"))
        assert _listed(client, log)["correctable"] is True

    @pytest.mark.parametrize("status", ["PROCESSING", "FAILED", "CANCELLED"])
    def test_task_that_did_not_complete_is_not_correctable(
            self, client: TestClient, db_session: Session, status):
        log = _with_segments(db_session, _create_log(
            db_session, status=status, original_filename=f"{status.lower()}-347.wav"))
        assert _listed(client, log)["correctable"] is False

    def test_completed_task_without_segments_is_not_correctable(
            self, client: TestClient, db_session: Session):
        log = _create_log(db_session, original_filename="no-segments-347.wav",
                          lrc_content="[00:01.00]只有凍結的副本")
        assert _listed(client, log)["correctable"] is False

    def test_task_with_translation_is_not_correctable(self, client: TestClient, db_session: Session):
        log = _with_segments(db_session, _create_log(
            db_session, original_filename="translated-347.wav",
            source_language="ja-JP", target_language="zh-TW"))
        assert _listed(client, log)["correctable"] is False

    def test_target_language_same_as_source_is_not_with_translation(
            self, client: TestClient, db_session: Session):
        log = _with_segments(db_session, _create_log(
            db_session, original_filename="same-language-347.wav",
            source_language="ja-JP", target_language="ja-JP"))
        assert _listed(client, log)["correctable"] is True

    def test_each_task_in_a_page_gets_its_own_value(self, client: TestClient, db_session: Session):
        ok = _with_segments(db_session, _create_log(db_session, original_filename="page-347-a.wav"))
        bare = _create_log(db_session, original_filename="page-347-b.wav")

        items = client.get("/api/v1/history", params={"keyword": "page-347"}).json()["items"]
        values = {i["task_uuid"]: i["correctable"] for i in items}
        assert values == {str(ok.task_uuid): True, str(bare.task_uuid): False}

    def test_detail_reports_it_too(self, client: TestClient, db_session: Session):
        log = _with_segments(db_session, _create_log(db_session, original_filename="detail-347.wav"))
        assert client.get(f"/api/v1/history/{log.task_uuid}").json()["correctable"] is True


class TestHasCorrections:
    def test_task_without_correction_records_has_none(self, client: TestClient, db_session: Session):
        log = _with_segments(db_session, _create_log(db_session, original_filename="plain-346.wav"))
        assert _listed(client, log)["has_corrections"] is False

    def test_task_with_a_correction_has_corrections(self, client: TestClient, db_session: Session):
        log = _corrected_task(db_session, original_filename="corrected-346.wav")
        assert _listed(client, log)["has_corrections"] is True

    def test_a_correction_saved_from_the_correction_page_marks_the_task(
            self, client: TestClient, db_session: Session):
        log = _with_segments(db_session, _create_log(db_session, original_filename="patched-348.wav"))
        assert _listed(client, log)["has_corrections"] is False

        response = client.patch(f"/api/v1/transcripts/{log.task_uuid}/segments/0000", json={"text": "改過"})

        assert response.status_code == 200, response.text
        assert _listed(client, log)["has_corrections"] is True

    def test_correction_changed_back_still_counts(self, client: TestClient, db_session: Session):
        log = _with_segments(db_session, _create_log(db_session, original_filename="reverted-346.wav"))
        CorrectionRepository.record_operation(
            db_session, log.task_uuid, [Correction("0000", CorrectionField.TEXT, "改過")])
        CorrectionRepository.record_operation(
            db_session, log.task_uuid, [Correction("0000", CorrectionField.TEXT, SEGMENTS[0]["text"])])

        assert _listed(client, log)["has_corrections"] is True

    def test_each_task_in_a_page_gets_its_own_value(self, client: TestClient, db_session: Session):
        corrected = _corrected_task(db_session, original_filename="page-346-a.wav")
        plain = _with_segments(db_session, _create_log(db_session, original_filename="page-346-b.wav"))
        bare = _create_log(db_session, original_filename="page-346-c.wav", lrc_content=STORED_LRC)

        items = client.get("/api/v1/history", params={"keyword": "page-346"}).json()["items"]
        values = {i["task_uuid"]: i["has_corrections"] for i in items}
        assert values == {str(corrected.task_uuid): True, str(plain.task_uuid): False,
                          str(bare.task_uuid): False}

    def test_detail_reports_it_too(self, client: TestClient, db_session: Session):
        log = _corrected_task(db_session, original_filename="detail-346.wav")
        assert client.get(f"/api/v1/history/{log.task_uuid}").json()["has_corrections"] is True
