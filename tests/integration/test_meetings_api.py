"""會議的端點（#442）：功能有沒有開，以及沒有開時一律 404。

三個條件都成立才開：免安裝模式、``.env`` 填了語言模型的位址、位址是這台電腦（#421 決定 1）。
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import meetings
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
    "127.0.0.1:8080", "localhost:8080", "ftp://127.0.0.1:8080", "http://", "http://[::1", "語言模型",
    "http://xn--a:8080",
])
def test_meetings_are_off_without_one(client, configure, address):
    configure(address)
    assert not enabled(client)


def test_meetings_are_off_in_docker_mode(client, configure):
    configure("http://127.0.0.1:8080", app_mode="docker")
    assert not enabled(client)


def test_the_meeting_endpoints_are_404_while_off(client, configure, monkeypatch):
    # 還沒有別的會議端點，用測試自己加的一個代替：之後的端點都加在同一個 router 上
    monkeypatch.setattr(meetings.router, "routes", [])

    @meetings.router.get("/{meeting_id}")
    def one_meeting(meeting_id: int):
        return {"id": meeting_id}

    app = FastAPI()
    app.include_router(meetings.router, prefix="/api/v1/meetings")
    with TestClient(app) as probe:
        configure("")
        # 參數不對時也一樣：不讓人看出這個端點存在
        assert [probe.get(f"/api/v1/meetings/{i}").status_code for i in ("1", "x")] == [404, 404]
        configure("http://127.0.0.1:8080")
        assert probe.get("/api/v1/meetings/1").json() == {"id": 1}

    # 真的 app 上，沒有的路徑也是 404，不是前端的頁面
    assert client.get("/api/v1/meetings").status_code == 404
    assert client.get("/api/v1/meetings/1").status_code == 404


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
