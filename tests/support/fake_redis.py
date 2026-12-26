"""fakeredis 用 ``asyncio.wait_for`` 等，而 Python 3.11 的 ``wait_for`` 遇到取消和訊息剛好一起到時，
會把取消丟掉（python/cpython#86296，3.12 才修好）：訂閱停不下來，關閉 API 的測試就一直等下去，
CI 因此卡住過（#426）。真的 redis-py 用 ``asyncio.timeout`` 等，不會丟掉取消；這裡改成和它一樣。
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
                return await super().can_read(None)
        except TimeoutError:
            return False


def fake_redis_run_mode(server: fakeredis.FakeServer) -> CeleryRedisRunMode:
    return CeleryRedisRunMode(
        fakeredis.FakeRedis(server=server),
        lambda: fakeredis.aioredis.FakeRedis(server=server, decode_responses=True, connection_class=_Connection))
