from pathlib import Path

import pytest

from app.core.error_codes import ErrorCode, TaskFailedError
from app.exceptions import TranscriptionCancelledError
from app.provider.base import ProgressAndCancel
from app.transcription.local import asr, cpu, model_process, weights
from app.transcription.local.device import CPU, gpu
from tests.support import fake_local_models as fake
from tests.support.run_here import RunHere
from tests.support.synthetic_audio import synthetic_audio


@pytest.fixture
def length() -> float:
    return 3.0


@pytest.fixture
def audio(monkeypatch, tmp_path, length) -> Path:
    wav = tmp_path / "in_mono16k.wav"

    def to_mono(path, rate):
        wav.write_bytes(synthetic_audio(voiced=[(0.0, 3.0)], length=length))
        return wav

    monkeypatch.setattr(asr, "_to_mono", to_mono)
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

        transcribe(audio, device=gpu(0))

        assert here.names == []


class TestStatusTexts:
    def test_status_says_what_it_is_doing_and_the_log_names_the_models(self, monkeypatch, audio, app_log):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch)
        reports: list[str] = []

        transcribe(audio, reports=reports)

        assert reports == ["準備音檔中", "轉錄中", "轉錄中 0/1 分鐘", "強制對齊中", "強制對齊中 1/1"]
        assert "開始用 MOSS 轉錄與分離說話者" in app_log
        assert "開始用 Qwen3-ForcedAligner 強制對齊 1 個片段" in app_log


class TestHowFarItIs:
    @pytest.mark.parametrize("device, gpus", [(CPU, 0), (gpu(0), 1)], ids=["cpu", "gpu"])
    def test_moss_says_which_second_of_the_audio_it_has_reached(self, monkeypatch, audio, device, gpus):
        fake.install(monkeypatch, gpus=gpus)
        run_here(monkeypatch)
        seconds: list[float] = []

        asr.transcribe_with_local_models(
            audio, "ja", ProgressAndCancel(report=lambda text: None, cancel_requested=lambda: False,
                                           transcribed_to=seconds.append),
            model=weights.MOSS_ALIGN, device=device)

        assert set(seconds) == {0.5}

    @pytest.mark.parametrize("length", [180.0])
    def test_every_segment_moves_the_seconds_and_the_text_still_counts_minutes(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch)
        starts = [5.0 + 10 * number for number in range(18)]
        monkeypatch.setattr(fake, "MOSS_PIECES", [
            piece for start in starts for piece in (f"[{start}][S01]", *["あ"] * 38, f"[{start + 8}]")])
        reports: list[str | float] = []

        asr.transcribe_with_local_models(
            audio, "ja", ProgressAndCancel(report=reports.append, cancel_requested=lambda: False,
                                           transcribed_to=reports.append), model=weights.MOSS_ALIGN, device=CPU)

        assert sorted({seconds for seconds in reports if isinstance(seconds, float)}) == starts
        assert [text for text in reports if isinstance(text, str) and text.startswith("轉錄中")] == [
            "轉錄中", "轉錄中 1/3 分鐘", "轉錄中 2/3 分鐘"]


class TestPriorityIsLoweredAfterLoading:
    def test_moss_says_it_is_loaded_before_reading_the_audio(self, monkeypatch, audio):
        calls = fake.install(monkeypatch, gpus=0)
        seen = {}
        run_here(monkeypatch, on_loaded=lambda name: seen.setdefault(
            name, (calls.moss is not None, calls.moss_inputs is None)))

        transcribe(audio)

        assert seen["MOSS"] == (True, True)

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
    def test_a_failed_aligner_leaves_the_segments_with_their_own_times(self, monkeypatch, audio, app_log):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch, instead={"強制對齊": fail_with(TaskFailedError(
            ErrorCode.LOCAL_NOT_ENOUGH_MEMORY, "跑強制對齊的行程沒有傳回結果就結束了（結束代碼 0xC0000017：記憶體不夠）"))})
        reports: list[str] = []

        result = transcribe(audio, reports=reports)

        assert result["success"] and result["segments"][0]["words"] is None
        assert "強制對齊失敗，改用片段時間" in reports
        assert any("跑強制對齊的行程沒有傳回結果就結束了" in line for line in app_log)

    def test_cancelling_during_alignment_is_passed_on(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch, instead={"強制對齊": fail_with(TranscriptionCancelledError())})

        with pytest.raises(TranscriptionCancelledError):
            transcribe(audio)

    def test_closing_the_app_during_alignment_is_passed_on(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch, instead={"強制對齊": fail_with(TaskFailedError(
            ErrorCode.INTERRUPTED, "應用程式正在關閉，跑強制對齊的行程結束了"))})

        with pytest.raises(TaskFailedError) as caught:
            transcribe(audio)

        assert caught.value.failure.code == ErrorCode.INTERRUPTED

    def test_the_scratch_audio_of_an_ended_aligner_is_removed(self, monkeypatch, audio, tmp_path):
        fake.install(monkeypatch, gpus=0)

        def ended_while_writing(job):
            (tmp_path / "in_mono16k_align.wav").write_bytes(b"RIFF")
            raise TranscriptionCancelledError()

        run_here(monkeypatch, instead={"強制對齊": ended_while_writing})

        with pytest.raises(TranscriptionCancelledError):
            transcribe(audio)

        assert sorted(path.name for path in tmp_path.iterdir() if path.suffix == ".wav") == []


