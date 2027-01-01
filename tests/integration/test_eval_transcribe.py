import builtins
import hashlib
import json
import os
import subprocess
import sys
import textwrap
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.provider.base import DEFAULT_QUEUE
from app.transcription.local import cpu, model_process
from tests.support import fake_model_work
from tests.support.fake_provider import FAKE_MODEL, Fail
from tests.support.synthetic_audio import synthetic_audio
from tools.eval import cli, lrc

ROOT = Path(__file__).resolve().parents[2]

LINES = [(0.0, 1.5, 0, "第一句測試"), (3.0, 4.0, 1, "第二句測試")]


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "meeting.wav"
    path.write_bytes(synthetic_audio())
    return path


@pytest.fixture(autouse=True)
def visible_gpus(monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES")


@pytest.fixture
def no_prompt(monkeypatch):
    def refuse(*_):
        raise AssertionError("加了 --yes 還在等使用者確認")
    monkeypatch.setattr(builtins, "input", refuse)


def _run(audio, out, *extra):
    return cli.main(["transcribe", "--audio", str(audio), "--provider", "fake",
                     "--model", FAKE_MODEL, "--language", "zh-TW", "--out", str(out), *extra])


def _git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, encoding="utf-8",
                          check=True).stdout.strip()


def test_writes_the_transcript_on_the_original_timeline(fake, uploads, audio, tmp_path, no_prompt):
    fake.script = [LINES]
    out = tmp_path / "out"

    assert _run(audio, out, "--yes") == 0

    transcript = lrc.read(out / "meeting.lrc")
    assert [(line.seconds, line.speaker, line.text) for line in transcript.lines] == [
        (0.0, "S0", "第一句測試"), (pytest.approx(5.4), "S1", "第二句測試")]
    assert b"\r" not in (out / "meeting.lrc").read_bytes()
    assert fake.durations == [pytest.approx(7.2, abs=0.05)]
    assert list(uploads.iterdir()) == []
    assert fake.released == 1


def test_chinese_transcript_is_written_as_the_engine_wrote_it(
        fake, uploads, audio, tmp_path, no_prompt):
    fake.script = [[(0.0, 1.5, 0, "我们开会"), (3.0, 4.0, 1, "台湾的软件")]]
    out = tmp_path / "out"

    assert _run(audio, out, "--yes") == 0

    assert [line.text for line in lrc.read(out / "meeting.lrc").lines] == ["我们开会", "台湾的软件"]


def test_removes_silence_from_other_formats_in_a_fresh_data_folder(fake, tmp_path, monkeypatch,
                                                                   no_prompt):
    from app.core.config import get_settings

    settings = get_settings()
    data = tmp_path / "fresh-data"
    monkeypatch.setattr(settings, "temp_uploads_dir", str(data / "temp_uploads"))
    monkeypatch.setattr(settings, "audio_store_dir", str(data / "audio_store"))
    monkeypatch.setattr(settings, "vad_artifacts_dir", str(data / "vad_artifacts"))
    audio = tmp_path / "meeting.flac"
    audio.write_bytes(synthetic_audio("FLAC"))
    fake.script = [LINES]

    assert _run(audio, tmp_path / "out", "--yes") == 0

    assert fake.durations == [pytest.approx(7.2, abs=0.05)]
    assert list((data / "temp_uploads").iterdir()) == []


def test_manifest_records_the_run_without_any_transcript_text(fake, uploads, audio, tmp_path,
                                                             no_prompt):
    fake.script = [LINES]
    out = tmp_path / "out"

    assert _run(audio, out, "--yes") == 0

    text = (out / "meeting.manifest.json").read_text(encoding="utf-8")
    assert "第一句測試" not in text and "第二句測試" not in text
    manifest = json.loads(text)
    assert manifest["request"] == {"provider": "fake", "model": FAKE_MODEL, "language": "zh-TW",
                                   "speaker_count": "auto", "device": None}
    assert manifest["audio"] == {
        "file": "meeting.wav",
        "sha256": hashlib.sha256(audio.read_bytes()).hexdigest(),
        "duration_seconds": pytest.approx(12.0, abs=0.05),
    }
    assert manifest["code"] == {"commit": _git("rev-parse", "HEAD"),
                                "dirty": bool(_git("status", "--porcelain"))}
    assert manifest["outputs"] == {"transcript": "meeting.lrc"}

    environment = manifest["environment"]
    assert set(environment["packages"]) == {"torch", "transformers", "moss-transcribe-diarize"}
    assert environment["gpu"] is None
    assert environment["model_revisions"] == {}
    assert environment["settings"] == {
        "remove_silence": True,
        "speech_ratio_skip_threshold": 0.9,
        "single_pass_seconds": 600,
        "long_audio_split_threshold_seconds": 900.0,
        "local_moss_single_pass_max_seconds": 4200.0,
        "split_retry_min_seconds": 180,
    }

    run = manifest["run"]
    assert run["success"] is True and run["error"] is None
    assert run["segments"] == 2
    assert run["peak_vram_gb"] is None
    assert run["peak_vram_allocated_gb"] is None
    assert "processes" not in run
    assert run["rtf"] == pytest.approx(run["seconds"] / manifest["audio"]["duration_seconds"],
                                       abs=1e-4)
    stages = run["stages"]
    assert stages[0]["stage"] == "建立供應商轉接器"
    assert all(stage["seconds"] >= 0 for stage in stages)
    assert sum(stage["seconds"] for stage in stages) == pytest.approx(run["seconds"], abs=0.01)


