from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.provider.base import ProviderInfo
from app.transcription.local import cpu, weights
from app.services.api_keys import mask_api_key
from tests.support.fake_provider import FAKE_MODEL


class TestSaveModelSetting:
    def test_create_new_setting(self, client: TestClient):
        payload = {
            "provider": "TestProviderCreate",
            "apiKeys": ["key1", "key2"],
            "model": "gemini-4-hydrogen",
            "prompt": "Custom prompt",
        }
        response = client.post("/api/v1/setting/models", json=payload)
        assert response.status_code == 200
        assert response.json()["success"] is True

    def test_create_setting_without_prompt(self, client: TestClient):
        payload = {
            "provider": "TestNoPrompt",
            "apiKeys": ["key1"],
            "model": "gemini-4-hydrogen",
        }
        response = client.post("/api/v1/setting/models", json=payload)
        assert response.status_code == 200
        assert response.json()["success"] is True

    def test_create_setting_empty_api_keys(self, client: TestClient):
        payload = {
            "provider": "TestEmptyKeys",
            "apiKeys": [],
            "model": "gemini-4-hydrogen",
        }
        response = client.post("/api/v1/setting/models", json=payload)
        assert response.status_code == 200
        assert response.json()["success"] is True

    def test_update_existing_setting(self, client: TestClient):
        provider = "TestUpdateProvider"
        client.post("/api/v1/setting/models", json={
            "provider": provider,
            "apiKeys": ["old_key"],
            "model": "old-model",
        })
        response = client.post("/api/v1/setting/models", json={
            "provider": provider,
            "apiKeys": ["new_key1", "new_key2"],
            "model": "new-model",
            "prompt": "New prompt",
        })
        assert response.status_code == 200

        get_resp = client.get(f"/api/v1/setting/models/{provider}")
        assert get_resp.status_code == 200
        data = get_resp.json()
        assert data["model"] == "new-model"
        assert data["apiKeys"] == [mask_api_key("new_key1"), mask_api_key("new_key2")]
        assert data["prompt"] == "New prompt"

    def test_missing_provider_returns_422(self, client: TestClient):
        payload = {"apiKeys": ["key1"], "model": "model"}
        response = client.post("/api/v1/setting/models", json=payload)
        assert response.status_code == 422

    def test_missing_model_returns_422(self, client: TestClient):
        payload = {"provider": "Google", "apiKeys": ["key1"]}
        response = client.post("/api/v1/setting/models", json=payload)
        assert response.status_code == 422

    def test_missing_api_keys_returns_422(self, client: TestClient):
        payload = {"provider": "Google", "model": "model"}
        response = client.post("/api/v1/setting/models", json=payload)
        assert response.status_code == 422


class TestGetModelSetting:
    def test_get_existing_setting(self, client: TestClient):
        provider = "TestGetProvider"
        client.post("/api/v1/setting/models", json={
            "provider": provider,
            "apiKeys": ["my_key"],
            "model": "my-model",
            "prompt": "My prompt",
        })
        response = client.get(f"/api/v1/setting/models/{provider}")
        assert response.status_code == 200
        data = response.json()
        assert data["provider"] == provider
        assert data["apiKeys"] == [mask_api_key("my_key")]
        assert data["model"] == "my-model"
        assert data["prompt"] == "My prompt"

    def test_get_nonexistent_setting_returns_null(self, client: TestClient):
        response = client.get("/api/v1/setting/models/NonExistentProvider99")
        assert response.status_code == 200
        assert response.json() is None

    def test_get_after_create_roundtrip(self, client: TestClient):
        provider = "TestRoundtrip"
        payload = {
            "provider": provider,
            "apiKeys": ["rt_key"],
            "model": "rt-model",
            "prompt": "rt prompt",
        }
        client.post("/api/v1/setting/models", json=payload)
        resp = client.get(f"/api/v1/setting/models/{provider}")
        data = resp.json()
        assert data["provider"] == provider
        assert data["apiKeys"] == [mask_api_key("rt_key")]

    def test_api_keys_deserialized_as_list(self, client: TestClient):
        provider = "TestKeysList"
        client.post("/api/v1/setting/models", json={
            "provider": provider,
            "apiKeys": ["k1", "k2", "k3"],
            "model": "model",
        })
        resp = client.get(f"/api/v1/setting/models/{provider}")
        data = resp.json()
        assert isinstance(data["apiKeys"], list)
        assert len(data["apiKeys"]) == 3


