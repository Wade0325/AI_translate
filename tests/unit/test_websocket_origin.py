import pytest

from app.websocket.origin import is_origin_allowed

ALLOWED = ["http://localhost:5173", "http://127.0.0.1:5173"]


@pytest.mark.parametrize("origin, host, scheme", [
    (None, "localhost:8000", "ws"),
    ("http://localhost:8000", "localhost:8000", "ws"),
    ("HTTP://LocalHost:8000", "localhost:8000", "ws"),
    ("http://example.test", "example.test", "ws"),
    ("https://example.test", "example.test", "wss"),
    ("http://[::1]:8000", "[::1]:8000", "ws"),
    ("http://localhost:5173", "backend-service:8000", "ws"),
    ("http://localhost:5173/", "backend-service:8000", "ws"),
])
def test_allowed(origin, host, scheme):
    assert is_origin_allowed(origin, host, scheme, ALLOWED) is True


@pytest.mark.parametrize("origin, host, scheme", [
    ("http://evil.example", "localhost:8000", "ws"),
    ("http://localhost:8001", "localhost:8000", "ws"),
    ("https://localhost:8000", "localhost:8000", "ws"),
    ("http://localhost:99999", "localhost:8000", "ws"),
    ("file://", "localhost:8000", "ws"),
    ("null", "localhost:8000", "ws"),
    ("", "localhost:8000", "ws"),
    ("http://localhost:8000", None, "ws"),
])
def test_rejected(origin, host, scheme):
    assert is_origin_allowed(origin, host, scheme, ALLOWED) is False


def test_vite_origin_needs_allowlist():
    assert is_origin_allowed("http://localhost:5173", "backend-service:8000", "ws", []) is False
