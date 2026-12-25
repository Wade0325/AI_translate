"""免安裝模式的前端靜態檔（main._SPAStaticFiles）：未知路徑退回 index.html，以及換版本之後瀏覽器拿到的是
哪一版（#379）。"""
import os
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
INDEX = '<html><script src="/assets/index-AAAAAAAA.js"></script></html>'
BUILT = 1_794_542_000  # 建置的時間（檔案時間）：2026-11-13


def _client(directory: Path) -> TestClient:
    from main import _SPAStaticFiles

    app = FastAPI()
    app.mount("/", _SPAStaticFiles(directory=str(directory), html=True))
    return TestClient(app)


@pytest.fixture
def dist(tmp_path) -> Path:
    """建置好的前端（frontend/dist）：assets/ 底下的檔名帶內容的雜湊，其他檔案的檔名固定。"""
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(INDEX, encoding="utf-8")
    (tmp_path / "icon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "assets" / "index-AAAAAAAA.js").write_text("console.log(1)", encoding="utf-8")
    return tmp_path


def _set_file_time(dist: Path, timestamp: float) -> None:
    for file in dist.rglob("*"):
        os.utime(file, (timestamp, timestamp))


def _ask_again(client: TestClient, path: str, stored: httpx.Response) -> httpx.Response:
    """瀏覽器手上有 stored 這一份，拿它的標頭問伺服器有沒有變。"""
    conditions = {"If-None-Match": stored.headers.get("etag"), "If-Modified-Since": stored.headers.get("last-modified")}
    return client.get(path, headers={name: value for name, value in conditions.items() if value is not None})


def test_spa_fallback_serves_index(tmp_path):
    (tmp_path / "index.html").write_text("<html>app-shell</html>", encoding="utf-8")
    (tmp_path / "asset.js").write_text("console.log(1)", encoding="utf-8")
    client = _client(tmp_path)

    # 實體檔案照常服務
    assert client.get("/asset.js").text == "console.log(1)"
    # SPA 路由（實體不存在）退回 index.html，讓 react-router 接手
    resp = client.get("/history")
    assert resp.status_code == 200
    assert "app-shell" in resp.text
    # API 未知路徑維持 404，不退回 index.html
    assert client.get("/api/v1/does-not-exist").status_code == 404


class TestBrowserCache:
    """瀏覽器什麼時候可以直接用手上的那一份、什麼時候要問伺服器（#379）。"""

    @pytest.mark.parametrize("path", ["/", "/index.html", "/transcribe", "/assets/", "/icon.svg"])
    def test_files_whose_name_stays_the_same_are_checked_on_every_open(self, dist, path):
        # 沒有 Cache-Control 時，瀏覽器照檔案時間自己推算保鮮期：30 天前建置的檔，三天內都不問伺服器。
        # 也不是 no-store：離開 app 再按上一頁，選好的檔案、轉到一半的畫面會不見（main._SPAStaticFiles）
        response = _client(dist).get(path)

        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache"

    def test_files_named_by_their_content_are_kept(self, dist):
        # 內容變了檔名就變，手上的那一份不會過期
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
        # 瀏覽器照 304 的標頭更新手上的那一份：少了 Cache-Control，下一次就可能不問了
        assert response.headers["cache-control"] == stored.headers["cache-control"]

    @pytest.mark.parametrize("days", [-20, 0, 20], ids=["earlier", "same", "later"])
    @pytest.mark.parametrize("path", ["/", "/transcribe", "/icon.svg"])
    def test_another_version_is_served_whatever_its_file_time(self, dist, path, days):
        # 換成另一個版本，檔案時間不一定比較新：降版時就比較早。大小也分不出來：v0.1.0 與 #379 之前的 main，
        # index.html 都是 955 位元組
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
        # v0.1.0 用的是 Starlette 自己的判斷：瀏覽器帶的時間不比檔案舊就回 304，ETag 不同也一樣。已經發布的
        # 改不了，所以這一版不給瀏覽器檔案時間，回去之後它只能拿 ETag 問
        old_dist = tmp_path_factory.mktemp("v0.1.0")
        (old_dist / "index.html").write_text("<html>v0.1.0</html>", encoding="utf-8")
        (old_dist / "icon.svg").write_text("<svg>v0.1.0</svg>", encoding="utf-8")
        _set_file_time(old_dist, BUILT)
        _set_file_time(dist, BUILT + 40 * 24 * 3600)
        stored = _client(dist).get(path)

        response = _ask_again(TestClient(StaticFiles(directory=old_dist, html=True)), path, stored)

        assert "v0.1.0" in response.text

    def test_page_stored_under_the_address_of_a_js_file_is_replaced(self, dist):
        # #379 之前，不存在的 JS 回的是 index.html，瀏覽器把那份 HTML 存在 JS 的網址底下。之後有了那個檔、
        # 瀏覽器拿 HTML 的 ETag 與時間來問：ETag 不同就給 JS，不看時間（RFC 9110 第 13.1.3 節）
        response = _client(dist).get("/assets/index-AAAAAAAA.js", headers={
            "If-None-Match": '"html"', "If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"})

        assert response.status_code == 200
        assert response.text == "console.log(1)"


class TestMissingFiles:
    @pytest.mark.parametrize("conditions", [
        {}, {"If-None-Match": '"html"', "If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"}], ids=["first", "again"])
    def test_missing_asset_is_not_found(self, dist, conditions):
        # 退回 index.html 的話，瀏覽器把 HTML 當 JS 載入，錯誤寫的是 MIME 類型不對，看不出是檔案不存在
        response = _client(dist).get("/assets/BillingPage-BBBBBBBB.js", headers=conditions)

        assert response.status_code == 404
        assert "text/html" not in response.headers["content-type"]
