import pytest

from app.services import diagnostics


@pytest.mark.parametrize(("system", "reported", "version", "expected"), [
    ("Windows", "10", "10.0.22000", "11"),
    ("Windows", "10", "10.0.26100", "11"),
    ("Windows", "10", "10.0.19045", "10"),
    ("Windows", "11", "10.0.26100", "11"),
    ("Windows", "10", "10.0", "10"),
    ("Linux", "6.8.0-45-generic", "#45-Ubuntu SMP", "6.8.0-45-generic"),
])
def test_release(system, reported, version, expected):
    assert diagnostics.release(system, reported, version) == expected


@pytest.mark.parametrize(("output", "expected"), [
    ("ffmpeg version n7.1.1-20250101 Copyright (c) 2000-2025 the FFmpeg developers\n"
     "built with gcc 14.2.0\nconfiguration: --enable-shared\n", "n7.1.1-20250101"),
    ("ffmpeg version 6.1.1-3ubuntu5 Copyright (c) 2000-2023 the FFmpeg developers\n",
     "6.1.1-3ubuntu5"),
    ("something else\n", None),
    ("ffmpeg version", None),
    (None, None),
])
def test_ffmpeg_version(monkeypatch, output, expected):
    monkeypatch.setattr(diagnostics, "command_output", lambda *command: output)

    assert diagnostics.ffmpeg_version() == expected


def test_free_space_of_a_missing_folder(tmp_path):
    assert diagnostics.free_space(tmp_path / "not-there") == "讀不到"
