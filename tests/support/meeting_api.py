from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Iterable, Optional, Sequence

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.task_status import TaskStatus
from app.database.models import Base
from tests.support.fake_provider import Line
from tests.support.task_api import send_task, stored_segments, until_ended, upload
from tests.support.waiting import wait_until

ENDED = ("completed", "failed")

MEETING_TABLES = tuple(name for name in Base.metadata.tables if name.startswith(("meeting", "minutes")))


def transcribe(api: TestClient, fake, lines: Sequence[Line], uid: str = "uid-meeting", *,
               name: str = "weekly.wav", **fields: Any) -> str:
    task_uuid = start_transcribing(api, fake, lines, uid, name=name, **fields)
    end = until_ended(task_uuid)[-1]
    assert end["status_code"] == TaskStatus.COMPLETED, end
    return task_uuid


def start_transcribing(api: TestClient, fake, lines: Sequence[Line], uid: str, *,
                       name: str = "weekly.wav", **fields: Any) -> str:
    fake.model_capabilities = replace(fake.model_capabilities, remove_silence=False)
    fake.script.append(list(lines))
    return send_task(api, uid, name, filename=upload(api), **{"source_lang": "zh", **fields})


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


def correct(api: TestClient, task_uuid: str, index: int, **change: Any) -> None:
    seg_key = stored_segments(api, task_uuid)[index]["seg_key"]
    assert api.patch(f"/api/v1/transcripts/{task_uuid}/segments/{seg_key}", json=change).status_code == 200


def name(api: TestClient, task_uuid: str, speaker: str, new_name: str) -> None:
    response = api.put(f"/api/v1/transcripts/{task_uuid}/speakers/{speaker}/name", json={"name": new_name})
    assert response.status_code == 200, response.text


def rows_of(db_session: Session, tables: Iterable[str] = MEETING_TABLES) -> dict[str, int]:
    db_session.expire_all()
    return {table: db_session.scalar(select(func.count()).select_from(Base.metadata.tables[table])) or 0
            for table in tables}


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
