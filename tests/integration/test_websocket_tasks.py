"""轉錄用的 WebSocket 自己做的事；其他測試用 HTTP 請求送出。#439 拿掉這個 WebSocket 時，這個檔案一起刪。"""
import json
import threading
from contextlib import ExitStack
from dataclasses import replace
from uuid import uuid4

import pytest
from starlette.websockets import WebSocketDisconnect

import main
from app.api.transcription import (
    QUEUED_TEXT,
    SUBMISSION_FAILED_TEXT,
    TASK_GONE,
    start_transcription_task_sync,
)
from app.core.config import get_settings
from app.core.error_codes import ErrorCode
from app.core.task_status import TaskStatus
from app.runtime import run_mode
from tests.support.db_faults import assert_logged_without, rejected_row, writes_fail
from tests.support.fake_provider import FAKE_MODEL, Fail
from tests.support.run_modes import run_mode_with, unreachable
from tests.support.task_api import (
    cancel,
    current_tasks,
    follow,
    leftovers,
    ping,
    post_task,
    receive,
    receive_until,
    receive_until_text,
    run_task,
    send_task,
    stored_segments,
    until_ended,
    upload,
)
from tests.support.waiting import TIMEOUT, wait_until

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


def test_queued_reaches_the_page_before_the_task_is_handed_over(api, fake):
    fake.script = [list(LINES)]
    handing_over, let_go = threading.Event(), threading.Event()
    hand_over = run_mode.get().submit_transcription

    def slow(*args) -> None:
        handing_over.set()
        let_go.wait(TIMEOUT)
        hand_over(*args)

    filename = upload(api)
    with run_mode_with(submit_transcription=slow), api.websocket_connect("/api/v1/ws/uid-announced") as ws:
        submit(ws, filename)
        assert handing_over.wait(TIMEOUT)
        queued = receive(ws)
        let_go.set()
        rest = receive_until(ws, *ENDED)

    assert queued["status_text"] == QUEUED_TEXT
    assert QUEUED_TEXT not in [m["status_text"] for m in rest]
    assert rest[-1]["status_code"] == TaskStatus.COMPLETED


def test_a_page_that_is_slow_to_receive_does_not_hold_up_other_submissions(api, fake):
    fake.script = [list(LINES)] * 2
    reached, received = threading.Event(), threading.Event()

    def slow_page() -> None:
        reached.set()
        received.wait(TIMEOUT)

    request = json.dumps({"filename": upload(api, "slow-page.wav"), "original_filename": "slow-page.wav",
                          "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja"})
    task_uuid = str(uuid4())
    slow = threading.Thread(target=start_transcription_task_sync,
                            args=(request, "uid-slow-page", task_uuid, slow_page))
    slow.start()
    try:
        assert reached.wait(TIMEOUT)
        assert run_task(api, "uid-not-held-up")[-1]["status_code"] == TaskStatus.COMPLETED
        assert api.get(f"/api/v1/history/{task_uuid}").status_code == 404
    finally:
        received.set()
        slow.join(TIMEOUT)
    assert until_ended(task_uuid)[-1]["status_code"] == TaskStatus.COMPLETED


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


def not_submitted(api, file_uid: str, request: dict) -> tuple[list[dict], int]:
    """送出之後收到的每一則，和連線關閉時的代碼。"""
    messages = []
    with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws, pytest.raises(WebSocketDisconnect) as closed:
        ws.send_json(request)
        while True:
            messages.append(receive(ws))
    return messages, closed.value.code


