from __future__ import annotations

import time

TIMEOUT = 30


def wait_until(condition, timeout: float = TIMEOUT, so_far=lambda: "") -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"等太久{so_far()}"
        time.sleep(0.02)