class TestProviderNameIgnoresCase:
    def test_settings_saved_under_one_spelling_are_read_under_another(self, client: TestClient):
        client.post("/api/v1/setting/models", json={
            "provider": "CaseReadProvider",
            "apiKeys": ["my_key"],
            "model": "my-model",
            "prompt": "My prompt",
        })

        data = client.get("/api/v1/setting/models/casereadprovider").json()

        assert (data["apiKeys"], data["model"], data["prompt"]) == (
            [mask_api_key("my_key")], "my-model", "My prompt")

    def test_saving_under_another_spelling_updates_the_same_settings(self, client: TestClient):
        key = "AIzaSyTEST-case-insensitive-000000-ABCD"
        client.post("/api/v1/setting/models", json={
            "provider": "CaseSaveProvider", "apiKeys": [key], "model": "old-model"})

        client.post("/api/v1/setting/models", json={
            "provider": "casesaveprovider", "apiKeys": [mask_api_key(key)], "model": "new-model"})

        data = client.get("/api/v1/setting/models/CaseSaveProvider").json()
        assert data["model"] == "new-model"
        assert data["apiKeys"] == [mask_api_key(key)]


def press_test(client: TestClient, provider: str, model: str, api_keys=()):
    return client.post("/api/v1/setting/test", json={
        "provider": provider, "apiKeys": list(api_keys), "model": model})


class TestCheckFollowsTheProviderList:
    def test_provider_without_api_key_is_tested_without_one(self, client: TestClient, fake):
        fake.ready_message = "顯卡與模型權重都在"

        response = press_test(client, "fake", FAKE_MODEL)

        assert response.status_code == 200
        assert response.json() == {"success": True, "message": "顯卡與模型權重都在"}

    def test_says_why_the_provider_cannot_transcribe_yet(self, client: TestClient, fake):
        fake.not_ready = ValueError("模型權重尚未下載")

        response = press_test(client, "fake", FAKE_MODEL)

        assert response.status_code == 200
        assert response.json() == {"success": False, "message": "模型權重尚未下載"}

    def test_model_must_belong_to_the_provider(self, client: TestClient, fake):
        response = press_test(client, "fake", "moss-align")

        assert response.status_code == 200
        assert response.json() == {"success": False, "message": "模型 moss-align 不屬於供應商 fake"}


class TestCheckOnlyWhereItTranscribes:
    @pytest.fixture
    def machine_checked(self, fake):
        fake.info = ProviderInfo(
            label="假本機", requires_api_key=False, checks_transcribing_machine=True)
        return fake

    def test_standalone_mode_asks_the_provider(
            self, client: TestClient, machine_checked, monkeypatch):
        monkeypatch.setattr(get_settings(), "app_mode", "standalone")

        response = press_test(client, "fake", FAKE_MODEL)

        assert response.json() == {"success": True, "message": "假供應商可以轉錄"}
        assert machine_checked.checked_keys == [""]

    def test_docker_mode_explains_without_asking_the_provider(
            self, client: TestClient, machine_checked, monkeypatch):
        monkeypatch.setattr(get_settings(), "app_mode", "docker")

        data = press_test(client, "fake", FAKE_MODEL).json()

        assert data["success"] is False
        assert "Docker 模式" in data["message"]
        assert machine_checked.checked_keys == []

    def test_docker_mode_still_asks_providers_that_only_go_online(
            self, client: TestClient, fake, monkeypatch):
        monkeypatch.setattr(get_settings(), "app_mode", "docker")

        response = press_test(client, "fake", FAKE_MODEL)

        assert response.json() == {"success": True, "message": "假供應商可以轉錄"}


@pytest.fixture
def local_machine(monkeypatch):
    machine = SimpleNamespace(
        gpu="Test GPU", downloaded=set(weights.REQUIRED_REPOS))
    monkeypatch.setattr(get_settings(), "app_mode", "standalone")
    monkeypatch.setattr(weights, "detect_gpus",
                        lambda: (weights.Gpu(machine.gpu, 16.0, True),) if machine.gpu else weights.NO_GPU)
    monkeypatch.setattr(weights, "repo_is_ready", lambda repo: repo in machine.downloaded)
    return machine


