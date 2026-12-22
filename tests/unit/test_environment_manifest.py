"""轉錄環境的描述（#37）：評測的 manifest 記下它，任務開始轉錄時也記進任務紀錄（#343）。"""
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.core.config import get_settings
from app.core.version import APP_VERSION
from app.transcription.local import weights
from app.services import environment_manifest
from tests.support import fake_cpu
from tests.support.fake_torch import NO_DEVICE, RTX_4080, FakeCard, fake_torch

GEMINI_MODEL = "gemini-4-hydrogen"


def test_local_models_record_their_pinned_weight_revisions():
    described = environment_manifest.describe("local", weights.MOSS_ALIGN)

    assert described["model_revisions"] == {
        weights.MOSS_MODEL_ID: weights.REPO_REVISIONS[weights.MOSS_MODEL_ID],
        weights.ALIGNER_MODEL_ID: weights.REPO_REVISIONS[weights.ALIGNER_MODEL_ID],
        # 分段轉錄時對齊說話者編號的 CAM++（#93）：換了它，分段轉錄的說話者編號可能不同
        weights.CAMPPLUS_MODEL_ID: weights.REPO_REVISIONS[weights.CAMPPLUS_MODEL_ID],
    }
    # 本機的模型都不去靜音（#95）；單次長度的上限照模型能力
    assert described["settings"]["remove_silence"] is False
    assert described["settings"]["single_pass_seconds"] > 0


def _one_gpu(monkeypatch, nvidia_smi):
    """一張 16 GB 的顯卡；``nvidia_smi`` 是 nvidia-smi 回報的驅動版本（None 是問不到）。"""
    fake_torch(monkeypatch, card=RTX_4080)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setattr(weights, "command_output", lambda *command: (
        nvidia_smi if command[0] == "nvidia-smi" else None))


def test_records_the_gpu_this_run_can_see(monkeypatch):
    _one_gpu(monkeypatch, "576.02\n")

    described = environment_manifest.describe("local", weights.MOSS_ALIGN)

    # 換了驅動，同一段音檔可能轉出不同的結果：基準與 PR 的驅動要相同才比（#276）
    assert described["gpu"] == {"name": "NVIDIA GeForce RTX 4080 SUPER", "vram_gb": 16.0,
                                "driver": "576.02", "cuda_visible_devices": "0"}
    # 用顯卡時記的和加上裝置之前完全相同：舊的顯卡基準照樣能比（docs/adr/0009）
    assert "cpu" not in described


def test_records_the_card_that_was_chosen(monkeypatch):
    # 好幾張顯卡時記選的那一張（#407），不是第一張
    fake_torch(monkeypatch, cards=[
        FakeCard("NVIDIA GeForce RTX 4090", 24 * 2**30, (8, 9), uuid="4090", pci_bus_id=1),
        FakeCard("NVIDIA GeForce RTX 3060", 12 * 2**30, (8, 6), uuid="3060", pci_bus_id=2)])
    monkeypatch.setattr(weights, "command_output", lambda *command: "576.02\n" if command[0] == "nvidia-smi" else None)

    described = environment_manifest.describe("local", weights.MOSS_ALIGN, "GPU-3060")

    assert (described["gpu"]["name"], described["gpu"]["vram_gb"]) == ("NVIDIA GeForce RTX 3060", 12.0)


def test_a_cpu_run_records_the_cpu_threads_precision_and_single_pass_length(monkeypatch):
    # 有顯卡的電腦選 CPU：記用的 CPU，不記沒用到的顯卡；兩套 CPU 環境（型號、執行緒數、精度、切法）才分得出來
    _one_gpu(monkeypatch, "576.02\n")

    described = environment_manifest.describe("local", weights.MOSS_ALIGN, "cpu")

    assert described["gpu"] is None
    # 執行緒數是跑模型的行程會用的（#408：效能核心數，tests/conftest.py 的 Test CPU 是 6），不是這個行程的
    # torch.get_num_threads()（假 torch 是 12；app 裡被 Silero 設成 1）
    assert described["cpu"] == {"name": "Test CPU", "threads": fake_cpu.PERFORMANCE_CORES, "dtype": "float32",
                                "single_pass_seconds": 300.0}


def test_without_a_gpu_the_cpu_that_will_be_used_is_recorded(monkeypatch):
    # 沒選裝置、偵測的結果是 CPU（免安裝模式、沒有可用的顯卡）
    monkeypatch.setattr(get_settings(), "app_mode", "standalone")
    fake_torch(monkeypatch, init_error=RuntimeError(NO_DEVICE))

    described = environment_manifest.for_task("local", weights.MOSS_ALIGN)

    assert described["gpu"] is None
    assert described["cpu"]["name"] == "Test CPU"


def test_a_driver_nvidia_smi_cannot_tell_is_recorded_as_none(monkeypatch):
    # summary 把讀不到的驅動當成確認不了相同，不下判定
    _one_gpu(monkeypatch, None)

    assert environment_manifest.describe("local", weights.MOSS_ALIGN)["gpu"]["driver"] is None


@pytest.mark.parametrize("torch", [None, SimpleNamespace(
    cuda=SimpleNamespace(is_available=lambda: False))], ids=["no torch", "no CUDA"])
def test_no_gpu_is_recorded_as_none(monkeypatch, torch):
    monkeypatch.setitem(sys.modules, "torch", torch)

    assert environment_manifest.describe("local", weights.MOSS_ALIGN)["gpu"] is None