def test_stages_are_the_status_texts_even_when_the_model_says_which_second_it_has_reached(
        fake, uploads, audio, tmp_path, no_prompt):
    fake.script = [LINES]
    fake.reports = ["轉錄中", 0.5, "轉錄中 0/1 分鐘", 2.0, "強制對齊中 1/2"]
    out = tmp_path / "out"

    assert _run(audio, out, "--yes") == 0

    run = json.loads((out / "meeting.manifest.json").read_text(encoding="utf-8"))["run"]
    assert [stage["stage"] for stage in run["stages"]] == [
        "建立供應商轉接器", "準備中", "分析靜音中", "轉錄中", "轉錄中 #/# 分鐘", "強制對齊中 #/#", "還原時間中"]


def test_progress_counters_fold_into_one_stage():
    from tools.eval.transcribe import FIRST_STAGE, _stages

    reports = [(0.0, FIRST_STAGE), (1.0, "準備音檔中"), (2.0, "轉錄中"), (2.5, "轉錄中 1/3 分鐘"),
               (3.0, "轉錄中 2/3 分鐘"), (5.0, "轉錄中 3/3 分鐘"),
               (6.0, "下載 Qwen3-ForcedAligner 中（約 1.9 GB）"), (6.5, "強制對齊中 1/2"),
               (7.0, "強制對齊中 2/2"), (8.0, "還原時間中")]
    assert _stages(reports, end=8.5) == [
        {"stage": "建立供應商轉接器", "seconds": 1.0},
        {"stage": "準備音檔中", "seconds": 1.0},
        {"stage": "轉錄中", "seconds": 0.5},
        {"stage": "轉錄中 #/# 分鐘", "seconds": 3.5},
        {"stage": "下載 Qwen3-ForcedAligner 中（約 # GB）", "seconds": 0.5},
        {"stage": "強制對齊中 #/#", "seconds": 1.5},
        {"stage": "還原時間中", "seconds": 0.5},
    ]


def test_starts_without_the_scoring_dependencies(tmp_path):
    code = textwrap.dedent(f"""
        import sys
        for name in ("opencc", "rapidfuzz", "pypinyin"):
            sys.modules[name] = None  # import 時拋 ImportError
        from tools.eval import cli
        sys.exit(cli.main(["transcribe", "--audio", {str(tmp_path / "missing.wav")!r},
                           "--language", "zh-TW", "--out", {str(tmp_path / "out")!r}]))
    """)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                          encoding="utf-8", env=env)

    assert done.returncode == 2, done.stderr
    assert "找不到音檔" in done.stderr


def test_peak_vram_comes_from_the_gpu_this_run_used(monkeypatch):
    from tools.eval.transcribe import _peak_vram_gb

    gib = 1024 ** 3
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True,
                                                 max_memory_reserved=lambda: int(5.5 * gib),
                                                 max_memory_allocated=lambda: int(4.25 * gib)))
    monkeypatch.setitem(sys.modules, "torch", torch)

    assert _peak_vram_gb() == 5.5
    assert _peak_vram_gb("max_memory_allocated") == 4.25


def test_asks_to_stop_other_gpu_work_before_starting(fake, uploads, audio, tmp_path, monkeypatch,
                                                     capsys):
    asked = []

    def cancel(prompt=""):
        asked.append(prompt)
        raise EOFError

    monkeypatch.setattr(builtins, "input", cancel)
    out = tmp_path / "out"

    assert _run(audio, out) == 1

    assert asked
    assert "local_worker" in capsys.readouterr().out
    assert fake.opened == 0
    assert not out.exists()


def test_uses_only_the_first_gpu_unless_told_otherwise(fake, uploads, audio, tmp_path, no_prompt):
    fake.script = [LINES]

    assert _run(audio, tmp_path / "out", "--yes") == 0

    assert os.environ["CUDA_VISIBLE_DEVICES"] == "0"


