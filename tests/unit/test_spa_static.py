import os
import subprocess
import sys
import textwrap
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
INDEX = '<html><script src="/assets/index-AAAAAAAA.js"></script></html>'
BUILT = 1_794_542_000


def _client(directory: Path) -> TestClient:
    from main import _SPAStaticFiles

    app = FastAPI()
    app.mount("/", _SPAStaticFiles(directory=str(directory), html=True))
    return TestClient(app)


@pytest.fixture
def dist(tmp_path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(INDEX, encoding="utf-8")
    (tmp_path / "icon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "assets" / "index-AAAAAAAA.js").write_text("console.log(1)", encoding="utf-8")
    return tmp_path


def _set_file_time(dist: Path, timestamp: float) -> None:
    for file in dist.rglob("*"):
        os.utime(file, (timestamp, timestamp))


def _ask_again(client: TestClient, path: str, stored: httpx.Response) -> httpx.Response:
    conditions = {"If-None-Match": stored.headers.get("etag"), "If-Modified-Since": stored.headers.get("last-modified")}
    return client.get(path, headers={name: value for name, value in conditions.items() if value is not None})


def test_spa_fallback_serves_index(tmp_path):
    (tmp_path / "index.html").write_text("<html>app-shell</html>", encoding="utf-8")
    (tmp_path / "asset.js").write_text("console.log(1)", encoding="utf-8")
    client = _client(tmp_path)

    assert client.get("/asset.js").text == "console.log(1)"
    resp = client.get("/history")
    assert resp.status_code == 200
    assert "app-shell" in resp.text
    assert client.get("/api/v1/does-not-exist").status_code == 404


class TestBrowserCache:
    @pytest.mark.parametrize("path", ["/", "/index.html", "/transcribe", "/assets/", "/icon.svg"])
    def test_files_whose_name_stays_the_same_are_checked_on_every_open(self, dist, path):
        response = _client(dist).get(path)

        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache"

    def test_files_named_by_their_content_are_kept(self, dist):
        response = _client(dist).get("/assets/index-AAAAAAAA.js")

        assert response.text == "console.log(1)"
        assert response.headers["cache-control"] == "public, max-age=31536000, immutable"

    def test_no_file_goes_into_assets_under_its_own_name(self):
        # Vite 把 public/ 照原本的檔名複製過去：放在 public/assets/ 的檔，換了版本瀏覽器還會用舊的那一份一年
        assert not (ROOT / "frontend" / "public" / "assets").exists(), "改放 public/ 的別處，或放 src/ 由程式引用"

    @pytest.mark.parametrize("path", ["/", "/transcribe", "/icon.svg", "/assets/index-AAAAAAAA.js"])
    def test_unchanged_file_is_answered_without_its_content(self, dist, path):
        client = _client(dist)
        stored = client.get(path)

        response = _ask_again(client, path, stored)

        assert response.status_code == 304
        assert response.content == b""
        assert response.headers["cache-control"] == stored.headers["cache-control"]

    @pytest.mark.parametrize("days", [-20, 0, 20], ids=["earlier", "same", "later"])
    @pytest.mark.parametrize("path", ["/", "/transcribe", "/icon.svg"])
    def test_another_version_is_served_whatever_its_file_time(self, dist, path, days):
        _set_file_time(dist, BUILT)
        client = _client(dist)
        stored = client.get(path)
        for name in ("index.html", "icon.svg"):
            file = dist / name
            file.write_bytes(file.read_bytes().swapcase())
        _set_file_time(dist, BUILT + days * 24 * 3600)

        response = _ask_again(client, path, stored)

        assert response.status_code == 200
        assert response.content == stored.content.swapcase()

    @pytest.mark.parametrize("path", ["/", "/icon.svg"])
    def test_going_back_to_v0_1_0_shows_that_version(self, dist, tmp_path_factory, path):
        old_dist = tmp_path_factory.mktemp("v0.1.0")
        (old_dist / "index.html").write_text("<html>v0.1.0</html>", encoding="utf-8")
        (old_dist / "icon.svg").write_text("<svg>v0.1.0</svg>", encoding="utf-8")
        _set_file_time(old_dist, BUILT)
        _set_file_time(dist, BUILT + 40 * 24 * 3600)
        stored = _client(dist).get(path)

        response = _ask_again(TestClient(StaticFiles(directory=old_dist, html=True)), path, stored)

        assert "v0.1.0" in response.text

    def test_page_stored_under_the_address_of_a_js_file_is_replaced(self, dist):
        # ETag 不同就給 JS，不看時間（RFC 9110 第 13.1.3 節）
        response = _client(dist).get("/assets/index-AAAAAAAA.js", headers={
            "If-None-Match": '"html"', "If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"})

        assert response.status_code == 200
        assert response.text == "console.log(1)"


class TestMissingFiles:
    @pytest.mark.parametrize("conditions", [
        {}, {"If-None-Match": '"html"', "If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"}], ids=["first", "again"])
    def test_missing_asset_is_not_found(self, dist, conditions):
        response = _client(dist).get("/assets/BillingPage-BBBBBBBB.js", headers=conditions)

        assert response.status_code == 404
        assert "text/html" not in response.headers["content-type"]


def test_content_types_do_not_follow_the_windows_registry(dist, tmp_path_factory):
    (dist / "icon.png").write_bytes(b"\x89PNG")
    (dist / "assets" / "index-AAAAAAAA.css").write_text("body {}", encoding="utf-8")
    probe = textwrap.dedent("""
        import mimetypes
        for extension in (".html", ".js", ".css", ".svg", ".png"):
            mimetypes.add_type("text/plain", extension)

        from fastapi.testclient import TestClient
        from main import app

        client = TestClient(app, base_url="http://127.0.0.1:8000")
        for path in ("/", "/assets/index-AAAAAAAA.js", "/assets/index-AAAAAAAA.css", "/icon.svg", "/icon.png"):
            print("PROBE", path, client.get(path).headers["content-type"])
    """)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "APP_MODE": "standalone",
           "AIT_DATA_DIR": str(tmp_path_factory.mktemp("data")), "AIT_STATIC_DIR": str(dist)}
    env.pop("DATABASE_URL", None)
    result = subprocess.run(
        [sys.executable, "-c", probe], cwd=ROOT / "backend", capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=120, env=env)

    assert result.returncode == 0, result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("PROBE ")] == [
        "PROBE / text/html; charset=utf-8",
        "PROBE /assets/index-AAAAAAAA.js text/javascript; charset=utf-8",
        "PROBE /assets/index-AAAAAAAA.css text/css; charset=utf-8",
        "PROBE /icon.svg image/svg+xml",
        "PROBE /icon.png image/png",
    ], result.stdout
