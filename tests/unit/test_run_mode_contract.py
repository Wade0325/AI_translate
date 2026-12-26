"""執行模式的契約測試：同一組測試跑行程內轉接器與 Redis 轉接器（fakeredis）。

涵蓋兩者共有的行為：狀態廣播與訂閱、取消旗標的要求／查詢／清除。
派送、撤銷與存活查詢各自測：Celery 的見 tests/integration/test_docker_mode_dispatch.py，
行程內執行緒池的（含重試）見 test_local_executor.py。
"""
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


# ── 取消旗標 ────────────────────────────────────────────────────────────

def test_cancel_flag_lifecycle(mode):
    assert mode.is_cancel_requested("task-a") is False
    mode.request_cancel("task-a")
    assert mode.is_cancel_requested("task-a") is True
    # 其他任務不受影響
    assert mode.is_cancel_requested("task-b") is False
    mode.clear_cancel("task-a")
    assert mode.is_cancel_requested("task-a") is False
    # 重複清除不報錯
    mode.clear_cancel("task-a")


def test_cancel_request_is_idempotent(mode):
    mode.request_cancel("task-a")
    mode.request_cancel("task-a")
    mode.clear_cancel("task-a")
    assert mode.is_cancel_requested("task-a") is False


def test_an_ended_task_leaves_a_newer_task_of_the_same_file_alone(mode):
    # 同一個檔案取消之後重新轉錄，新的也取消了，舊的這時才停下、清掉旗標：新的照樣要停下
    mode.request_cancel("task-old")
    mode.request_cancel("task-new")

    mode.clear_cancel("task-old")

    assert mode.is_cancel_requested("task-new") is True


# ── 存活查詢 ────────────────────────────────────────────────────────────

def test_empty_task_id_liveness_is_unknown(mode):
    assert mode.is_alive("") is None


# ── 狀態廣播與訂閱 ──────────────────────────────────────────────────────

@asynccontextmanager
async def _subscription(mode):
    """在背景訂閱，把收到的訊息放進佇列；暖身到訂閱生效後才交出佇列。

    對訂閱 generator 套逾時會把它取消掉，所以由背景 task 消費，測試只對佇列設逾時。
    """
    inbox: asyncio.Queue = asyncio.Queue()

    async def pump():
        async with aclosing(mode.subscribe()) as messages:
            async for msg in messages:
                inbox.put_nowait(msg)

    task = asyncio.create_task(pump())
    try:
        # 反覆廣播暖身訊息直到收到：之後廣播的訊息保證送得到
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
        self.task = task  # 在背景訂閱的 task

    async def next(self):
        """下一則非暖身訊息。"""
        while True:
            msg = await asyncio.wait_for(self._queue.get(), 2.0)
            if msg.get("client_id") != "warmup":
                return msg


def test_published_messages_arrive_in_order(mode):
    async def main():
        async with _subscription(mode) as inbox:
            def worker():
                # 從 worker 執行緒廣播，對齊任務端的呼叫方式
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
    # datetime 經 default=str 轉為字串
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
    """關閉 API 就是取消訂閱，任務的狀態可能剛好在那一刻送到：訂閱照樣要停下來，不然 API 關不掉。"""
    async def main():
        async with _subscription(mode) as inbox:
            mode.publish({"client_id": "c1"})
            for _ in range(steps):  # 訊息送到之後，事件迴圈走幾步才取消
                await asyncio.sleep(0)
            inbox.task.cancel()
            done, _ = await asyncio.wait([inbox.task], timeout=2)
            return bool(done)

    assert asyncio.run(main()), "取消之後 2 秒，訂閱還沒停下來"


def test_publish_without_subscriber_is_dropped_silently(mode):
    # 沒有訂閱端時不拋例外
    mode.publish({"client_id": "nobody"})
