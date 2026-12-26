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
    """管理 WebSocket 連線，把執行模式的狀態廣播轉送給對應的連線，並記下每個任務最近的一則。"""

    def __init__(self):
        self.active_connections: Dict[str, _Connection] = {}
        self.latest = LatestStatuses()
        self._listener_task: Optional[asyncio.Task] = None

    async def connect(self, websocket: WebSocket, client_id: str, task_uuid: Optional[str] = None):
        """登記這條連線。給了 ``task_uuid`` 時只轉送那個任務的廣播：同一個檔案重新轉錄時，上一個任務可能還沒停下來，
        它遲到的進度與結果不能送到新的檔案卡。批次的連線不給，收這一批的每一則。
        """
        await websocket.accept()
        # 若同一 client_id 已存在舊連線，先關閉避免洩漏
        old = self.active_connections.get(client_id)
        if old is not None and old.websocket is not websocket:
            logger.info(f"偵測到重複 client_id={client_id}，關閉舊 WebSocket 連線")
            with suppress(Exception):
                await old.websocket.close(code=1000)
        self.active_connections[client_id] = _Connection(websocket, task_uuid)
        logger.info(f"新的 WebSocket 連線: {client_id}")

    def disconnect(self, client_id: str, websocket: WebSocket):
        """把這條連線從登記移除。

        同一個 client_id 已經登記了之後連上的另一條連線時不動它：例如重新轉錄時，伺服器還沒發現
        舊連線斷了，新連線就連上來，舊連線之後才收尾（#203）。
        """
        current = self.active_connections.get(client_id)
        if current is not None and current.websocket is websocket:
            del self.active_connections[client_id]
            logger.info(f"WebSocket 連線關閉: {client_id}")

    async def close(self, client_id: str, websocket: WebSocket, code: int = 1000):
        """關掉這條連線並從登記移除；和 :meth:`disconnect` 一樣不動之後登記的另一條連線。

        這條連線可能已經被新連線換掉、在 :meth:`connect` 裡關掉了，所以關閉時的錯誤不往外丟。
        """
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
            # 送訊息失敗代表連線已斷或不健康，從表中移除並嘗試關閉。等送出的期間可能已經有新連線
            # 登記上來，所以只移除、只關這條
            await self.close(client_id, websocket, code=1011)

    async def _listen(self):
        """訂閱執行模式的狀態廣播，轉送至對應 WebSocket，直到被取消。"""
        from app.runtime import run_mode

        async with aclosing(run_mode.get().subscribe()) as messages:
            async for data in messages:
                try:
                    # 先記下再轉送：畫面收到這一則之後才問的，看得到的一定不比它舊
                    self.latest.remember(data)
                    client_id = data.get("client_id")
                    # 只記狀態碼：訊息的文字與結果帶著檔名與轉錄內容，不寫進 log（#231 Q5）
                    logger.info(f"收到狀態訊息: {data.get('status_code')} (client_id={client_id})")
                    if client_id:
                        await self.send_personal_message(data, client_id)
                except Exception as e:
                    logger.error(f"處理狀態訊息時發生錯誤: {e}")

    def start(self) -> asyncio.Task:
        """由 lifespan 呼叫，在背景啟動狀態監聽器。"""
        if self._listener_task is None or self._listener_task.done():
            self._listener_task = asyncio.create_task(self._listen())
            logger.info("WebSocket 狀態監聽器已在背景啟動。")
        return self._listener_task

    async def shutdown(self):
        """由 lifespan 呼叫，乾淨地關閉 listener 與所有 WebSocket。"""
        if self._listener_task and not self._listener_task.done():
            self._listener_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._listener_task

        # 關閉所有殘餘的 WebSocket
        for client_id, connection in list(self.active_connections.items()):
            with suppress(Exception):
                await connection.websocket.close(code=1001)
            self.active_connections.pop(client_id, None)
        logger.info("ConnectionManager shutdown complete")


# 單例 manager
manager = ConnectionManager()
