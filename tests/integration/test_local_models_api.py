import os
import time
from types import SimpleNamespace

import huggingface_hub
import pytest

from app.api import local_models
from app.core.config import get_settings
from app.transcription.local import cpu, displays, weights
from app.transcription.local.displays import DisplayAdapter, PciLocation
from app.utils import power_status

STATUS_URL = "/api/v1/setting/local-models/status"
DOWNLOAD_URL = "/api/v1/setting/local-models/download"
READINESS_URL = "/api/v1/setting/local-models/readiness"
POWER_URL = "/api/v1/setting/local-models/power"
TEST_URL = "/api/v1/setting/test"


@pytest.fixture
def fake_env(monkeypatch):
    ready = set(weights.REQUIRED_REPOS)
    started = []

    class FakeThread:
        def __init__(self, target, args=(), **kwargs):
            self.args = args

        def start(self):
            started.append(list(self.args[0]))

    monkeypatch.setattr(weights, "repo_is_ready", lambda repo: repo in ready)
    monkeypatch.setattr(weights, "detect_gpus", lambda: (weights.Gpu(
        "Test GPU", 16.0, True, uuid="11111111-2222-3333-4444-555555555555"),))
    monkeypatch.setattr(local_models.threading, "Thread", FakeThread)
    monkeypatch.setattr(local_models.shutil, "disk_usage",
                        lambda path: type("U", (), {"free": 500 * 1024 ** 3})())
    monkeypatch.setattr(local_models, "_state", dict(local_models._state, state="idle",
                                                     target=None, error=None))
    monkeypatch.setattr(local_models, "_plan", None)
    return ready, started


def test_status_marks_required_and_optional(client, fake_env):
    body = client.get(STATUS_URL).json()
    assert body["default_model"] == "moss-align"
    by_repo = {m["repo_id"]: m for m in body["models"]}
    assert by_repo[weights.MOSS_MODEL_ID]["required"] is True
    assert by_repo[weights.DIARIZATION_MODEL_ID]["required"] is False
    assert by_repo[weights.DIARIZATION_MODEL_ID]["used_by"] == ["vibevoice-qwen3-asr"]
    assert body["all_downloaded"] is True
    assert body["optional_downloaded"] is False
    assert body["required_size_gb"] == 3.7
    assert body["optional_size_gb"] == 20.8


def test_default_download_is_noop_when_required_ready(client, fake_env):
    _, started = fake_env
    assert client.post(DOWNLOAD_URL).json() == {
        "started": False, "reason": "already-downloaded"}
    assert started == []


def test_already_downloaded_clears_stale_failure(client, fake_env):
    local_models._state.update(state="failed", error="network down")
    client.post(DOWNLOAD_URL)
    download = client.get(STATUS_URL).json()["download"]
    assert download["state"] == "completed" and download["error"] is None


def test_download_all_fetches_only_missing_optional(client, fake_env):
    _, started = fake_env
    body = client.post(DOWNLOAD_URL, params={"model": "all"}).json()
    assert body["started"] is True
    assert started == [[weights.ASR_MODEL_ID, weights.DIARIZATION_MODEL_ID]]


def test_download_specific_model(client, fake_env):
    _, started = fake_env
    client.post(DOWNLOAD_URL, params={"model": "moss-qwen3-asr"})
    assert started == [[weights.ASR_MODEL_ID]]


def test_unknown_model_is_rejected(client, fake_env):
    assert client.post(DOWNLOAD_URL, params={"model": "nope"}).status_code == 400


def test_failed_download_shows_a_fixed_message(client, fake_env, monkeypatch, app_log):
    def no_permission(repo_id, **kwargs):
        raise PermissionError(13, "Permission denied",
                              r"C:\Users\wang.xiaoming\hf_cache\models--OpenMOSS")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", no_permission)
    monkeypatch.setattr(local_models.threading, "Thread", RunNow)

    assert client.post(DOWNLOAD_URL, params={"model": "all"}).json()["started"] is True
    download = client.get(STATUS_URL).json()["download"]
    assert download["state"] == "failed"
    assert download["error"]
    assert "wang.xiaoming" not in download["error"]
    assert "Permission denied" not in download["error"]
    assert "Permission denied" in "\n".join(app_log)


