from __future__ import annotations

import time

TIMEOUT = 30


def wait_until(condition, timeout: float = TIMEOUT, progress=lambda: "") -> None:
    seen, deadline = progress(), time.monotonic() + timeout
    while not condition():
        if (now := progress()) != seen:
            seen, deadline = now, time.monotonic() + timeout
        assert time.monotonic() < deadline, f"等太久{seen}"
        time.sleep(0.02)