class TestLocalTestChecksGpuAndWeights:
    def test_ready_names_the_gpu_and_the_model(self, client: TestClient, local_machine):
        response = press_test(client, "local", "moss-align")

        assert response.status_code == 200
        assert response.json() == {
            "success": True,
            "message": "本機已就緒：顯卡｜Test GPU（16 GB），MOSS-Transcribe-Diarize 的模型權重都已下載",
        }

    def test_names_the_weights_the_chosen_model_still_lacks(
            self, client: TestClient, local_machine):
        data = press_test(client, "local", "moss-qwen3-asr").json()

        assert data["success"] is False
        assert "Qwen/Qwen3-ASR-1.7B-hf" in data["message"]

    def test_not_ready_without_a_gpu_or_enough_memory_for_the_cpu(
            self, client: TestClient, local_machine, monkeypatch):
        local_machine.gpu = None
        monkeypatch.setattr(cpu, "detect", lambda: cpu.Cpu("Intel Core i5-8250U", memory_gb=8.0))

        data = press_test(client, "local", "moss-align").json()

        assert data["success"] is False
        assert "NVIDIA 顯卡" in data["message"] and "記憶體也不夠用 CPU 轉錄" in data["message"]

    def test_docker_mode_says_it_cannot_check_the_gpu_worker(
            self, client: TestClient, local_machine, monkeypatch):
        monkeypatch.setattr(get_settings(), "app_mode", "docker")

        data = press_test(client, "local", "moss-align").json()

        assert data["success"] is False
        assert "Docker 模式" in data["message"]


class TestProviderConnectionTest:
    def test_test_google_provider_success(self, client: TestClient, stored_keys):
        stored_keys("Google", ["fake_api_key"])
        mock_status = MagicMock()
        mock_status.success = True
        mock_status.message = "連線成功"
        with patch("app.provider.google.provider.GeminiClient") as mock_client_cls:
            mock_client = MagicMock()
            mock_client.test_connection.return_value = mock_status
            mock_client_cls.return_value = mock_client

            response = client.post("/api/v1/setting/test", json={
                "provider": "google",
                "apiKeys": [mask_api_key("fake_api_key")],
                "model": "gemini-4-hydrogen",
            })
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        mock_client_cls.assert_called_once_with(api_key="fake_api_key")

    def test_test_google_provider_failure(self, client: TestClient, stored_keys):
        stored_keys("Google", ["invalid_key"])
        mock_status = MagicMock()
        mock_status.success = False
        mock_status.message = "無效的 API 金鑰"
        with patch("app.provider.google.provider.GeminiClient") as mock_client_cls:
            mock_client = MagicMock()
            mock_client.test_connection.return_value = mock_status
            mock_client_cls.return_value = mock_client

            response = client.post("/api/v1/setting/test", json={
                "provider": "google",
                "apiKeys": [mask_api_key("invalid_key")],
                "model": "gemini-4-hydrogen",
            })
        assert response.status_code == 200
        assert response.json() == {"success": False, "message": "無效的 API 金鑰"}

    def test_test_without_api_keys_returns_400(self, client: TestClient):
        response = client.post("/api/v1/setting/test", json={
            "provider": "google",
            "apiKeys": [],
            "model": "gemini-4-hydrogen",
        })
        assert response.status_code == 400

    def test_provider_not_on_the_provider_list_is_unsupported(self, client: TestClient):
        response = press_test(client, "openai", "gpt-4")

        assert response.status_code == 200
        assert response.json() == {"success": False, "message": "不支援的供應商：openai"}


class TestDefaultPromptEndpoint:
    def test_get_default_prompt_returns_template(self, client: TestClient):
        response = client.get("/api/v1/setting/default-prompt")
        assert response.status_code == 200
        data = response.json()
        assert "template" in data
        assert "lang_map" in data

    def test_template_is_nonempty_string(self, client: TestClient):
        response = client.get("/api/v1/setting/default-prompt")
        data = response.json()
        assert isinstance(data["template"], str)
        assert len(data["template"]) > 0

    def test_lang_map_contains_japanese(self, client: TestClient):
        response = client.get("/api/v1/setting/default-prompt")
        data = response.json()
        assert "ja-JP" in data["lang_map"]

    def test_template_contains_lrc(self, client: TestClient):
        response = client.get("/api/v1/setting/default-prompt")
        data = response.json()
        assert "LRC" in data["template"]