def test_error_while_handing_over_the_task_fails_it_with_a_fixed_message(api, data_dir, app_log):
    request = {"filename": upload(api), "original_filename": "voice.wav", "provider": "fake",
               "model": FAKE_MODEL, "source_lang": "ja"}
    with run_mode_with(submit_transcription=unreachable):
        [queued, failed], code = not_submitted(api, "uid-not-handed-over", request)

    assert queued["status_text"] == QUEUED_TEXT
    assert (failed["status_code"], failed["status_text"]) == (TaskStatus.FAILED, SUBMISSION_FAILED_TEXT)
    assert (failed["error_code"], failed["error_message"]) == (ErrorCode.SUBMIT_FAILED, None)
    assert code == 1011
    assert api.get("/api/v1/history").json()["total"] == 0
    assert leftovers(data_dir) == []
    assert api.post("/api/v1/transcription/uid-not-handed-over/cancel").json()["reason"] == "not-started"
    assert "ConnectionError" in "\n".join(app_log)


def test_malformed_request_fails_without_dispatching(api, fake):
    [failed], code = not_submitted(api, "uid-malformed", {"filename": "a.wav"})

    assert (failed["status_code"], failed["status_text"]) == (TaskStatus.FAILED, SUBMISSION_FAILED_TEXT)
    assert code == 1011
    assert fake.calls == []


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


class TestReTranscriptionBeforeTheOldConnectionEnds:
    PATH = "/api/v1/ws/uid-retranscribe"

    @pytest.fixture(autouse=True)
    def _script(self, fake):
        fake.script = [list(LINES)] * 2

    def test_old_connection_disconnecting_afterwards_keeps_the_new_one(self, api):
        with ExitStack() as old_connection:
            old = old_connection.enter_context(api.websocket_connect(self.PATH))
            submit(old, upload(api))
            assert receive_until(old, *ENDED)[-1]["status_code"] == TaskStatus.COMPLETED

            with api.websocket_connect(self.PATH) as ws:
                old_connection.close()
                submit(ws, upload(api))
                assert receive_until(ws, *ENDED)[-1]["status_code"] == TaskStatus.COMPLETED

    def test_old_connection_failing_afterwards_keeps_the_new_one(self, api):
        with api.websocket_connect(self.PATH) as old:
            submit(old, upload(api))
            assert receive_until(old, *ENDED)[-1]["status_code"] == TaskStatus.COMPLETED

            with api.websocket_connect(self.PATH) as ws:
                ping(old)
                submit(ws, upload(api))
                assert receive_until(ws, *ENDED)[-1]["status_code"] == TaskStatus.COMPLETED


def test_a_file_transcribed_again_right_after_the_cancel_hears_nothing_from_the_old_task(api, fake):
    fake.model_capabilities = replace(fake.model_capabilities, single_pass_seconds=5.0)
    fake.ignores_cancel = True
    fake.holds = [threading.Event()]
    fake.script = [[(0.2, 1.5, 0, text)] for text in ("舊的第一段。", "第一段。", "第二段。")]
    path = "/api/v1/ws/uid-again-at-once"
    with api.websocket_connect(path) as ws:
        submit(ws, upload(api))
        old = receive(ws)["task_uuid"]
        assert fake.started.wait(TIMEOUT)
        assert cancel(api, old)["cancelled"] is True
        receive_until(ws, TaskStatus.CANCELLED)
    with api.websocket_connect(path) as ws:
        submit(ws, upload(api))
        queued = receive(ws)
        fake.holds[0].set()
        messages = [queued, *receive_until(ws, *ENDED)]

    assert {m["task_uuid"] for m in messages} == {queued["task_uuid"]}
    end = messages[-1]
    assert end["status_code"] == TaskStatus.COMPLETED
    assert [s["text"] for s in stored_segments(api, end["task_uuid"])] == ["第一段。", "第二段。"]
    assert api.get(f"/api/v1/history/{old}").json()["status"] == TaskStatus.CANCELLED
    assert len(fake.calls) == 3


