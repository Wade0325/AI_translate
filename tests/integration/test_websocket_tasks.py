"""轉錄用的 WebSocket 自己做的事；其他測試用 HTTP 請求送出。#439 拿掉這個 WebSocket 時，這個檔案一起刪。"""
import threading

import pytest
from starlette.websockets import WebSocketDisconnect

from app.api.transcription import QUEUED_TEXT, SUBMISSION_FAILED_TEXT
from app.core.task_status import TaskStatus
from tests.support.db_faults import assert_logged_without, rejected_row, writes_fail
from tests.support.fake_provider import FAKE_MODEL
from tests.support.task_api import (
    current_tasks,
    follow,
    post_task,
    receive,
    receive_until,
    receive_until_text,
    send_task,
    until_ended,
    upload,
)
from tests.support.waiting import wait_until

LINES = [(0.2, 1.5, 0, "おはよう。"), (2.3, 3.6, 1, "こんにちは。")]
ENDED = (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)


@pytest.fixture
def test_engine(own_database):
    return own_database


@pytest.fixture
def api(api, fake):
    return api


def submit(ws, filename: str, **fields) -> None:
    ws.send_json({"filename": filename, "original_filename": "voice.wav", "provider": "fake", "model": FAKE_MODEL,
                  "source_lang": "ja", **fields})


def test_the_page_that_sent_a_file_hears_every_status_from_queued_to_completed(api, fake):
    fake.script = [list(LINES)]
    filename = upload(api)
    with api.websocket_connect("/api/v1/ws/uid-heard") as ws:
        submit(ws, filename)
        queued, *heard = receive_until(ws, *ENDED)

    assert (queued["status_code"], queued["status_text"]) == (TaskStatus.PROCESSING, QUEUED_TEXT)
    assert heard == until_ended(queued["task_uuid"])
    assert heard[-1]["status_code"] == TaskStatus.COMPLETED
    assert "こんにちは。" in heard[-1]["result"]["transcripts"]["srt"]


@pytest.mark.parametrize("fields", [
    {"model": "no-such-model"}, {"service_tier": "flex"}, {"api_keys": "a-plaintext-key"},
    {"filename": "../app.db"}, {"filename": "already-swept-away.wav"},
], ids=["unknown-model", "unsupported-mode", "plaintext-key", "unsafe-filename", "missing-upload"])
def test_a_refusal_reads_the_same_as_over_http_and_closes_the_connection(api, fields):
    answer = post_task(api, "uid-refused", **fields).json()
    request = {"filename": upload(api), **fields}

    with api.websocket_connect("/api/v1/ws/uid-refused") as ws:
        submit(ws, **request)
        message = receive(ws)
        with pytest.raises(WebSocketDisconnect) as closed:
            receive(ws)

    assert message == {
        "client_id": "uid-refused", "file_uid": "uid-refused", "status_code": TaskStatus.FAILED,
        "status_text": answer["detail"], "error_code": answer["error_code"],
        "error_message": answer["error_message"]}
    assert closed.value.code == 1008


def test_a_file_that_cannot_be_recorded_gets_a_fixed_message_and_the_log_leaves_out_the_row(
        api, test_engine, app_log):
    name = "社長との面談_極秘.wav"
    filename = upload(api)
    with writes_fail(test_engine, "transcription_logs", "INSERT", rejected_row("transcription_logs", name)), \
            api.websocket_connect("/api/v1/ws/uid-not-recorded") as ws:
        submit(ws, filename, original_filename=name)
        failed = receive_until(ws, TaskStatus.FAILED)[-1]
        with pytest.raises(WebSocketDisconnect) as closed:
            receive(ws)

    assert (failed["status_text"], closed.value.code) == (SUBMISSION_FAILED_TEXT, 1011)
    assert_logged_without(app_log, name)


SAME_AS_LISTED = ("status_text", "progress_notice", "error_code", "error_message")


def told(status: dict) -> dict:
    return {field: status.get(field) for field in SAME_AS_LISTED}


def test_a_task_reads_the_same_on_its_websocket_as_in_the_list(api, fake):
    fake.script = [list(LINES)] * 2
    first, second = fake.holds = [threading.Event(), threading.Event()]
    fake.reports = ["轉到一半了"]
    fake.notice = "可用的記憶體不夠"
    send_task(api, "uid-ahead", "ahead.wav")
    wait_until(lambda: len(fake.calls) == 1)
    task_uuid = send_task(api, "uid-both", "both.wav")

    with follow(api, "uid-both", task_uuid) as ws:
        waiting = receive(ws)
        assert told(current_tasks(api)["queued"][0]) == told(waiting)

        first.set()
        running = receive_until_text(ws, fake.reports[-1])
        assert running["progress_notice"] == fake.notice
        assert told(current_tasks(api)["processing"][0]) == told(running)
        second.set()
