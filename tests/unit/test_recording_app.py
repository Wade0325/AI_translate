import json

import pytest

from tools import recording_app


class TestDataDir:
    def test_accepts_a_missing_or_empty_folder(self, tmp_path):
        recording_app.check_data_dir(tmp_path / "not-yet")
        recording_app.check_data_dir(tmp_path)

    def test_refuses_a_folder_that_already_has_data(self, tmp_path):
        (tmp_path / "app.db").write_bytes(b"")

        with pytest.raises(SystemExit, match="不存在或空的資料夾"):
            recording_app.check_data_dir(tmp_path)

    def test_refuses_a_file(self, tmp_path):
        target = tmp_path / "app.db"
        target.write_bytes(b"")

        with pytest.raises(SystemExit, match="不存在或空的資料夾"):
            recording_app.check_data_dir(target)


class TestEnvironment:
    def test_standalone_mode_writes_only_to_the_given_folder(self, tmp_path):
        environ = {"DATABASE_URL": "postgresql://user@localhost/ai_translate", "PATH": "/usr/bin"}

        recording_app.configure_environment(environ, tmp_path / "data", tmp_path / "dist")

        assert environ == {
            "APP_MODE": "standalone",
            "AIT_DATA_DIR": str(tmp_path / "data"),
            "AIT_STATIC_DIR": str(tmp_path / "dist"),
            "PATH": "/usr/bin",
        }


class TestArgs:
    def test_static_and_transcript_are_optional(self):
        args = recording_app.parse_args(["--repo", "r", "--port", "8123", "--data", "d"])

        assert (args.repo, args.port, args.data) == ("r", 8123, "d")
        assert args.static is None
        assert args.transcript is None

    def test_static_points_to_another_build(self):
        args = recording_app.parse_args(
            ["--repo", "r", "--port", "1", "--data", "d", "--static", "work/before-dist"])

        assert args.static == "work/before-dist"

    @pytest.mark.parametrize("missing", ["--repo", "--port", "--data"])
    def test_repo_port_and_data_are_required(self, missing):
        argv = {"--repo": "r", "--port": "1", "--data": "d"}
        del argv[missing]

        with pytest.raises(SystemExit):
            recording_app.parse_args([part for pair in argv.items() for part in pair])


class TestTranscript:
    def test_default_is_a_two_speaker_meeting(self):
        transcript = recording_app.load_transcript(None)

        assert transcript.lines == recording_app.DEFAULT_LINES
        assert {speaker for _, _, speaker, _ in transcript.lines} == {0, 1}
        assert transcript.speaker_probs == {}
        assert transcript.seconds == 0

    def test_default_lines_end_within_the_test_audio(self):
        assert max(end for _, end, _, _ in recording_app.DEFAULT_LINES) <= 20

    def test_reads_lines_speaker_probs_and_seconds(self, tmp_path):
        path = tmp_path / "transcript.json"
        path.write_text(json.dumps({
            "lines": [[0, 2.5, 0, "第一句"], ["3", "4", "2", 5]],
            "speaker_probs": {"S2": {"S2": "0.62", "S0": 0.38}},
            "seconds": "2.5",
        }, ensure_ascii=False), encoding="utf-8")

        transcript = recording_app.load_transcript(path)

        assert transcript.lines == [(0.0, 2.5, 0, "第一句"), (3.0, 4.0, 2, "5")]
        assert transcript.speaker_probs == {"S2": {"S2": 0.62, "S0": 0.38}}
        assert transcript.seconds == 2.5

    def test_lines_fall_back_to_the_default(self, tmp_path):
        path = tmp_path / "transcript.json"
        path.write_text(json.dumps({"speaker_probs": {"S0": {"S0": 1}}}), encoding="utf-8")

        transcript = recording_app.load_transcript(path)

        assert transcript.lines == recording_app.DEFAULT_LINES
        assert transcript.speaker_probs == {"S0": {"S0": 1.0}}
