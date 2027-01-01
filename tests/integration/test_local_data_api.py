import uuid
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.database.models import Meeting, MeetingFile, TranscriptionLog, TranscriptSegment
from app.services import audio_store
from tests.support.db_faults import reads_fail

URL = "/api/v1/local-data"
DELETE_URL = f"{URL}/retained-audio"


@pytest.fixture
def store(uploads) -> Path:
    return audio_store.store_path()


def retain(store: Path, name: str, size: int) -> Path:
    store.mkdir(parents=True, exist_ok=True)
    path = store / name
    path.write_bytes(b"a" * size)
    return path


@pytest.fixture
def meeting_recording(store: Path, db_session: Session):
    added = []

    def add(size: int) -> Path:
        meeting = Meeting(id=uuid.uuid4(), title="A 案週會", held_at=datetime(2026, 12, 18, 14, 0))
        file = MeetingFile(meeting_id=meeting.id, task_uuid=uuid.uuid4(), seq=0)
        added.extend([file, meeting])
        db_session.add_all([meeting, file])
        db_session.commit()
        return retain(store, f"{file.task_uuid}.m4a", size)

    yield add
    for row in added:
        db_session.delete(row)
    db_session.commit()


class TestSummary:
    def test_nothing_retained_yet(self, client: TestClient, store: Path):
        body = client.get(URL).json()

        assert body["retained_audio"] == {
            "enabled": True,
            "retention_days": 30,
            "folder": str(store.resolve()),
            "file_count": 0,
            "total_bytes": 0,
        }

    def test_counts_retained_files_and_their_size(self, client: TestClient, store: Path):
        retain(store, f"{uuid.uuid4()}.m4a", 1000)
        retain(store, f"{uuid.uuid4()}.wav", 2345)
        (store / "not-audio").mkdir()

        retained = client.get(URL).json()["retained_audio"]

        assert (retained["file_count"], retained["total_bytes"]) == (2, 3345)

    def test_says_nothing_about_meetings_without_the_feature_or_a_recording(self, client: TestClient, store: Path):
        retain(store, f"{uuid.uuid4()}.m4a", 1000)

        assert client.get(URL).json()["meeting_audio"] is None

    def test_counts_the_recordings_of_meetings_apart_even_while_the_feature_is_off(
            self, client: TestClient, store: Path, meeting_recording):
        retain(store, f"{uuid.uuid4()}.m4a", 1000)
        meeting_recording(300)
        meeting_recording(40)

        body = client.get(URL).json()

        assert (body["retained_audio"]["file_count"], body["retained_audio"]["total_bytes"]) == (1, 1000)
        assert body["meeting_audio"] == {"file_count": 2, "total_bytes": 340}

    def test_counts_no_recordings_of_meetings_while_the_feature_is_on(
            self, client: TestClient, store: Path, fake_language_model):
        assert client.get(URL).json()["meeting_audio"] == {"file_count": 0, "total_bytes": 0}

    def test_reports_the_retention_settings(self, client: TestClient, store: Path, monkeypatch):
        monkeypatch.setattr(get_settings(), "retain_audio", False)
        monkeypatch.setattr(get_settings(), "audio_retention_days", 0)

        retained = client.get(URL).json()["retained_audio"]

        assert (retained["enabled"], retained["retention_days"]) == (False, 0)

    def test_data_folder_only_in_standalone_mode(self, client: TestClient, store: Path,
                                                 monkeypatch, tmp_path):
        assert client.get(URL).json()["data_folder"] is None

        monkeypatch.setattr(get_settings(), "app_mode", "standalone")
        monkeypatch.setattr(get_settings(), "data_dir", str(tmp_path))

        assert client.get(URL).json()["data_folder"] == str(tmp_path.resolve())


class TestDeleteRetainedAudio:
    def test_deletes_every_retained_file_except_the_recordings_of_meetings(
            self, client: TestClient, store: Path, uploads: Path, meeting_recording):
        retain(store, f"{uuid.uuid4()}.m4a", 10)
        retain(store, f"{uuid.uuid4()}.wav", 20)
        of_a_meeting = meeting_recording(30)
        upload = uploads / "還沒轉錄.m4a"
        upload.write_bytes(b"upload")

        response = client.delete(DELETE_URL)

        assert response.status_code == 200
        assert response.json() == {"deleted": 2, "failed": 0}
        assert list(store.iterdir()) == [of_a_meeting]
        assert upload.exists()
        assert client.get(URL).json()["retained_audio"]["file_count"] == 0

    def test_deletes_nothing_when_it_cannot_read_which_files_belong_to_meetings(
            self, client: TestClient, store: Path, test_engine):
        kept = {retain(store, f"{uuid.uuid4()}{suffix}", 10) for suffix in (".m4a", ".wav")}

        with reads_fail(test_engine, "meeting_files"):
            assert client.delete(DELETE_URL).status_code == 500

        assert set(store.iterdir()) == kept

    def test_nothing_to_delete(self, client: TestClient, store: Path):
        assert client.delete(DELETE_URL).json() == {"deleted": 0, "failed": 0}

    def test_task_records_stay_and_their_audio_reads_as_gone(self, client: TestClient,
                                                            store: Path, db_session: Session):
        task_uuid = uuid.uuid4()
        name = f"{task_uuid}.m4a"
        retain(store, name, 10)
        db_session.add(TranscriptionLog(task_uuid=task_uuid, status="COMPLETED",
                                        original_filename="meeting.m4a", audio_filename=name))
        db_session.commit()
        assert client.get(f"/api/v1/transcripts/{task_uuid}/audio").status_code == 200

        client.delete(DELETE_URL)

        assert client.get(f"/api/v1/history/{task_uuid}").status_code == 200
        assert client.get(f"/api/v1/transcripts/{task_uuid}/audio").status_code == 404

    def test_also_deletes_the_audio_of_a_corrected_task(self, client: TestClient, store: Path,
                                                        db_session: Session):
        task_uuid = uuid.uuid4()
        name = f"{task_uuid}.m4a"
        retain(store, name, 10)
        db_session.add(TranscriptionLog(task_uuid=task_uuid, status="COMPLETED", source_language="zh-TW",
                                        original_filename="meeting.m4a", audio_filename=name))
        db_session.add(TranscriptSegment(task_uuid=task_uuid, seg_key="0000", seq=0, start_sec=0.0,
                                         end_sec=2.0, speaker="S0", text="原始轉錄"))
        db_session.commit()
        corrected = client.patch(f"/api/v1/transcripts/{task_uuid}/segments/0000", json={"text": "校正後"})
        assert corrected.status_code == 200, corrected.text

        assert client.delete(DELETE_URL).json() == {"deleted": 1, "failed": 0}

        assert list(store.iterdir()) == []
        transcript = client.get(f"/api/v1/transcripts/{task_uuid}").json()
        assert transcript["audio_available"] is False
        assert transcript["segments"][0]["text"] == "校正後"

    def test_counts_files_it_could_not_delete(self, client: TestClient, store: Path,
                                              monkeypatch, app_log):
        stuck = retain(store, f"{uuid.uuid4()}.m4a", 10)
        retain(store, f"{uuid.uuid4()}.wav", 10)
        original_unlink = Path.unlink

        def unlink(path, *args, **kwargs):
            if path == stuck:
                raise PermissionError("檔案正在使用中")
            return original_unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", unlink)

        assert client.delete(DELETE_URL).json() == {"deleted": 1, "failed": 1}
        assert list(store.iterdir()) == [stuck]
        assert any(stuck.name in entry for entry in app_log)