class TestReattachAfterTheConnectionDrops:
    @pytest.fixture(autouse=True)
    def _script(self, fake):
        fake.script = [list(LINES)] * 2

    def send_and_drop(self, api, file_uid: str) -> str:
        filename = upload(api)
        with api.websocket_connect(f"/api/v1/ws/{file_uid}") as ws:
            submit(ws, filename)
            return receive(ws)["task_uuid"]

    @pytest.mark.parametrize("step", [None, Fail("模型壞掉了")], ids=["completed", "failed"])
    def test_task_that_ended_while_disconnected_is_reported_as_it_was_announced(
            self, api, fake, step):
        if step is not None:
            fake.script = [step]
        announced = until_ended(self.send_and_drop(api, "uid-ended-offline"))[-1]

        with follow(api, "uid-ended-offline", announced["task_uuid"]) as ws:
            assert receive(ws) == announced

    def test_cancelled_task_is_reported_as_cancelled(self, api, fake):
        fake.hold = threading.Event()
        task_uuid = self.send_and_drop(api, "uid-cancelled-offline")
        assert fake.started.wait(TIMEOUT)
        assert cancel(api, task_uuid)["cancelled"] is True

        with follow(api, "uid-cancelled-offline", task_uuid) as ws:
            state = receive(ws)
        assert (state["status_code"], state["status_text"]) == (TaskStatus.CANCELLED, "已取消")

    def test_running_task_keeps_reporting_to_the_new_connection(self, api, fake):
        fake.hold = threading.Event()
        task_uuid = self.send_and_drop(api, "uid-running-offline")
        assert fake.started.wait(TIMEOUT)

        with follow(api, "uid-running-offline", task_uuid) as ws:
            state = receive(ws)
            fake.hold.set()
            rest = receive_until(ws, *ENDED)

        assert (state["status_code"], state["status_text"]) == (TaskStatus.PROCESSING, "處理中")
        assert rest[-1]["status_code"] == TaskStatus.COMPLETED
        assert {m["task_uuid"] for m in [state, *rest]} == {task_uuid}

    def test_queued_task_reports_queued_then_its_turn(self, api, fake):
        fake.hold = threading.Event()
        send_task(api, "uid-ahead-offline")
        assert fake.started.wait(TIMEOUT)
        task_uuid = self.send_and_drop(api, "uid-queued-offline")

        with follow(api, "uid-queued-offline", task_uuid) as ws:
            state = receive(ws)
            fake.hold.set()
            turn = receive_until(ws, *ENDED)

        assert (state["status_code"], state["status_text"]) == (TaskStatus.PROCESSING, QUEUED_TEXT)
        assert turn[-1]["status_code"] == TaskStatus.COMPLETED
        assert {m["task_uuid"] for m in turn} == {task_uuid}

    def test_task_unknown_to_the_server_is_reported_as_interrupted(self, api):
        task_uuid = "4f6c1b0e-6d1a-4a8e-9a43-3f0a2f1d7c55"
        with follow(api, "uid-unknown", task_uuid) as ws:
            state = receive(ws)

        assert state == {
            "client_id": "uid-unknown", "file_uid": "uid-unknown", "task_uuid": task_uuid,
            "status_code": TaskStatus.FAILED, "status_text": f"任務失敗: {TASK_GONE.detail}",
            "error_code": ErrorCode.INTERRUPTED, "error_message": TASK_GONE.detail,
        }

    @pytest.mark.parametrize("swept", [True, False], ids=["after-startup-sweep", "record-left-processing"])
    def test_task_lost_in_a_restart_is_reported_as_interrupted(self, api, fake, monkeypatch, swept):
        fake.hold = threading.Event()
        task_uuid = self.send_and_drop(api, "uid-restarted")
        assert fake.started.wait(TIMEOUT)
        with run_mode_with(is_alive=lambda task_id: False):
            if swept:
                monkeypatch.setattr(get_settings(), "stale_processing_max_age_hours", 0)
                main.end_unfinished_tasks()
            with follow(api, "uid-restarted", task_uuid) as ws:
                state = receive(ws)
        fake.hold.set()

        assert (state["status_code"], state["error_code"]) == (TaskStatus.FAILED, ErrorCode.INTERRUPTED)
        assert state["task_uuid"] == task_uuid
