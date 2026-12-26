import asyncio
from contextlib import aclosing, suppress
from typing import Dict, NamedTuple, Optional

from fastapi import WebSocket

from app.utils.logger import setup_logger
from app.websocket.latest_status import LatestStatuses

logger = setup_logger(__name__)


class _Connection(NamedTuple):
    websocket: WebSocket
    task_uuid: Optional[str]


class ConnectionManager:
    def __init__(self):
        self.active_connections: Dict[str, _Connection] = {}
        self.latest = LatestStatuses()
        self._listener_task: Optional[asyncio.Task] = None

    async def connect(self, websocket: WebSocket, client_id: str, task_uuid: Optional[str] = None):
        await websocket.accept()
        old = self.active_connections.get(client_id)
        if old is not None and old.websocket is not websocket:
            logger.info(f"偵測到重複 client_id={client_id}，關閉舊 WebSocket 連線")
            with suppress(Exception):
                await old.websocket.close(code=1000)
        self.active_connections[client_id] = _Connection(websocket, task_uuid)
        logger.info(f"新的 WebSocket 連線: {client_id}")

    def disconnect(self, client_id: str, websocket: WebSocket):
        current = self.active_connections.get(client_id)
        if current is not None and current.websocket is websocket:
            del self.active_connections[client_id]
            logger.info(f"WebSocket 連線關閉: {client_id}")

    async def close(self, client_id: str, websocket: WebSocket, code: int = 1000):
        self.disconnect(client_id, websocket)
        with suppress(Exception):
            await websocket.close(code=code)

    async def send_personal_message(self, message: dict, client_id: str):
        connection = self.active_connections.get(client_id)
        if connection is None:
            return
        websocket, task_uuid = connection
        if task_uuid is not None and message.get("task_uuid") != task_uuid:
            return
        try:
            await websocket.send_json(message)
        except Exception as e:
            logger.error(f"傳送訊息至客戶端 {client_id} 時發生錯誤: {e}")
            await self.close(client_id, websocket, code=1011)

    async def _listen(self):
        from app.runtime import run_mode

        async with aclosing(run_mode.get().subscribe()) as messages:
            async for data in messages:
                try:
                    self.latest.remember(data)
                    client_id = data.get("client_id")
                    logger.info(f"收到狀態訊息: {data.get('status_code')} (client_id={client_id})")
                    if client_id:
                        await self.send_personal_message(data, client_id)
                except Exception as e:
                    logger.error(f"處理狀態訊息時發生錯誤: {e}")

    def start(self) -> asyncio.Task:
        if self._listener_task is None or self._listener_task.done():
            self._listener_task = asyncio.create_task(self._listen())
            logger.info("WebSocket 狀態監聽器已在背景啟動。")
        return self._listener_task

    async def shutdown(self):
        if self._listener_task and not self._listener_task.done():
            self._listener_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._listener_task

        for client_id, connection in list(self.active_connections.items()):
            with suppress(Exception):
                await connection.websocket.close(code=1001)
            self.active_connections.pop(client_id, None)
        logger.info("ConnectionManager shutdown complete")


manager = ConnectionManager()
