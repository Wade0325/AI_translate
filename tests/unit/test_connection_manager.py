"""只測 WebSocket 的連線；#439 拿掉 WebSocket 時一起刪。"""
import asyncio

from app.websocket.manager import ConnectionManager

STATUS = {"client_id": "uid", "status_code": "PROCESSING"}


class FakeWebSocket:
    def __init__(self):
        self.sent = []
        self.close_code = None

    async def accept(self):
        pass

    async def send_json(self, message):
        self.sent.append(message)

    async def close(self, code=1000):
        self.close_code = code


class DiesWhileSending(FakeWebSocket):
    def __init__(self, meanwhile=None):
        super().__init__()
        self._meanwhile = meanwhile

    async def send_json(self, message):
        if self._meanwhile is not None:
            await self._meanwhile()
        raise ConnectionResetError("連線已經斷了")


def test_old_connection_cleanup_keeps_the_new_connection():
    manager = ConnectionManager()
    old, new = FakeWebSocket(), FakeWebSocket()

    async def main():
        await manager.connect(old, "uid")
        await manager.connect(new, "uid")
        manager.disconnect("uid", old)
        await manager.send_personal_message(STATUS, "uid")

    asyncio.run(main())
    assert new.sent == [STATUS]
    assert new.close_code is None


def test_closing_the_old_connection_keeps_the_new_connection():
    manager = ConnectionManager()
    old, new = FakeWebSocket(), FakeWebSocket()

    async def main():
        await manager.connect(old, "uid")
        await manager.connect(new, "uid")
        await manager.close("uid", old, code=1011)
        await manager.send_personal_message(STATUS, "uid")

    asyncio.run(main())
    assert new.sent == [STATUS]
    assert new.close_code is None
    assert old.close_code == 1011


def test_failed_send_on_the_old_connection_keeps_the_new_connection():
    manager = ConnectionManager()
    new = FakeWebSocket()
    old = DiesWhileSending(meanwhile=lambda: manager.connect(new, "uid"))

    async def main():
        await manager.connect(old, "uid")
        await manager.send_personal_message(STATUS, "uid")
        await manager.send_personal_message(STATUS, "uid")

    asyncio.run(main())
    assert new.sent == [STATUS]
    assert new.close_code is None


def test_a_connection_for_one_task_only_gets_its_messages():
    manager = ConnectionManager()
    ws = FakeWebSocket()
    late, own = {**STATUS, "task_uuid": "earlier"}, {**STATUS, "task_uuid": "later"}

    async def main():
        await manager.connect(ws, "uid", "later")
        for message in (late, own):
            await manager.send_personal_message(message, "uid")

    asyncio.run(main())
    assert ws.sent == [own]
    assert ws.close_code is None


def test_disconnecting_the_only_connection_unregisters_it():
    manager = ConnectionManager()
    ws = FakeWebSocket()

    async def main():
        await manager.connect(ws, "uid")
        manager.disconnect("uid", ws)
        await manager.send_personal_message(STATUS, "uid")

    asyncio.run(main())
    assert manager.active_connections == {}
    assert ws.sent == []


def test_failed_send_on_the_only_connection_closes_and_removes_it():
    manager = ConnectionManager()
    ws = DiesWhileSending()

    async def main():
        await manager.connect(ws, "uid")
        await manager.send_personal_message(STATUS, "uid")

    asyncio.run(main())
    assert manager.active_connections == {}
    assert ws.close_code == 1011
