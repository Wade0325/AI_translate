from pathlib import Path

import pytest

from app.utils.paths import (
    MissingUploadError,
    UnsafeUploadFilenameError,
    existing_upload_path,
    resolve_upload_path,
)


@pytest.fixture
def uploads(tmp_path):
    root = tmp_path / "uploads"
    root.mkdir()
    return root


class TestAcceptsPlainFilename:
    @pytest.mark.parametrize("name", [
        "audio.mp3",
        "會議 紀錄(1).m4a",
        "song..mp3",
        ".hidden.wav",
    ])
    def test_returns_path_inside_uploads(self, uploads, name):
        assert resolve_upload_path(name, uploads) == uploads / name

    def test_keeps_relative_base_unresolved(self, uploads, monkeypatch):
        monkeypatch.chdir(uploads.parent)
        assert resolve_upload_path("a.mp3", Path("uploads")) == Path("uploads") / "a.mp3"


class TestRejectsUnsafeFilename:
    @pytest.mark.parametrize("name", [
        "",
        ".",
        "..",
        "../secret.txt",
        "..\\secret.txt",
        "sub/a.mp3",
        "sub\\a.mp3",
        "/etc/passwd",
        "\\Windows\\win.ini",
        "C:\\Windows\\win.ini",
        "C:/Windows/win.ini",
        "C:secret.txt",          # 磁碟機相對路徑：Windows 上會跳到 C: 的目前目錄
        "\\\\server\\share\\a.mp3",
        "a.mp3\x00.txt",
    ])
    def test_raises(self, uploads, name):
        with pytest.raises(UnsafeUploadFilenameError):
            resolve_upload_path(name, uploads)

    def test_absolute_path_to_existing_file_is_rejected(self, uploads, tmp_path):
        secret = tmp_path / "secret.txt"
        secret.write_text("x")
        with pytest.raises(UnsafeUploadFilenameError):
            resolve_upload_path(str(secret), uploads)

    def test_error_message_is_user_readable(self, uploads):
        with pytest.raises(UnsafeUploadFilenameError) as exc_info:
            resolve_upload_path("../secret.txt", uploads)
        message = str(exc_info.value)
        assert "檔案名稱不合法" in message
        assert str(uploads) not in message


class TestExistingUpload:
    def test_returns_path_of_the_upload(self, uploads):
        (uploads / "a.mp3").write_bytes(b"audio")
        assert existing_upload_path("a.mp3", uploads) == uploads / "a.mp3"

    def test_missing_upload_raises_with_user_readable_message(self, uploads):
        with pytest.raises(MissingUploadError) as exc_info:
            existing_upload_path("gone.mp3", uploads)
        message = str(exc_info.value)
        assert "找不到上傳的檔案" in message
        assert "gone.mp3" not in message
        assert str(uploads) not in message
        assert exc_info.value.filename == "gone.mp3"

    def test_unsafe_filename_is_rejected_before_looking_for_the_file(self, uploads, tmp_path):
        secret = tmp_path / "secret.txt"
        secret.write_text("x")
        with pytest.raises(UnsafeUploadFilenameError):
            existing_upload_path(str(secret), uploads)