LOW_MEMORY_NOTICE = "其他程式佔用了很多記憶體，轉錄可能很慢，關掉一些程式會快一點"


class Screen:
    def __init__(self):
        self.notice: str | None = None
        self.reports: list[tuple[str, str | None]] = []
        self.progress = ProgressAndCancel(report=lambda text: self.reports.append((text, self.notice)),
                                          cancel_requested=lambda: False, set_notice=self._set_notice)

    def _set_notice(self, text: str | None) -> None:
        self.notice = text

    def notices_from(self, text: str) -> list[str | None]:
        texts = [reported for reported, _ in self.reports]
        return [notice for _, notice in self.reports[texts.index(text):]]


def available(monkeypatch, gb: float | None) -> None:
    monkeypatch.setattr(cpu, "memory", lambda: cpu.Memory(15.7, gb))


def transcribe_on(screen: Screen, audio: Path, device=CPU) -> dict:
    return asr.transcribe_with_local_models(audio, "ja", screen.progress, model=weights.MOSS_ALIGN, device=device)


class TestLowMemoryNotice:
    def test_every_progress_of_the_chunk_carries_the_notice_from_the_start_of_moss(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch)
        available(monkeypatch, 4.0)
        screen = Screen()

        result = transcribe_on(screen, audio)

        assert result["success"] and result["segments"][0]["words"]
        assert screen.reports[0] == ("準備音檔中", None)
        notices = screen.notices_from("轉錄中")
        assert "強制對齊中 1/1" in [text for text, _ in screen.reports]
        assert notices == [LOW_MEMORY_NOTICE] * len(notices)
        assert screen.notice is None

    def test_the_log_does_not_round_the_available_memory_up_to_the_threshold(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch)
        available(monkeypatch, 6.47)
        logged = []
        monkeypatch.setattr(asr.logger, "info", logged.append)

        transcribe_on(Screen(), audio)

        assert [line for line in logged if line.startswith("可用的記憶體")] == [
            "可用的記憶體 6.4 GB，低於 6.5 GB：提示其他程式佔用了很多記憶體，照樣轉"]

    @pytest.mark.parametrize("gb", [8.0, 6.5, None], ids=["enough", "exactly-6.5", "unknown"])
    def test_with_enough_memory_or_when_it_cannot_be_read_there_is_no_notice(self, monkeypatch, audio, gb):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch)
        available(monkeypatch, gb)
        screen = Screen()

        transcribe_on(screen, audio)

        assert [notice for _, notice in screen.reports] == [None] * len(screen.reports)

    def test_on_the_gpu_there_is_no_notice(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=1)
        available(monkeypatch, 4.0)
        screen = Screen()

        transcribe_on(screen, audio, device=gpu(0))

        assert [notice for _, notice in screen.reports] == [None] * len(screen.reports)

    def test_each_chunk_looks_again(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch)
        screen = Screen()
        available(monkeypatch, 4.0)
        transcribe_on(screen, audio)
        before = len(screen.reports)

        available(monkeypatch, 9.0)
        transcribe_on(screen, audio)

        assert [notice for _, notice in screen.reports[before:]] == [None] * (len(screen.reports) - before)

    @pytest.mark.parametrize("error", [TranscriptionCancelledError(), TaskFailedError(
        ErrorCode.LOCAL_NOT_ENOUGH_MEMORY, "跑 MOSS 的行程沒有傳回結果就結束了（結束代碼 0xC0000017：記憶體不夠）")],
        ids=["cancelled", "failed"])
    def test_the_notice_is_taken_away_when_the_chunk_does_not_finish(self, monkeypatch, audio, error):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch, instead={"MOSS": fail_with(error)})
        available(monkeypatch, 4.0)
        screen = Screen()

        with pytest.raises(type(error)):
            transcribe_on(screen, audio)

        assert screen.notices_from("轉錄中")[0] == LOW_MEMORY_NOTICE
        assert screen.notice is None
