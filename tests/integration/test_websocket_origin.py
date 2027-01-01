"""只測 WebSocket 的連線；#439 拿掉 WebSocket 時一起刪。"""
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.config import get_settings

# 放行的連線會進到端點：任務與批次的狀態從測試自己的執行模式與資料庫讀，不去連設定裡的 Redis 與 Postgres
pytestmark = pytest.mark.usefixtures("in_process_run_mode", "task_db")

WS_PATHS = [
    "/api/v1/ws/uid-origin-test",
    "/api/v1/ws/uid-origin-test/tasks/task-origin-test",
    "/api/v1/batch/ws/batch-origin-test",
    "/api/v1/batch/ws/batch-origin-test/reattach",
]


def _assert_rejected(client: TestClient, path: str, headers: dict):
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect(path, headers=headers):
            pass
    assert exc_info.value.code == 1008


def _assert_accepted(client: TestClient, path: str, headers: dict):
    with client.websocket_connect(path, headers=headers):
        pass


class TestRejectsForeignOrigin:
    @pytest.mark.parametrize("path", WS_PATHS)
    @pytest.mark.parametrize("origin", [
        "http://evil.example",
        "null",  # sandbox iframe / file:// 頁面
        "http://testserver.evil.example",
        "http://localhost:5173.evil.example",
        "http://testserver:8080",
        "https://testserver",
        "",
    ])
    def test_rejected(self, client: TestClient, path, origin):
        _assert_rejected(client, path, {"Origin": origin})

    @pytest.mark.parametrize("path", WS_PATHS)
    def test_rejected_through_vite_proxy(self, client: TestClient, path):
        """Vite proxy（changeOrigin）把 Host 改成後端位址、Origin 原封不動轉送"""
        _assert_rejected(client, path, {
            "Host": "backend-service:8000",
            "Origin": "http://evil.example",
        })


class TestAcceptsTrustedOrigin:
    @pytest.mark.parametrize("path", WS_PATHS)
    def test_same_origin(self, client: TestClient, path):
        _assert_accepted(client, path, {"Origin": "http://testserver"})

    @pytest.mark.parametrize("path", WS_PATHS)
    def test_same_origin_standalone_launcher(self, client: TestClient, path):
        _assert_accepted(client, path, {
            "Host": "127.0.0.1:53123",
            "Origin": "http://127.0.0.1:53123",
        })

    @pytest.mark.parametrize("path", WS_PATHS)
    def test_allowlisted_origin_through_vite_proxy(self, client: TestClient, path):
        origins = get_settings().cors_origins
        assert origins, "預設允許清單不應為空"
        for origin in origins:
            _assert_accepted(client, path, {
                "Host": "backend-service:8000",
                "Origin": origin,
            })

    @pytest.mark.parametrize("path", WS_PATHS)
    def test_without_origin_header(self, client: TestClient, path):
        _assert_accepted(client, path, {})