def test_package_versions_come_from_the_installed_distributions():
    packages = environment_manifest.describe("local", weights.MOSS_ALIGN)["packages"]

    assert set(packages) == {"torch", "transformers", "moss-transcribe-diarize"}
    for package in packages.values():
        assert set(package) == {"version", "source"}


def test_a_package_from_pypi_has_only_a_version():
    assert environment_manifest.package("pytest") == {"version": pytest.__version__, "source": None}
    assert environment_manifest.package("no-such-distribution") == {"version": None, "source": None}


def test_a_package_installed_from_an_archive_records_where_it_came_from(tmp_path, monkeypatch):
    # moss-transcribe-diarize 是從固定 commit 的壓縮檔安裝的（requirements-standalone.txt），版本號
    # 看不出是哪個 commit；pip 把來源記在 direct_url.json（PEP 610）
    url = "https://github.com/OpenMOSS/MOSS-Transcribe-Diarize/archive/e3bdd93.zip"
    info = tmp_path / "fake_archive_package-0.1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: fake-archive-package\nVersion: 0.1.0\n", encoding="utf-8")
    (info / "direct_url.json").write_text(f'{{"url": "{url}", "archive_info": {{}}}}',
                                          encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))

    assert environment_manifest.package("fake-archive-package") == {"version": "0.1.0",
                                                                     "source": url}


# ─── 任務記下的轉錄環境（#343）──────────────────────────────────────────────────

def test_a_local_task_records_the_app_version_model_gpu_and_pinned_revisions(monkeypatch):
    _one_gpu(monkeypatch, "576.02\n")

    recorded = environment_manifest.for_task("local", weights.MOSS_ALIGN)

    assert (recorded["app_version"], recorded["provider"], recorded["model"]) == (
        APP_VERSION, "local", weights.MOSS_ALIGN)
    # 其他照評測的 manifest 記：同一份描述，不另外寫一份
    assert {key: value for key, value in recorded.items()
            if key not in ("app_version", "provider", "model")} == environment_manifest.describe(
        "local", weights.MOSS_ALIGN)
    assert recorded["model_revisions"][weights.MOSS_MODEL_ID] == weights.REPO_REVISIONS[
        weights.MOSS_MODEL_ID]
    assert recorded["gpu"]["driver"] == "576.02"


def test_a_gemini_task_records_the_model_name_without_asking_torch_about_the_gpu(monkeypatch):
    # Gemini 的任務不初始化 CUDA：免安裝模式裡 torch 和 Gemini 的任務在同一個行程
    torch = MagicMock()
    monkeypatch.setitem(sys.modules, "torch", torch)

    recorded = environment_manifest.for_task("google", GEMINI_MODEL)

    assert (recorded["app_version"], recorded["provider"], recorded["model"]) == (
        APP_VERSION, "google", GEMINI_MODEL)
    assert recorded["gpu"] is None
    assert recorded["model_revisions"] == {}  # 雲端模型的版本由供應商決定，沒有可以釘住的 revision
    assert torch.cuda.mock_calls == []


def test_a_torch_that_fails_to_load_is_recorded_as_no_gpu(monkeypatch):
    # torch 載入 DLL 失敗時丟 OSError（weights.detect_gpus 也這樣接）：只是顯卡記成 None，其他照記，
    # 任務的轉錄環境不會因此整份記不下
    import builtins

    real_import = builtins.__import__

    def failing_import(name, *args, **kwargs):
        if name == "torch":
            raise OSError(22, "找不到指定的模組。 Error loading c10.dll")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "torch", raising=False)
    monkeypatch.setattr(builtins, "__import__", failing_import)

    recorded = environment_manifest.for_task("local", weights.MOSS_ALIGN)

    assert recorded["gpu"] is None
    assert recorded["model_revisions"]


def test_the_gpu_is_asked_once_per_process(monkeypatch):
    # nvidia-smi 是子行程：同一個行程的任務沿用第一次問到的顯卡與驅動
    _one_gpu(monkeypatch, "576.02\n")
    commands = []
    monkeypatch.setattr(weights, "command_output", lambda *command: commands.append(command) or "576.02")

    first = environment_manifest.for_task("local", weights.MOSS_ALIGN)
    second = environment_manifest.for_task("local", weights.MOSS_ALIGN)

    assert first["gpu"] == second["gpu"]
    assert first["gpu"]["driver"] == "576.02"
    assert [command[0] for command in commands] == ["nvidia-smi"]


def test_the_recorded_environment_reads_back_with_the_model_versions_added():
    # 任務紀錄存 JSON（中文不跳脫）；批次的檔案結果在重啟之後才回來時，從任務紀錄讀回再補記模型版本
    environment = {"app_version": APP_VERSION, "provider": "google", "model": GEMINI_MODEL,
                   "settings": {"說明": "中文照寫"}}

    recorded = environment_manifest.to_record(environment)
    read_back = environment_manifest.from_record(recorded)

    assert "中文照寫" in recorded
    assert read_back == environment
    assert environment_manifest.with_model_versions(read_back, ["gemini-4-hydrogen-001"]) == {
        **environment, "model_versions": ["gemini-4-hydrogen-001"]}
    assert environment_manifest.to_record(None) is None


@pytest.mark.parametrize("recorded", [None, "", "不是 JSON", "[1, 2]"])
def test_an_unreadable_recorded_environment_reads_back_as_none(recorded):
    # 這一欄加上之前的任務沒有記；讀不懂的也當成沒有，任務照樣結束
    assert environment_manifest.from_record(recorded) is None
