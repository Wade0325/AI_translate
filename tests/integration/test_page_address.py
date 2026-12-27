import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx

from app.utils.logger import show_version_in_address
from tests.support.waiting import wait_until
from tools.portable import start

BACKEND = Path(__file__).resolve().parents[2] / "backend"
ADDRESS = re.compile(r"http://127\.0\.0\.1[^\s\x1b]*")
PAGE = "<html>這一版的畫面</html>"


def test_the_address_the_server_prints_opens_this_version(tmp_path):
    index = tmp_path / "frontend" / "dist" / "index.html"
    index.parent.mkdir(parents=True)
    index.write_text(PAGE, encoding="utf-8")
    env = {**os.environ, **start.server_env(tmp_path)}
    env.pop("DATABASE_URL", None)
    window = tmp_path / "window.txt"

    def shown() -> str:
        return window.read_text(encoding="utf-8", errors="replace")

    def ready() -> bool:
        assert server.poll() is None, shown()
        return "Uvicorn running on" in shown()

    with window.open("wb") as output:
        # 使用者的視窗是主控台，Uvicorn 印的是另外一份帶顏色的文字；日誌檔裡是不帶顏色的
        server = subprocess.Popen([sys.executable, *start.server_command(tmp_path, 0)[1:], "--use-colors"],
                                  cwd=BACKEND, env=env, stdout=output, stderr=subprocess.STDOUT)
    try:
        wait_until(ready, timeout=60)
        [address] = ADDRESS.findall(shown())
        assert address == start.page_url(BACKEND.parent, address.partition("/?")[0])
        assert httpx.get(address, trust_env=False).text == PAGE
        [log] = (tmp_path / "data" / "logs").iterdir()
        assert ADDRESS.findall(log.read_text(encoding="utf-8")) == [address]
    finally:
        server.kill()
        server.wait()


def test_a_version_with_a_plus_sign_is_escaped(monkeypatch):
    server = logging.getLogger("uvicorn.error")
    monkeypatch.setattr(server, "filters", [])
    show_version_in_address("v0.2.1.400+local")
    line = server.makeRecord(server.name, logging.INFO, "", 0, "%s://%s:%d", ("http", "127.0.0.1", 8000), None)

    server.filter(line)

    assert line.getMessage() == "http://127.0.0.1:8000/?v=v0.2.1.400%2Blocal"
