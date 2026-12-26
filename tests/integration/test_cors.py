from fastapi.testclient import TestClient

from app.core.config import get_settings

EVIL_ORIGIN = "http://evil.example"


def _allowed_origin() -> str:
    return get_settings().cors_origins[0]


class TestCorsAllowList:
    def test_simple_request_from_unknown_origin_gets_no_cors_header(self, client: TestClient):
        response = client.get("/api/v1/health", headers={"Origin": EVIL_ORIGIN})
        assert response.status_code == 200
        assert "access-control-allow-origin" not in response.headers

    def test_preflight_from_unknown_origin_is_refused(self, client: TestClient):
        response = client.options("/api/v1/setting/models", headers={
            "Origin": EVIL_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        })
        assert response.headers.get("access-control-allow-origin") is None

    def test_allowed_origin_gets_cors_header(self, client: TestClient):
        origin = _allowed_origin()
        response = client.get("/api/v1/health", headers={"Origin": origin})
        assert response.headers.get("access-control-allow-origin") == origin
        assert "access-control-allow-credentials" not in response.headers

    def test_preflight_from_allowed_origin_succeeds(self, client: TestClient):
        origin = _allowed_origin()
        response = client.options("/api/v1/setting/models", headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        })
        assert response.status_code == 200
        assert response.headers.get("access-control-allow-origin") == origin

    def test_request_without_origin_is_unaffected(self, client: TestClient):
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
