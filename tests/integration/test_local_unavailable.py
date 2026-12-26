import platform

import pytest

from app.core.config import get_settings
from app.core.error_codes import describe
from app.provider import registry
from app.transcription.local import cpu, packages, weights
from tests.support.fake_torch import (
    CARD_UUID,
    DLL_LOAD_FAILED,
    INIT_FAILED,
    NO_DRIVER,
    RTX_4080,
    TOO_OLD,
    fake_torch,
    torch_import_fails,
)

_real_vc_runtime_problem = weights._vc_runtime_problem

READINESS_URL = "/api/v1/setting/local-models/readiness"
TEST_URL = "/api/v1/setting/test"
STATUS_URL = "/api/v1/setting/local-models/status"
DIAGNOSTICS_URL = "/api/v1/diagnostics"


@pytest.fixture(autouse=True)
def windows_standalone(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "app_mode", "standalone")
    monkeypatch.setattr(get_settings(), "data_dir", str(tmp_path))
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(weights, "command_output", lambda *command: "472.12\n")
    monkeypatch.setattr(weights, "_vc_runtime_problem", lambda: None)
    monkeypatch.setattr(weights, "repo_is_ready", lambda repo: True)


def too_little_memory_for_the_cpu(monkeypatch):
    monkeypatch.setattr(cpu, "detect", lambda: cpu.Cpu("Intel Core i5-8250U", memory_gb=8.0))


def task_failure() -> str | None:
    try:
        registry.open_provider("local", "moss-align")
    except weights.LocalNotReady as error:
        return describe(error).detail
    return None


def what_each_page_says(client) -> dict:
    readiness = client.get(READINESS_URL).json()
    status = client.get(STATUS_URL).json()
    test = client.post(TEST_URL, json={"provider": "local", "apiKeys": [], "model": "moss-align"}).json()
    lines = client.get(DIAGNOSTICS_URL).json()["text"].splitlines()
    return {
        "reason": readiness["reason"],
        "readiness": readiness["message"],
        "transcription_page_device": readiness["default_device"],
        "settings": status["local_problem"],
        "settings_device": status["default_device"],
        "test": test["message"],
        "task": task_failure(),
        "diagnostics": next(line for line in lines if line.startswith(("- 顯卡：", "- 裝置："))),
        "diagnostics_device": next(line for line in lines if line.startswith("- 預設裝置：")),
        "torch_error": next((line for line in lines if line.startswith("- PyTorch 的錯誤：")), None),
    }


@pytest.mark.parametrize("cause, reason, problem", [
    (lambda mp: fake_torch(mp, init_error=RuntimeError(NO_DRIVER)), "no_gpu",
     "這台電腦沒有可用的 NVIDIA 顯卡（找不到 NVIDIA 驅動）"),
    (lambda mp: fake_torch(mp, init_error=RuntimeError(TOO_OLD)), "driver_too_old",
     "NVIDIA 顯卡驅動太舊（目前 472.12，需要 572.61 以上）"),
    (lambda mp: fake_torch(mp, init_error=RuntimeError(INIT_FAILED)), "cuda_init_failed",
     "顯卡的 CUDA 初始化失敗"),
], ids=["no_gpu", "driver_too_old", "cuda_init_failed"])
def test_without_a_usable_gpu_every_page_uses_the_cpu(client, monkeypatch, cause, reason, problem):
    cause(monkeypatch)

    said = what_each_page_says(client)

    assert (said["reason"], said["readiness"], said["settings"]) == (None, None, None)
    assert said["transcription_page_device"] == said["settings_device"] == "cpu"
    assert said["test"].startswith("本機已就緒：CPU｜Test CPU，")
    assert said["diagnostics"] == f"- 顯卡：{problem}"
    assert said["diagnostics_device"] == "- 預設裝置：CPU｜Test CPU"
    assert said["torch_error"]


@pytest.mark.parametrize("cause, reason, problem", [
    (lambda mp: fake_torch(mp, init_error=RuntimeError(NO_DRIVER)), "no_gpu",
     "這台電腦沒有可用的 NVIDIA 顯卡（找不到 NVIDIA 驅動）"),
    (lambda mp: fake_torch(mp, init_error=RuntimeError(TOO_OLD)), "driver_too_old",
     "NVIDIA 顯卡驅動太舊（目前 472.12，需要 572.61 以上）"),
    (lambda mp: fake_torch(mp, init_error=RuntimeError(INIT_FAILED)), "cuda_init_failed",
     "顯卡的 CUDA 初始化失敗"),
], ids=["no_gpu", "driver_too_old", "cuda_init_failed"])
def test_when_the_cpu_cannot_take_over_every_page_gives_the_same_reason(client, monkeypatch, cause, reason,
                                                                         problem):
    cause(monkeypatch)
    too_little_memory_for_the_cpu(monkeypatch)

    said = what_each_page_says(client)

    assert said["reason"] == reason
    assert said["readiness"].startswith(f"{problem}，記憶體也不夠用 CPU 轉錄（需要約 16 GB，Windows 看得到的只有 8.0 GB），"
                                        "本機轉錄不能用，")
    assert said["settings"] == said["test"] == said["readiness"]
    assert said["transcription_page_device"] is said["settings_device"] is None
    assert said["diagnostics"] == f"- 顯卡：{problem}"
    assert said["diagnostics_device"] == "- 預設裝置：沒有能用的裝置"
    assert said["torch_error"] and "王小明" not in said["torch_error"]


