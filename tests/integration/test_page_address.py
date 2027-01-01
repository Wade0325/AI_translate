import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from uvicorn.logging import DefaultFormatter

from app.utils.logger import show_version_in_address
from tests.support.waiting import wait_until
from tools.portable import start

BACKEND = Path(__file__).resolve().parents[2] / "backend"
ADDRESS = re.compile(r"http://127\.0\.0\.1\S*")
PAGE = "<html>這一版的畫面</html>"


def _window(package: Path) -> str:
    return (package / "window.txt").read_text(encoding="utf-8", errors="replace")


@pytest.fixture(scope="module")
def running_package(tmp_path_factory):
    package = tmp_path_factory.mktemp("package")
    index = package / "frontend" / "dist" / "index.html"
    index.parent.mkdir(parents=True)
    index.write_text(PAGE, encoding="utf-8")
    # 使用者的視窗是主控台，Uvicorn 看到主控台就印顏色；這裡寫進檔案，要叫它印才一樣
    env = {**os.environ, **start.server_env(package), "UVICORN_USE_COLORS": "1"}
    env.pop("DATABASE_URL", None)

    def ready() -> bool:
        assert server.poll() is None, _window(package)
        return "Uvicorn running on" in _window(package)

    with (package / "window.txt").open("wb") as output:
        server = subprocess.Popen([sys.executable, *start.server_command(package, 0)[1:]],
                                  cwd=BACKEND, env=env, stdout=output, stderr=subprocess.STDOUT)
    try:
        wait_until(ready, timeout=60)
        yield package
    finally:
        server.kill()
        server.wait()


def test_the_address_the_server_prints_opens_this_version(running_package):
    [address] = ADDRESS.findall(_window(running_package))
    assert address == start.page_url(BACKEND.parent, address.partition("/?")[0])
    assert httpx.get(address, trust_env=False).text == PAGE
    [log] = (running_package / "data" / "logs").iterdir()
    assert ADDRESS.findall(log.read_text(encoding="utf-8")) == [address]


def test_the_window_shows_no_color_codes(running_package):
    assert "\x1b" not in _window(running_package)


@pytest.mark.parametrize("use_colors", [False, True], ids=["plain", "colored"])
def test_a_version_with_a_plus_sign_is_escaped(monkeypatch, use_colors):
    server = logging.getLogger("uvicorn.error")
    monkeypatch.setattr(server, "filters", [])
    show_version_in_address("v0.2.1.400+local")
    line = server.makeRecord(server.name, logging.INFO, "", 0, "%s://%s:%d", ("http", "127.0.0.1", 8000), None,
                             extra={"color_message": "%s://%s:%d"})

    server.filter(line)

    assert DefaultFormatter(use_colors=use_colors).format(line) == "http://127.0.0.1:8000/?v=v0.2.1.400%2Blocal"