def test_the_device_is_the_same_option_as_on_the_transcription_page(fake, uploads, audio, tmp_path, no_prompt):
    fake.script = [LINES]
    out = tmp_path / "out"

    assert _run(audio, out, "--yes", "--device", "cpu") == 0

    assert fake.devices == ["cpu"]
    assert json.loads((out / "meeting.manifest.json").read_text(encoding="utf-8"))["request"]["device"] == "cpu"


def test_a_chosen_card_is_the_only_one_left_visible(fake, uploads, audio, tmp_path, no_prompt):
    fake.script = [LINES]
    card = "GPU-c4a26d6e-f99e-efda-2728-7682d6d22d21"

    assert _run(audio, tmp_path / "out", "--yes", "--device", card) == 0

    assert os.environ["CUDA_VISIBLE_DEVICES"] == card
    assert fake.devices == [card]


def test_a_cuda_visible_devices_set_by_the_user_is_kept(fake, uploads, audio, tmp_path, no_prompt, monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1")
    fake.script = [LINES]

    assert _run(audio, tmp_path / "out", "--yes", "--device", "GPU-c4a26d6e-f99e-efda-2728-7682d6d22d21") == 0

    assert os.environ["CUDA_VISIBLE_DEVICES"] == "1"


def test_on_the_cpu_it_does_not_ask_about_gpu_work_or_hide_gpus(fake, uploads, audio, tmp_path, no_prompt,
                                                                 capsys):
    fake.script = [LINES]

    assert _run(audio, tmp_path / "out", "--device", "cpu") == 0

    assert "local_worker" not in capsys.readouterr().out
    assert "CUDA_VISIBLE_DEVICES" not in os.environ


def test_on_the_cpu_no_gpu_memory_is_recorded(fake, uploads, audio, tmp_path, no_prompt, monkeypatch):
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True, max_memory_reserved=lambda: 0,
                                                 max_memory_allocated=lambda: 0))
    monkeypatch.setitem(sys.modules, "torch", torch)
    fake.script = [LINES]
    out = tmp_path / "out"

    assert _run(audio, out, "--yes", "--device", "cpu") == 0

    run = json.loads((out / "meeting.manifest.json").read_text(encoding="utf-8"))["run"]
    assert (run["peak_vram_gb"], run["peak_vram_allocated_gb"]) == (None, None)


def test_on_the_cpu_each_model_process_is_recorded(fake, uploads, audio, tmp_path, no_prompt, monkeypatch):
    fake_model_work.give_children_a_fake_torch(tmp_path / "child_modules", monkeypatch)
    monkeypatch.setattr(cpu, "transcription_plan", lambda: cpu.ThreadPlan(threads=3))
    transcribe = fake.transcribe

    def with_a_model_process(audio_path, request, progress):
        model_process.run(fake_model_work.allocate, {"mb": 1, "seconds": 0.2}, progress, name="MOSS")
        return transcribe(audio_path, request, progress)

    monkeypatch.setattr(fake, "transcribe", with_a_model_process)
    fake.script = [LINES]
    out = tmp_path / "out"

    assert _run(audio, out, "--yes", "--device", "cpu") == 0

    [moss] = json.loads((out / "meeting.manifest.json").read_text(encoding="utf-8"))["run"]["processes"]
    assert (moss["name"], moss["succeeded"], moss["threads"]) == ("MOSS", True, 3)
    assert set(moss) == {"name", "succeeded", "seconds", "threads", "peak_private_working_set_gb",
                         "peak_working_set_gb", "peak_commit_gb"}


def test_refuses_more_than_one_gpu(fake, uploads, audio, tmp_path, monkeypatch, capsys, no_prompt):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0,1")
    out = tmp_path / "out"

    assert _run(audio, out, "--yes") == 2

    assert "一張" in capsys.readouterr().err
    assert fake.opened == 0
    assert not out.exists()


@pytest.mark.parametrize("speakers, expected", [
    (None, ["S0", "S1", "S2", "S3"]),
    ("2", ["S0", "S1", "S0", "S1"]),
])
def test_speaker_count_is_used_and_recorded(fake, uploads, embedder, tmp_path, no_prompt, speakers,
                                            expected):
    fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False,
                                      converge_to_speaker_count=True)
    fake.script = [[(0.0, 10.0, 0, "一"), (12.0, 22.0, 1, "二"), (24.0, 34.0, 2, "三"),
                    (36.0, 47.0, 3, "四")]]
    audio = tmp_path / "turns.wav"
    audio.write_bytes(synthetic_audio(voiced=[(0.0, 10.0, 440), (12.0, 22.0, 660), (24.0, 34.0, 440),
                                              (36.0, 47.0, 660)]))
    out = tmp_path / "out"

    assert _run(audio, out, "--yes", *(["--speakers", speakers] if speakers else [])) == 0

    assert [line.speaker for line in lrc.read(out / "turns.lrc").lines] == expected
    manifest = json.loads((out / "turns.manifest.json").read_text(encoding="utf-8"))
    assert manifest["request"]["speaker_count"] == (int(speakers) if speakers else "auto")