def test_when_pytorch_does_not_load_neither_the_gpu_nor_the_cpu_can_run(client, monkeypatch):
    torch_import_fails(monkeypatch, DLL_LOAD_FAILED)

    said = what_each_page_says(client)

    assert said["reason"] == "torch_load_failed"
    assert said["readiness"].startswith("PyTorch 載入失敗，本機轉錄不能用，")
    assert said["settings"] == said["test"] == said["readiness"]
    assert said["transcription_page_device"] is said["settings_device"] is None
    assert said["diagnostics"] == "- 顯卡：PyTorch 載入失敗"
    assert said["torch_error"] and "王小明" not in said["torch_error"]


@pytest.mark.parametrize("nvidia", [True, False], ids=["nvidia_driver", "no_nvidia_driver"])
def test_missing_visual_cpp_runtime_reads_the_same_everywhere(client, monkeypatch, tmp_path, nvidia):
    system32 = tmp_path / "System32"
    system32.mkdir()
    if nvidia:
        (system32 / "nvcuda.dll").write_bytes(b"")
    monkeypatch.setattr(weights, "_vc_runtime_problem", _real_vc_runtime_problem)
    monkeypatch.setattr(weights, "_system32", lambda: system32)
    torch_import_fails(monkeypatch, DLL_LOAD_FAILED)
    problem = "PyTorch 載入失敗：這台電腦沒有 Microsoft Visual C++ 可轉散發套件"

    said = what_each_page_says(client)

    assert said["reason"] == "torch_load_failed"
    assert said["readiness"].startswith(f"{problem}，本機轉錄不能用，")
    assert weights.VC_REDIST_URL in said["readiness"]
    assert ("就能用 CPU 轉錄" in said["readiness"]) is not nvidia
    assert said["settings"] == said["test"] == said["task"] == said["readiness"]
    assert said["diagnostics"] == f"- 顯卡：{problem}"


@pytest.mark.parametrize("nvidia", [True, False], ids=["nvidia_driver", "no_nvidia_driver"])
def test_missing_visual_cpp_runtime_with_too_little_memory_for_the_cpu(client, monkeypatch, tmp_path, nvidia):
    system32 = tmp_path / "System32"
    system32.mkdir()
    if nvidia:
        (system32 / "nvcuda.dll").write_bytes(b"")
    monkeypatch.setattr(weights, "_vc_runtime_problem", _real_vc_runtime_problem)
    monkeypatch.setattr(weights, "_system32", lambda: system32)
    torch_import_fails(monkeypatch, DLL_LOAD_FAILED)
    too_little_memory_for_the_cpu(monkeypatch)
    problem = "PyTorch 載入失敗：這台電腦沒有 Microsoft Visual C++ 可轉散發套件"

    said = what_each_page_says(client)

    assert said["reason"] == "torch_load_failed"
    if nvidia:
        assert said["readiness"] == (f"{problem}，本機轉錄不能用，從 {weights.VC_REDIST_URL} 下載安裝後重新開啟 Mimiji，"
                                     "或改用 Gemini")
    else:
        assert said["readiness"] == (f"{problem}，記憶體也不夠用 CPU 轉錄（需要約 16 GB，Windows 看得到的只有 8.0 GB），"
                                     "本機轉錄不能用，可以改用 Gemini")
    assert said["settings"] == said["test"] == said["task"] == said["readiness"]
    assert said["transcription_page_device"] is said["settings_device"] is None
    assert said["diagnostics"] == f"- 顯卡：{problem}"


def test_a_usable_gpu_is_ready_everywhere(client, monkeypatch):
    fake_torch(monkeypatch, card=RTX_4080)

    said = what_each_page_says(client)

    assert (said["reason"], said["readiness"], said["settings"]) == (None, None, None)
    assert said["transcription_page_device"] == said["settings_device"] == f"GPU-{CARD_UUID}"
    assert said["test"].startswith("本機已就緒：顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB），")
    assert said["diagnostics"] == "- 裝置：顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）"
    assert said["diagnostics_device"] == "- 預設裝置：顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）"
    assert said["torch_error"] is None


def test_a_package_that_fails_to_load_is_not_ready_anywhere(client, monkeypatch):
    fake_torch(monkeypatch, card=RTX_4080)
    packages._results[packages.MOSS] = packages.PackageUnavailable(
        "package_load_failed", "moss-transcribe-diarize",
        detail="RuntimeError: operator torchvision::nms does not exist")
    problem = "moss-transcribe-diarize 套件載入失敗"

    readiness = client.get(READINESS_URL).json()
    test = client.post(TEST_URL, json={"provider": "local", "apiKeys": [], "model": "moss-align"})
    lines = client.get(DIAGNOSTICS_URL).json()["text"].splitlines()

    assert (readiness["ready"], readiness["reason"]) == (False, "package_load_failed")
    assert readiness["message"] == (f"{problem}，本機轉錄不能用，"
                                    "請回報問題並附上診斷資訊，或改用 Gemini")
    assert test.json() == {"success": False, "message": readiness["message"]}
    assert f"- 本機模型的套件：{problem}" in lines
    assert ("- moss-transcribe-diarize 的錯誤：RuntimeError: operator torchvision::nms does not "
            "exist") in lines
