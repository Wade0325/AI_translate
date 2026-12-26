import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "support" / "campplus_structure.py"
NO_TORCH = 3


def test_network_matches_the_weights_file():
    result = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=120)
    if result.returncode == NO_TORCH:
        pytest.skip("沒裝 torch")
    assert result.returncode == 0, result.stdout + result.stderr


class TestFirstUse:
    @pytest.fixture
    def events(self, monkeypatch, tmp_path):
        from unittest.mock import MagicMock

        from app.transcription.local import campplus, weights

        happened: list[str] = []
        monkeypatch.setattr(weights, "resolve_repo",
                            lambda repo: happened.append(f"取得權重 {repo}") or str(tmp_path))
        monkeypatch.setattr(campplus, "_network", MagicMock)
        return happened

    def test_says_it_downloads_the_weights_before_it_does(self, monkeypatch, events):
        from app.transcription.local import campplus, weights

        monkeypatch.setattr(weights, "repo_is_ready", lambda repo: False)

        campplus.CamPlusPlus(events.append)

        assert events == ["下載 CAM++ 中（約 30 MB）", "取得權重 funasr/campplus"]

    def test_says_nothing_when_the_weights_are_already_there(self, monkeypatch, events):
        from app.transcription.local import campplus, weights

        monkeypatch.setattr(weights, "repo_is_ready", lambda repo: True)

        campplus.CamPlusPlus(events.append)

        assert events == ["取得權重 funasr/campplus"]


def test_a_window_past_the_end_of_the_audio_has_no_embedding(tmp_path):
    import numpy as np
    import soundfile as sf

    from app.transcription.local import campplus

    audio = tmp_path / "chunk.wav"
    sf.write(str(audio), np.zeros(16000, dtype="float32"), 16000)
    embedder = object.__new__(campplus.CamPlusPlus)

    assert embedder.embed(audio, [(2.0, 4.0)]) == [None]
