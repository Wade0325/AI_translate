from __future__ import annotations

import time

TIMEOUT = 30


def wait_until(condition, timeout: float = TIMEOUT, so_far=lambda: "") -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"等太久{so_far()}"
        time.sleep(0.02)


def cancel_when_dispatched(api, file_uid: str, timeout: float = TIMEOUT) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = api.post(f"/api/v1/transcription/{file_uid}/cancel")
        assert response.status_code == 200
        if response.json()["cancelled"]:
            return response.json()
        time.sleep(0.02)
    raise AssertionError(f"{file_uid} 一直沒有派送")