class RunNow:
    def __init__(self, target, args=(), **kwargs):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@pytest.fixture
def fake_hub(monkeypatch, tmp_path, fake_env):
    files = {"config.json": 100, "weights/model.safetensors": 1000}
    seen = []

    def storage(repo_id):
        return tmp_path / "hub" / f"models--{repo_id.replace('/', '--')}"

    def fake_snapshot_download(repo_id, revision=None, dry_run=False, **kwargs):
        snapshot = storage(repo_id) / "snapshots" / revision
        if dry_run:
            return [SimpleNamespace(filename=name, file_size=size,
                                    local_path=str(snapshot.joinpath(*name.split("/"))))
                    for name, size in files.items()]
        blobs = storage(repo_id) / "blobs"
        blobs.mkdir(parents=True, exist_ok=True)
        for name, size in files.items():
            temp = blobs / f"{name.replace('/', '-')}.8e67e928.incomplete"
            temp.write_bytes(b"x" * (size // 2))
            seen.append(local_models._download_status())
            temp.unlink()
            target = snapshot.joinpath(*name.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x" * size)
        return str(snapshot)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_snapshot_download)
    return SimpleNamespace(storage=storage, seen=seen)


class TestDownloadProgress:
    def test_counts_finished_files_and_the_part_of_the_file_being_downloaded(
            self, client, fake_hub, monkeypatch):
        monkeypatch.setattr(local_models.threading, "Thread", RunNow)

        assert client.post(DOWNLOAD_URL, params={"model": "all"}).json()["started"] is True

        progress = [(s["current_repo"], s["downloaded_bytes"], s["total_bytes"]) for s in fake_hub.seen]
        assert progress == [
            (weights.ASR_MODEL_ID, 50, 2200),
            (weights.ASR_MODEL_ID, 100 + 500, 2200),
            (weights.DIARIZATION_MODEL_ID, 1100 + 50, 2200),
            (weights.DIARIZATION_MODEL_ID, 1100 + 100 + 500, 2200),
        ]
        download = client.get(STATUS_URL).json()["download"]
        assert (download["state"], download["downloaded_bytes"], download["total_bytes"]) == (
            "completed", 2200, 2200)

    def test_partial_files_left_by_an_earlier_download_do_not_count(self, client, fake_hub):
        # huggingface_hub 不會接著用它
        blobs = fake_hub.storage(weights.ASR_MODEL_ID) / "blobs"
        blobs.mkdir(parents=True)
        stale = blobs / "model.c1886eed.incomplete"
        stale.write_bytes(b"x" * 700)
        an_hour_ago = time.time() - 3600
        os.utime(stale, (an_hour_ago, an_hour_ago))

        start_planned_download(client, [weights.ASR_MODEL_ID])
        assert client.get(STATUS_URL).json()["download"]["downloaded_bytes"] == 0

        (blobs / "model.f322dc1a.incomplete").write_bytes(b"x" * 300)
        assert client.get(STATUS_URL).json()["download"]["downloaded_bytes"] == 300

    def test_never_goes_backwards(self, client, fake_hub):
        # 檔案寫完、從暫存檔放進快照的那一瞬間，兩邊都看不到它
        start_planned_download(client, [weights.ASR_MODEL_ID])
        blobs = fake_hub.storage(weights.ASR_MODEL_ID) / "blobs"
        blobs.mkdir(parents=True)
        temp = blobs / "model.f322dc1a.incomplete"
        temp.write_bytes(b"x" * 900)
        assert client.get(STATUS_URL).json()["download"]["downloaded_bytes"] == 900

        temp.unlink()
        assert client.get(STATUS_URL).json()["download"]["downloaded_bytes"] == 900

    def test_a_new_download_does_not_show_the_previous_progress(self, client, fake_hub, monkeypatch):
        monkeypatch.setattr(local_models.threading, "Thread", RunNow)
        client.post(DOWNLOAD_URL, params={"model": "moss-qwen3-asr"})
        assert client.get(STATUS_URL).json()["download"]["downloaded_bytes"] == 1100

        monkeypatch.setattr(local_models.threading, "Thread", FakeThreadThatNeverRuns)
        client.post(DOWNLOAD_URL, params={"model": "vibevoice-qwen3-asr"})
        download = client.get(STATUS_URL).json()["download"]
        assert (download["state"], download["downloaded_bytes"], download["total_bytes"]) == (
            "downloading", None, None)


class FakeThreadThatNeverRuns:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        pass


def start_planned_download(client, repos):
    local_models._state.update(state="downloading", repo_index=1, repo_count=len(repos),
                               current_repo=repos[0])
    plan = local_models._plan_download(repos)
    local_models._plan = plan
    local_models._state.update(total_bytes=plan.total_bytes, downloaded_bytes=0)


class TestModelCardLicense:
    def test_status_lists_the_license_written_on_each_model_card(self, client, fake_env):
        by_repo = {m["repo_id"]: m for m in client.get(STATUS_URL).json()["models"]}
        assert {repo: m["license"] for repo, m in by_repo.items()} == {
            weights.MOSS_MODEL_ID: "apache-2.0",
            weights.ALIGNER_MODEL_ID: "apache-2.0",
            weights.ASR_MODEL_ID: "apache-2.0",
            weights.DIARIZATION_MODEL_ID: "mit",
            weights.CAMPPLUS_MODEL_ID: "apache-2.0",
        }
        assert by_repo[weights.MOSS_MODEL_ID]["model_card_url"] == (
            "https://huggingface.co/OpenMOSS-Team/MOSS-Transcribe-Diarize/blob/"
            f"{weights.REPO_REVISIONS[weights.MOSS_MODEL_ID]}/README.md")

    @pytest.mark.parametrize("repo_id", weights.ALL_REPOS)
    def test_license_was_checked_at_the_pinned_revision(self, repo_id):
        checked_at, _ = local_models._MODEL_CARD_LICENSES[repo_id]
        assert checked_at == weights.REPO_REVISIONS[repo_id], (
            f"{repo_id} 換了 revision：照新版本的模型卡重新核對授權，再更新 _MODEL_CARD_LICENSES")


def use_gpu(monkeypatch, gpu):
    monkeypatch.setattr(weights, "detect_gpus", lambda: gpu if isinstance(gpu, weights.GpuUnavailable) else (gpu,))


def use_cpu(monkeypatch, name, memory_gb):
    monkeypatch.setattr(cpu, "detect", lambda: cpu.Cpu(name, memory_gb=memory_gb))


TEST_GPU_ID = "GPU-11111111-2222-3333-4444-555555555555"
GTX_980 = weights.Gpu("NVIDIA GeForce GTX 980", 4.0, False, uuid="99999999-2222-3333-4444-555555555555")


def two_cards_and_intel_graphics(monkeypatch):
    monkeypatch.setattr(weights, "detect_gpus", lambda: (
        weights.Gpu("NVIDIA GeForce RTX 3060", 12.0, True, uuid="3060", index=0, pci=PciLocation(1, 0)),
        weights.Gpu("NVIDIA GeForce RTX 4090", 24.0, True, uuid="4090", index=1, pci=PciLocation(2, 0))))
    monkeypatch.setattr(displays, "detect", lambda: (
        DisplayAdapter("NVIDIA GeForce RTX 3060", "nvidia", pci=PciLocation(1, 0)),
        DisplayAdapter("Intel UHD Graphics 770", "intel", pci=PciLocation(0, 2)),
        DisplayAdapter("NVIDIA GeForce RTX 4090", "nvidia", pci=PciLocation(2, 0))))


EVERY_DEVICE = [
    ("GPU-4090", "gpu", "顯卡｜NVIDIA GeForce RTX 4090（24 GB）", True, None),
    ("GPU-3060", "gpu", "顯卡｜NVIDIA GeForce RTX 3060（12 GB）", True, None),
    ("cpu", "cpu", "CPU｜Test CPU", True, None),
    ("display-1", "gpu", "顯卡｜Intel UHD Graphics 770", False, "不支援：本機只能用 NVIDIA 顯卡"),
]


def rows(body: dict) -> list[tuple]:
    return [(d["id"], d["kind"], d["label"], d["available"], d["unavailable_reason"]) for d in body["devices"]]


class TestStatus:
    @pytest.fixture(autouse=True)
    def standalone(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "app_mode", "standalone")

    def test_reports_the_devices_and_the_default(self, client, fake_env):
        body = client.get(STATUS_URL).json()

        assert [device["id"] for device in body["devices"]] == [TEST_GPU_ID, "cpu"]
        assert body["default_device"] == TEST_GPU_ID
        assert body["local_problem"] is None

    def test_lists_every_device_of_this_computer(self, client, fake_env, monkeypatch):
        two_cards_and_intel_graphics(monkeypatch)

        body = client.get(STATUS_URL).json()

        assert rows(body) == EVERY_DEVICE
        assert body["default_device"] == "GPU-4090"

    def test_without_a_usable_gpu_the_default_is_the_cpu(self, client, fake_env, monkeypatch):
        use_gpu(monkeypatch, GTX_980)

        body = client.get(STATUS_URL).json()

        assert body["default_device"] == "cpu"
        assert body["local_problem"] is None

    def test_says_why_neither_the_gpu_nor_the_cpu_can_be_used(self, client, fake_env, monkeypatch):
        use_gpu(monkeypatch, GTX_980)
        use_cpu(monkeypatch, "Intel Core i5-8250U", 8.0)

        body = client.get(STATUS_URL).json()

        assert body["default_device"] is None
        assert "PyTorch 不支援這張顯卡（NVIDIA GeForce GTX 980）" in body["local_problem"]
        assert "需要約 16 GB，Windows 看得到的只有 8.0 GB" in body["local_problem"]


class TestReadiness:
    @pytest.fixture(autouse=True)
    def standalone(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "app_mode", "standalone")

    def test_ready_with_a_gpu_that_has_enough_memory(self, client, fake_env):
        assert client.get(READINESS_URL, params={"model": "moss-align"}).json() == {
            "checked": True, "ready": True, "reason": None, "message": None,
            "devices": [
                {"id": TEST_GPU_ID, "kind": "gpu", "label": "顯卡｜Test GPU（16 GB）", "available": True,
                 "unavailable_reason": None, "vram_notice": None},
                {"id": "cpu", "kind": "cpu", "label": "CPU｜Test CPU", "available": True,
                 "unavailable_reason": None, "vram_notice": None},
            ],
            "default_device": TEST_GPU_ID}

    def test_every_card_and_the_intel_graphics_are_listed(self, client, fake_env, monkeypatch):
        two_cards_and_intel_graphics(monkeypatch)

        body = client.get(READINESS_URL, params={"model": "moss-align"}).json()

        assert (body["ready"], rows(body), body["default_device"]) == (True, EVERY_DEVICE, "GPU-4090")

    def test_without_a_gpu_the_cpu_is_ready(self, client, fake_env, monkeypatch):
        use_gpu(monkeypatch, weights.NO_GPU)

        body = client.get(READINESS_URL, params={"model": "moss-align"}).json()

        assert (body["ready"], body["reason"]) == (True, None)
        assert [device["id"] for device in body["devices"]] == ["cpu"]
        assert body["default_device"] == "cpu"

    def test_without_a_gpu_only_the_weights_are_missing(self, client, fake_env, monkeypatch):
        use_gpu(monkeypatch, weights.NO_GPU)
        fake_env[0].clear()

        body = client.get(READINESS_URL, params={"model": "moss-align"}).json()

        assert (body["ready"], body["reason"]) == (False, "missing_weights")
        assert body["default_device"] == "cpu"

    def test_a_cpu_without_enough_memory_is_listed_disabled(self, client, fake_env, monkeypatch):
        use_cpu(monkeypatch, "Intel Core i5-8250U", 8.0)

        body = client.get(READINESS_URL, params={"model": "moss-align"}).json()

        assert body["ready"] is True
        assert [(d["id"], d["available"], d["unavailable_reason"]) for d in body["devices"]] == [
            (TEST_GPU_ID, True, None), ("cpu", False, "記憶體不夠：需要約 16 GB，Windows 看得到的只有 8.0 GB")]

    def test_neither_the_gpu_nor_the_cpu_suggests_another_provider(self, client, fake_env, monkeypatch):
        use_gpu(monkeypatch, weights.NO_GPU)
        use_cpu(monkeypatch, "Intel Core i5-8250U", 8.0)

        body = client.get(READINESS_URL, params={"model": "moss-align"}).json()

        assert (body["checked"], body["ready"], body["reason"]) == (True, False, "no_gpu")
        assert "沒有可用的 NVIDIA 顯卡" in body["message"] and "Windows 看得到的只有 8.0 GB" in body["message"]
        assert body["default_device"] is None

    def test_missing_weights_of_the_chosen_model(self, client, fake_env):
        body = client.get(READINESS_URL, params={"model": "moss-qwen3-asr"}).json()
        assert (body["ready"], body["reason"]) == (False, "missing_weights")
        assert weights.ASR_MODEL_ID in body["message"]

    def test_small_gpu_memory_is_a_notice_on_that_gpu_not_a_block(self, client, fake_env, monkeypatch):
        use_gpu(monkeypatch, weights.Gpu("NVIDIA GeForce RTX 3050", 6.0, True, uuid="33333333-0000-0000-0000-000000000000"))
        body = client.get(READINESS_URL, params={"model": "moss-align"}).json()
        assert body["ready"] is True
        gpu, cpu_row = body["devices"]
        assert "低於 8 GB" in gpu["vram_notice"] and "約 12 分鐘一段" in gpu["vram_notice"]
        assert cpu_row["vram_notice"] is None

    def test_a_card_pytorch_does_not_support_is_disabled_without_a_memory_notice(self, client, fake_env, monkeypatch):
        use_gpu(monkeypatch, GTX_980)

        body = client.get(READINESS_URL, params={"model": "moss-align"}).json()

        assert [(d["id"], d["available"], d["unavailable_reason"], d["vram_notice"]) for d in body["devices"]] == [
            ("cpu", True, None, None),
            ("GPU-99999999-2222-3333-4444-555555555555", False, "目前的 PyTorch 不支援這張顯卡", None)]

    def test_docker_mode_does_not_check_the_api_container(self, client, fake_env, monkeypatch):
        monkeypatch.setattr(get_settings(), "app_mode", "docker")
        use_gpu(monkeypatch, weights.NO_GPU)
        assert client.get(READINESS_URL).json() == {
            "checked": False, "ready": None, "reason": None, "message": None,
            "devices": [], "default_device": None}


class TestProviderTest:
    @pytest.fixture(autouse=True)
    def standalone(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "app_mode", "standalone")

    def test_without_a_gpu_it_reports_the_cpu(self, client, fake_env, monkeypatch):
        use_gpu(monkeypatch, weights.NO_GPU)

        answer = client.post(TEST_URL, json={"provider": "local", "apiKeys": [], "model": "moss-align"})

        assert answer.json() == {"success": True, "message": (
            "本機已就緒：CPU｜Test CPU，MOSS-Transcribe-Diarize 的模型權重都已下載")}

    def test_reports_the_device_chosen_on_the_transcription_page(self, client, fake_env):
        answer = client.post(TEST_URL, json={"provider": "local", "apiKeys": [], "model": "moss-align",
                                             "device": "cpu"})

        assert answer.json()["message"].startswith("本機已就緒：CPU｜Test CPU，")


class TestPower:
    def test_on_battery(self, client, monkeypatch):
        monkeypatch.setattr(power_status, "read_windows_power_status", lambda: (0, 1))  # 沒接電源、電量高

        assert client.get(POWER_URL).json() == {"on_battery": True}

    def test_a_desktop_is_never_on_battery(self, client, monkeypatch):
        monkeypatch.setattr(power_status, "read_windows_power_status", lambda: (1, 128))  # 接著電源、沒有電池

        assert client.get(POWER_URL).json() == {"on_battery": False}

    def test_does_not_run_the_readiness_check(self, client, monkeypatch):
        def no_detection(*args, **kwargs):
            raise AssertionError("問電源狀態時偵測了裝置或查了模型權重")

        monkeypatch.setattr(weights, "detect_gpus", no_detection)
        monkeypatch.setattr(weights, "repo_is_ready", no_detection)
        monkeypatch.setattr(power_status, "read_windows_power_status", lambda: (0, 1))

        assert client.get(POWER_URL).json() == {"on_battery": True}
