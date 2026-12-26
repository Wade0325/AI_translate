import asyncio
from contextlib import aclosing, asynccontextmanager, suppress
from datetime import datetime

import fakeredis
import pytest

from app.runtime.in_process import InProcessRunMode
from tests.support.fake_redis import fake_redis_run_mode


def _in_process():
    return InProcessRunMode(concurrency=1)


def _redis():
    return fake_redis_run_mode(fakeredis.FakeServer())


@pytest.fixture(params=[_in_process, _redis], ids=["in_process", "redis"])
def mode(request):
    m = request.param()
    yield m
    m.close()


def test_cancel_flag_lifecycle(mode):
    assert mode.is_cancel_requested("task-a") is False
    mode.request_cancel("task-a")
    assert mode.is_cancel_requested("task-a") is True
    assert mode.is_cancel_requested("task-b") is False
    mode.clear_cancel("task-a")
    assert mode.is_cancel_requested("task-a") is False
    mode.clear_cancel("task-a")


def test_cancel_request_is_idempotent(mode):
    mode.request_cancel("task-a")
    mode.request_cancel("task-a")
    mode.clear_cancel("task-a")
    assert mode.is_cancel_requested("task-a") is False


def test_an_ended_task_leaves_a_newer_task_of_the_same_file_alone(mode):
    mode.request_cancel("task-old")
    mode.request_cancel("task-new")

    mode.clear_cancel("task-old")

    assert mode.is_cancel_requested("task-new") is True


def test_empty_task_id_liveness_is_unknown(mode):
    assert mode.is_alive("") is None


@asynccontextmanager
async def _subscription(mode):
    """對訂閱 generator 套逾時會把它取消掉，所以由背景 task 消費。"""
    inbox: asyncio.Queue = asyncio.Queue()

    async def pump():
        async with aclosing(mode.subscribe()) as messages:
            async for msg in messages:
                inbox.put_nowait(msg)

    task = asyncio.create_task(pump())
    try:
        for _ in range(40):
            await asyncio.to_thread(mode.publish, {"client_id": "warmup"})
            try:
                await asyncio.wait_for(inbox.get(), 0.05)
                break
            except asyncio.TimeoutError:
                continue
        else:
            raise AssertionError("訂閱端一直沒收到暖身訊息")
        yield _Inbox(inbox, task)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class _Inbox:
    def __init__(self, queue, task):
        self._queue = queue
        self.task = task

    async def next(self):
        while True:
            msg = await asyncio.wait_for(self._queue.get(), 2.0)
            if msg.get("client_id") != "warmup":
                return msg


def test_published_messages_arrive_in_order(mode):
    async def main():
        async with _subscription(mode) as inbox:
            def worker():
                for i in range(5):
                    mode.publish({"client_id": "c1", "seq": i})

            await asyncio.to_thread(worker)
            return [await inbox.next() for _ in range(5)]

    received = asyncio.run(main())
    assert [m["seq"] for m in received] == [0, 1, 2, 3, 4]
    assert all(m["client_id"] == "c1" for m in received)


def test_published_message_is_json_roundtripped(mode):
    async def main():
        async with _subscription(mode) as inbox:
            await asyncio.to_thread(mode.publish, {
                "client_id": "c1",
                "status_text": "處理中",
                "ts": datetime(2026, 1, 1, 12, 0, 0),
                "result": {"segments": [1, 2]},
            })
            return await inbox.next()

    msg = asyncio.run(main())
    assert msg["status_text"] == "處理中"
    assert msg["result"] == {"segments": [1, 2]}
    assert msg["ts"] == str(datetime(2026, 1, 1, 12, 0, 0))


def test_every_subscriber_receives_each_message(mode):
    async def main():
        async with _subscription(mode) as a, _subscription(mode) as b:
            await asyncio.to_thread(mode.publish, {"client_id": "c1", "seq": 1})
            return await a.next(), await b.next()

    first, second = asyncio.run(main())
    assert first == second == {"client_id": "c1", "seq": 1}


@pytest.mark.parametrize("steps", range(4))
def test_cancelling_a_subscription_as_a_message_arrives_ends_it(mode, steps):
    async def main():
        async with _subscription(mode) as inbox:
            mode.publish({"client_id": "c1"})
            for _ in range(steps):
                await asyncio.sleep(0)
            inbox.task.cancel()
            done, _ = await asyncio.wait([inbox.task], timeout=2)
            return bool(done)

    assert asyncio.run(main()), "取消之後 2 秒，訂閱還沒停下來"


def test_publish_without_subscriber_is_dropped_silently(mode):
    mode.publish({"client_id": "nobody"})
