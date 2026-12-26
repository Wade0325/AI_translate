"""Docker 模式的執行模式，Redis 換成 fakeredis。

async 連線等訊息的那一步另外換掉。fakeredis 用 ``asyncio.wait_for`` 等，而 Python 3.11 的 ``wait_for`` 遇到取消和
訊息剛好一起到時，會把取消丟掉（python/cpython#86296，3.12 才修好）：訂閱停不下來，關閉 API 的測試就一直等下去，CI 因此
卡住過（#426）。真的 redis-py 用 ``asyncio.timeout`` 等，不會丟掉取消；這裡改成和它一樣。
"""

from __future__ import annotations

import asyncio

import fakeredis
import fakeredis.aioredis

from app.runtime.celery_redis import CeleryRedisRunMode


class _Connection(fakeredis.aioredis.FakeAsyncRedisConnection):
    async def can_read(self, timeout: float | None = 0) -> bool:
        if not timeout:
            return await super().can_read(timeout)
        try:
            async with asyncio.timeout(timeout):
                return await super().can_read(None)  # 不給時限時，wait_for 不會丟掉取消
        except TimeoutError:
            return False


def fake_redis_run_mode(server: fakeredis.FakeServer) -> CeleryRedisRunMode:
    """Celery＋Redis 轉接器，發布、訂閱與取消旗標都在同一個假的 Redis ``server`` 上。"""
    return CeleryRedisRunMode(
        fakeredis.FakeRedis(server=server),
        lambda: fakeredis.aioredis.FakeRedis(server=server, decode_responses=True, connection_class=_Connection))
