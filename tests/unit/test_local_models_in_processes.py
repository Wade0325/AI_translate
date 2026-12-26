"""用 CPU 時，MOSS 與強制對齊各自在獨立的行程裡跑（#408、#402 Q9）：本機的轉錄流程怎麼用跑模型的行程；以及每段開始前
可用的記憶體不夠時，那一段的進度都帶著提示（#409、Q20）。

``model_process.run`` 換成在同一個行程裡執行的替身（tests/support/run_here.py），模型用 tests/support/fake_local_models.py
的假模組。子行程本身在 tests/integration/test_model_process.py 測；用顯卡照舊在伺服器的行程裡跑。
"""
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
def audio(monkeypatch, tmp_path) -> Path:
    """要轉錄的音檔：轉成的 16 kHz wav 直接給（不跑 ffmpeg；每次轉錄寫一份，轉完會刪掉），模型權重當成都在。"""
    wav = tmp_path / "in_mono16k.wav"

    def to_mono(path, rate):
        wav.write_bytes(synthetic_audio(voiced=[(0.0, 3.0)]))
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

        transcribe(audio, device=gpu(0))

        assert here.names == []


class TestStatusTexts:
    def test_status_says_what_it_is_doing_and_the_log_names_the_models(self, monkeypatch, audio, app_log):
        # 畫面只寫現在在做什麼、轉到哪裡，用了哪個模型在日誌（#420）
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch)
        reports: list[str] = []

        transcribe(audio, reports=reports)

        assert reports == ["準備音檔中", "轉錄中", "轉錄中 0/1 分鐘", "強制對齊中", "強制對齊中 1/1"]
        assert "開始用 MOSS 轉錄與分離說話者" in app_log
        assert "開始用 Qwen3-ForcedAligner 強制對齊 1 個片段" in app_log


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
    def test_a_failed_aligner_leaves_the_segments_with_their_own_times(self, monkeypatch, audio, app_log):
        # 照現在：強制對齊整個失敗時不讓任務失敗，片段沒有逐字時間，進度寫出來
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch, instead={"強制對齊": fail_with(TaskFailedError(
            ErrorCode.LOCAL_NOT_ENOUGH_MEMORY, "跑強制對齊的行程沒有傳回結果就結束了（結束代碼 0xC0000017：記憶體不夠）"))})
        reports: list[str] = []

        result = transcribe(audio, reports=reports)

        assert result["success"] and result["segments"][0]["words"] is None
        assert "強制對齊失敗，改用片段時間" in reports
        assert any("跑強制對齊的行程沒有傳回結果就結束了" in line for line in app_log)  # 原因在日誌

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


LOW_MEMORY_NOTICE = "其他程式佔用了很多記憶體，轉錄可能很慢，關掉一些程式會快一點"
"""#402 Q20 的原文。"""


class Screen:
    """進度與取消物件的另一端（像任務生命週期）：記下每則進度，和那時候設著的提示。"""

    def __init__(self):
        self.notice: str | None = None
        self.reports: list[tuple[str, str | None]] = []
        self.progress = ProgressAndCancel(report=lambda text: self.reports.append((text, self.notice)),
                                          cancel_requested=lambda: False, set_notice=self._set_notice)

    def _set_notice(self, text: str | None) -> None:
        self.notice = text

    def notices_from(self, text: str) -> list[str | None]:
        """從 ``text`` 那一則起，每則進度帶的提示。"""
        texts = [reported for reported, _ in self.reports]
        return [notice for _, notice in self.reports[texts.index(text):]]


def available(monkeypatch, gb: float | None) -> None:
    """每段開始前讀到的可用記憶體是 ``gb``（16 GB 的筆電，Windows 看得到 15.7 GB）。"""
    monkeypatch.setattr(cpu, "memory", lambda: cpu.Memory(15.7, gb))


def transcribe_on(screen: Screen, audio: Path, device=CPU) -> dict:
    return asr.transcribe_with_local_models(audio, "ja", screen.progress, model=weights.MOSS_ALIGN, device=device)


class TestLowMemoryNotice:
    """每段開始前（起 MOSS 的行程之前）可用的記憶體低於 6.5 GB 時，那一段轉錄的整段期間都提示，照樣轉（#409）：畫面只
    顯示最新一則進度，只報一次會被下一則蓋掉。"""

    def test_every_progress_of_the_chunk_carries_the_notice_from_the_start_of_moss(self, monkeypatch, audio):
        fake.install(monkeypatch, gpus=0)
        run_here(monkeypatch)
        available(monkeypatch, 4.0)
        screen = Screen()

        result = transcribe_on(screen, audio)

        assert result["success"] and result["segments"][0]["words"]  # 照樣轉完
        assert screen.reports[0] == ("準備音檔中", None)
        # 強制對齊的行程送回來的進度（「強制對齊中 1/1」）也帶著
        notices = screen.notices_from("轉錄中")
        assert "強制對齊中 1/1" in [text for text, _ in screen.reports]
        assert notices == [LOW_MEMORY_NOTICE] * len(notices)
        # 這一段結束就拿掉：分段轉錄的下一段、對齊各段的說話者都不帶
        assert screen.notice is None

    def test_the_log_does_not_round_the_available_memory_up_to_the_threshold(self, monkeypatch, audio):
        # 可用 6.47 GB：四捨五入會寫成「可用的記憶體 6.5 GB，低於 6.5 GB」，自相矛盾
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
        # 顯卡的模型在顯卡記憶體裡，不看這台電腦的記憶體
        fake.install(monkeypatch, gpus=1)
        available(monkeypatch, 4.0)
        screen = Screen()

        transcribe_on(screen, audio, device=gpu(0))

        assert [notice for _, notice in screen.reports] == [None] * len(screen.reports)

    def test_each_chunk_looks_again(self, monkeypatch, audio):
        # 分段轉錄的每一段（含接續段）都經過這裡：前一段不夠、這一段夠了就不再提示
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
