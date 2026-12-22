"""用 CPU 時，MOSS 與強制對齊各自在獨立的行程裡跑（#408、#402 Q9）：本機的轉錄流程怎麼用跑模型的行程。

``model_process.run`` 換成在同一個行程裡執行的替身（tests/support/run_here.py），模型用 tests/support/fake_local_models.py
的假模組。子行程本身在 tests/integration/test_model_process.py 測；用顯卡照舊在伺服器的行程裡跑。
"""
from pathlib import Path

import pytest

from app.core.error_codes import ErrorCode, TaskFailedError
from app.exceptions import TranscriptionCancelledError
from app.provider.base import ProgressAndCancel
from app.transcription.local import asr, model_process, weights
from app.transcription.local.device import CPU, FIRST_GPU
from tests.support import fake_local_models as fake
from tests.support.run_here import RunHere
from tests.support.synthetic_audio import synthetic_audio


@pytest.fixture
def audio(monkeypatch, tmp_path) -> Path:
    """要轉錄的音檔：轉成的 16 kHz wav 直接給（不跑 ffmpeg），模型權重當成都在。"""
    wav = tmp_path / "in_mono16k.wav"
    wav.write_bytes(synthetic_audio(voiced=[(0.0, 3.0)]))
    monkeypatch.setattr(asr, "_to_mono", lambda path, rate: wav)
    monkeypatch.setattr(weights, "repo_is_ready", lambda repo: True)
    monkeypatch.setattr(weights, "resolve_repo", lambda repo: str(tmp_path / repo))
    return tmp_path / "in.m4a"


def run_here(monkeypatch, **kwargs) -> RunHere:
    here = RunHere(**kwargs)
    monkeypatch.setattr(model_process, "run", here)
    return here


def transcribe(audio: Path, device=CPU, reports: list | None = None) -> dict:
    progress = ProgressAndCancel(report=(reports.append if reports is not None else lambda text: None),
                                 cancel_requested=lambda: False)
    return asr.transcribe_with_local_models(audio, "ja", progress, model=weights.MOSS_ALIGN, device=device)


class TestEachModelInItsOwnProcess:
    def test_moss_runs_first_and_then_the_aligner_each_in_its_own_process(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=0)
        here = run_here(monkeypatch)

        result = transcribe(audio)

        # 一次只有一個模型在記憶體裡：MOSS 的行程結束才起強制對齊的行程
        assert here.names == ["MOSS", "強制對齊"]
        assert result["segments"][0]["text"] == "おはよう。" and result["segments"][0]["words"]

    def test_without_segments_no_aligner_process_starts(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=0)
        monkeypatch.setattr(fake, "MOSS_TEXT", "")
        here = run_here(monkeypatch)

        transcribe(audio)

        assert here.names == ["MOSS"]
        assert calls.aligner is None

    def test_on_the_gpu_both_models_run_in_the_server_process(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=1)
        here = run_here(monkeypatch)

        transcribe(audio, device=FIRST_GPU)

        assert here.names == []


class TestPriorityIsLoweredAfterLoading:
    """跑模型的行程載入完模型才調低優先順序（#404）：MOSS 在讀整段錄音（prepare_inputs）之前，強制對齊在第一個片段之前。"""

    def test_moss_says_it_is_loaded_before_reading_the_audio(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=0)
        seen = {}
        run_here(monkeypatch, on_loaded=lambda name: seen.setdefault(
            name, (calls.moss is not None, calls.moss_inputs is None)))

        transcribe(audio)

        assert seen["MOSS"] == (True, True)  # 模型載入了、還沒準備輸入

    def test_the_aligner_says_it_is_loaded_before_the_first_segment(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=0)
        seen = {}
        run_here(monkeypatch, on_loaded=lambda name: seen.setdefault(
            name, (calls.aligner is not None, len(calls.aligner_inputs))))

        transcribe(audio)

        assert seen["強制對齊"] == (True, 0)


def fail_with(error: BaseException):
    def instead(job):
        raise error
    return instead


class TestWhenTheAlignerProcessDoesNotFinish:
    def test_a_failed_aligner_leaves_the_segments_with_their_own_times(self, monkeypatch, audio):
        # 照現在：強制對齊整個失敗時不讓任務失敗，片段沒有逐字時間，進度寫出來
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch, instead={"強制對齊": fail_with(TaskFailedError(
            ErrorCode.LOCAL_NOT_ENOUGH_MEMORY, "跑強制對齊的行程沒有傳回結果就結束了（結束代碼 0xC0000017：記憶體不夠）"))})
        reports: list[str] = []

        result = transcribe(audio, reports=reports)

        assert result["success"] and result["segments"][0]["words"] is None
        assert "本機模型：強制對齊不可用，改以片段為單位輸出（詳見日誌）" in reports

    def test_cancelling_during_alignment_is_passed_on(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch, instead={"強制對齊": fail_with(TranscriptionCancelledError())})

        with pytest.raises(TranscriptionCancelledError):
            transcribe(audio)

    def test_closing_the_app_during_alignment_is_passed_on(self, monkeypatch, audio):
        # 不然關 app 時正在對齊的任務會被記成完成、卻沒有逐字時間
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch, instead={"強制對齊": fail_with(TaskFailedError(
            ErrorCode.INTERRUPTED, "應用程式正在關閉，跑強制對齊的行程結束了"))})

        with pytest.raises(TaskFailedError) as caught:
            transcribe(audio)

        assert caught.value.failure.code == ErrorCode.INTERRUPTED

    def test_the_scratch_audio_of_an_ended_aligner_is_removed(self, monkeypatch, audio, tmp_path):
        # 強制對齊的行程把每一段寫成暫存的 wav，行程被結束時來不及刪：伺服器這邊刪，錄音的片段不留在使用者的電腦上
        fake.install(monkeypatch, gpus=0)

        def ended_while_writing(job):
            (tmp_path / "in_mono16k_align.wav").write_bytes(b"RIFF")
            raise TranscriptionCancelledError()

        run_here(monkeypatch, instead={"強制對齊": ended_while_writing})

        with pytest.raises(TranscriptionCancelledError):
            transcribe(audio)

        assert sorted(path.name for path in tmp_path.iterdir() if path.suffix == ".wav") == []
