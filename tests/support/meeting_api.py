from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Optional, Sequence

from fastapi.testclient import TestClient

from app.core.task_status import TaskStatus
from tests.support.fake_provider import FAKE_MODEL, Line
from tests.support.task_api import receive_until, upload
from tests.support.waiting import wait_until

ENDED = ("completed", "failed", "language_model_not_open")


def transcribe(api: TestClient, fake, lines: Sequence[Line], uid: str = "uid-meeting", *,
               name: str = "weekly.wav", **fields: Any) -> str:
    fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
    fake.script.append(list(lines))
    filename = upload(api)
    with api.websocket_connect(f"/api/v1/ws/{uid}") as ws:
        ws.send_json({"filename": filename, "original_filename": name, "provider": "fake", "model": FAKE_MODEL,
                      "source_lang": "zh", **fields})
        end = receive_until(ws, TaskStatus.COMPLETED, TaskStatus.FAILED)[-1]
    assert end["status_code"] == TaskStatus.COMPLETED, end
    return end["task_uuid"]


def add_meeting(api: TestClient, task_uuid: str) -> str:
    response = api.post("/api/v1/meetings", json={"task_uuid": task_uuid})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def meeting(api: TestClient, meeting_id: str) -> dict:
    response = api.get(f"/api/v1/meetings/{meeting_id}")
    assert response.status_code == 200, response.text
    return response.json()


def organized(api: TestClient, meeting_id: str) -> dict:
    wait_until(lambda: meeting(api, meeting_id)["status"] in ENDED)
    return meeting(api, meeting_id)


def item(text: str, *segments: int, **fields: Any) -> dict:
    return {"citations": [{"segment": number, "supports": "matter"} for number in segments], "text": text, **fields}


def extraction(*, decisions: Sequence[dict] = (), action_items: Sequence[dict] = (),
               open_items: Sequence[dict] = (), discussion_points: Sequence[dict] = ()) -> str:
    return json.dumps({"decisions": list(decisions), "action_items": list(action_items),
                       "open_items": list(open_items), "discussion_points": list(discussion_points)},
                      ensure_ascii=False)


def summary(*sentences: tuple[str, Sequence[int]]) -> str:
    return json.dumps({"sentences": [{"text": text, "items": list(items)} for text, items in sentences]},
                      ensure_ascii=False)


def quotes(entry: dict) -> list[tuple[Optional[str], str]]:
    return [(citation["speaker"], citation["text"]) for citation in entry["citations"]]
