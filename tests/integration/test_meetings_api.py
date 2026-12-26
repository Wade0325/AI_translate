"""會議的端點（#442）：功能有沒有開，以及沒有開時一律 404。

三個條件都成立才開：免安裝模式、``.env`` 填了語言模型的位址、位址是這台電腦（#421 決定 1）。
"""
import uuid

import pytest

from app.core.config import get_settings


@pytest.fixture
def configure(monkeypatch):
    """``configure(位址, 執行模式)``：像使用者在 ``.env`` 填好、重新啟動之後。"""
    def set_up(address: str, app_mode: str = "standalone") -> None:
        monkeypatch.setattr(get_settings(), "app_mode", app_mode)
        monkeypatch.setattr(get_settings(), "language_model_url", address)

    return set_up


def enabled(client) -> bool:
    response = client.get("/api/v1/meetings/enabled")
    assert response.status_code == 200
    return response.json()["enabled"]


@pytest.mark.parametrize("address", [
    "http://127.0.0.1:8080",
    "http://127.0.0.1:8080/v1",
    " http://localhost:8080/v1/ ",
    "http://LOCALHOST:8080",
    "http://127.1.2.3:8080",
    "http://[::1]:8080",
])
def test_meetings_are_on_with_a_language_model_on_this_computer(client, configure, address):
    configure(address)
    assert enabled(client)


@pytest.mark.parametrize("address", [
    # 沒有填
    "", "  ",
    # 別的電腦
    "http://192.168.1.20:8080",
    "http://example.com:8080",
    "http://127.0.0.1.example.com:8080",
    "http://127.0.0.1@example.com:8080",
    "http://localhost@example.com:8080",
    "http://[2001:db8::1]:8080",
    "http://0.0.0.0:8080",
    # 看不懂的
    "127.0.0.1:8080", "localhost:8080", "ftp://127.0.0.1:8080", "https://127.0.0.1:8080", "http://", "http://[::1", "語言模型",
    "http://xn--a:8080",
])
def test_meetings_are_off_without_one(client, configure, address):
    configure(address)
    assert not enabled(client)


def test_meetings_are_off_in_docker_mode(client, configure):
    configure("http://127.0.0.1:8080", app_mode="docker")
    assert not enabled(client)


@pytest.mark.parametrize("address, app_mode", [
    ("", "standalone"), ("http://192.168.1.20:8080", "standalone"), ("http://127.0.0.1:8080", "docker"),
], ids=["no-address", "another-computer", "docker-mode"])
def test_the_meeting_endpoints_are_404_while_off(client, configure, address, app_mode):
    configure(address, app_mode)
    # 參數不對時也一樣：不讓人看出這個端點存在
    responses = [client.post("/api/v1/meetings", json={}),
                 *(client.request(method, f"/api/v1/meetings/{meeting}{path}")
                   for method, path in (("GET", ""), ("POST", "/organize"))
                   for meeting in (uuid.uuid4(), "x"))]
    assert {(response.status_code, response.json()["detail"]) for response in responses} == {
        (404, "會議的功能沒有開")}


def test_an_address_on_another_computer_is_explained_in_the_log_once(client, configure, app_log):
    configure("http://192.168.77.7:8080")
    assert [enabled(client) for _ in range(3)] == [False] * 3

    [line] = app_log
    assert "LANGUAGE_MODEL_URL" in line and "不是這台電腦" in line
    assert "192.168.77.7" not in line


def test_no_address_is_not_a_mistake_to_log(client, configure, app_log):
    configure("")
    assert not enabled(client)
    assert app_log == []


def test_an_https_address_is_told_to_use_http(client, configure, app_log):
    configure("https://127.0.0.1:8443")
    assert not enabled(client)

    [line] = app_log
    assert "LANGUAGE_MODEL_URL" in line and "http://" in line
    assert "不是這台電腦" not in line and "8443" not in line