@pytest.mark.parametrize("speakers", ["0", "9", "two"])
def test_refuses_a_speaker_count_the_screen_does_not_offer(audio, tmp_path, capsys, no_prompt, speakers):
    with pytest.raises(SystemExit):
        _run(audio, tmp_path / "out", "--yes", "--speakers", speakers)

    assert "--speakers" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_failed_transcription_writes_only_the_manifest(fake, uploads, audio, tmp_path, no_prompt):
    fake.script = [Fail("假供應商：顯存不足")]
    out = tmp_path / "out"

    assert _run(audio, out, "--yes") == 1

    assert not (out / "meeting.lrc").exists()
    run = json.loads((out / "meeting.manifest.json").read_text(encoding="utf-8"))["run"]
    assert run["success"] is False
    assert "顯存不足" in run["error"]


def test_transcribes_models_the_screen_does_not_list(fake, uploads, audio, tmp_path, no_prompt):
    fake.info = replace(fake.info, hidden_models=frozenset({FAKE_MODEL}))
    fake.script = [list(LINES)]
    out = tmp_path / "out"

    assert _run(audio, out, "--yes") == 0

    manifest = json.loads((out / "meeting.manifest.json").read_text(encoding="utf-8"))
    assert manifest["request"]["model"] == FAKE_MODEL
    assert (out / "meeting.lrc").exists()


def test_unknown_model_lists_the_hidden_models_too(fake, audio, tmp_path, capsys, no_prompt):
    fake.info = replace(fake.info, hidden_models=frozenset({FAKE_MODEL}))
    out = tmp_path / "out"

    assert cli.main(["transcribe", "--audio", str(audio), "--provider", "fake",
                     "--model", "no-such-model", "--language", "zh-TW", "--out", str(out),
                     "--yes"]) == 2

    assert f"可以用的有：{FAKE_MODEL}" in capsys.readouterr().err
    assert fake.opened == 0


def test_refuses_providers_that_need_an_api_key(audio, tmp_path, capsys, no_prompt):
    out = tmp_path / "out"

    assert cli.main(["transcribe", "--audio", str(audio), "--provider", "google",
                     "--language", "zh-TW", "--out", str(out), "--yes"]) == 2

    assert "API 金鑰" in capsys.readouterr().err
    assert not out.exists()


def test_keeps_earlier_outputs(fake, uploads, audio, tmp_path, capsys, no_prompt):
    out = tmp_path / "out"
    out.mkdir()
    (out / "meeting.lrc").write_text("上一次的結果", encoding="utf-8")

    assert _run(audio, out, "--yes") == 2

    assert (out / "meeting.lrc").read_text(encoding="utf-8") == "上一次的結果"
    assert "meeting.lrc" in capsys.readouterr().err
    assert fake.opened == 0


def test_never_writes_into_the_reference_folder(fake, uploads, audio, tmp_path, monkeypatch,
                                                capsys, no_prompt):
    lab = tmp_path / "lab"
    references = lab / "data" / "eval"
    references.mkdir(parents=True)
    monkeypatch.setenv("AIT_LAB_DIR", str(lab))

    assert _run(audio, references, "--yes") == 2

    assert list(references.iterdir()) == []
    assert "標準答案" in capsys.readouterr().err


def test_a_local_model_keeps_the_computer_awake_while_transcribing(
        fake, uploads, audio, tmp_path, no_prompt, system_power):
    fake.script = [LINES]
    fake.examine = lambda path: system_power.awake

    assert _run(audio, tmp_path / "out", "--yes") == 0

    assert fake.examined == [True]
    system_power.end_grace()
    assert (system_power.awake, len(system_power.reasons), system_power.withdrawn) == (False, 1, 1)


def test_a_provider_that_is_not_local_does_not_keep_the_computer_awake(
        fake, uploads, audio, tmp_path, no_prompt, system_power):
    fake.model_capabilities = replace(fake.model_capabilities, queue=DEFAULT_QUEUE)
    fake.script = [LINES]

    assert _run(audio, tmp_path / "out", "--yes") == 0

    assert system_power.reasons == []


def test_a_failed_transcription_still_withdraws_the_request(
        fake, uploads, audio, tmp_path, no_prompt, system_power):
    fake.script = [Fail("假供應商：顯存不足")]

    assert _run(audio, tmp_path / "out", "--yes") == 1

    system_power.end_grace()
    assert (system_power.awake, len(system_power.reasons), system_power.withdrawn) == (False, 1, 1)
