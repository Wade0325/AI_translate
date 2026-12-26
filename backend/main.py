import hashlib
import os
from mimetypes import guess_type
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import NotModifiedResponse, PathLike
from starlette.types import Scope
from contextlib import asynccontextmanager
from pathlib import Path
from app.api import diagnostics
from app.api import local_data
from app.api import local_models
from app.api import meetings
from app.api import model_manager
from app.api import providers
from app.api import transcription
from app.api import upload
from app.api import batch
from app.api import history
from app.api import tasks
from app.api import transcripts
from app.api import vad
from app.websocket.manager import manager as websocket_manager

from app.core.api_access import api_docs_urls, restrict_access
from app.core.config import get_settings
from app.core.version import APP_VERSION
from app.runtime import run_mode
from app.meetings import organizer
from app.database.session import (
    init_db, SessionLocal, traceback_without_db_details, without_db_details)
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.services import audio_store
from app.tasks import batch_core, older_batches, transcribe_core
from app.transcription.local import model_process
from app.utils.logger import setup_logger, start_log_file, stop_log_file

logger = setup_logger(__name__)


def end_unfinished_tasks() -> None:
    """上一次執行時沒有結束的單檔任務記成失敗。出錯時只記 log，照樣啟動。

    免安裝模式的任務跑在本行程內，重新啟動之後一定已經停了：排隊中與處理中的都收，錄音搬進保留區。Docker 模式的
    佇列在 Redis、轉錄在 worker，API 重新啟動時都還在：排隊中的不動，處理中的超過時限才當成 worker 中途被終止了。
    """
    settings = get_settings()
    try:
        if settings.is_standalone:
            ended = transcribe_core.end_interrupted_tasks()
        else:
            with SessionLocal() as db:
                ended = TranscriptionLogRepository().mark_stale_processing_failed(
                    db, settings.stale_processing_max_age_hours)
        if ended:
            logger.info(f"啟動清掃：收拾了上一次沒有結束的 {ended} 個單檔任務")
    except Exception as e:
        logger.warning(f"啟動清掃沒有結束的單檔任務失敗: {without_db_details(e)}")


def end_interrupted_minutes() -> None:
    """上一次執行時沒有整理完的會議紀錄記成失敗，使用者可以再整理一次。出錯時只記 log，照樣啟動。"""
    try:
        ended = organizer.end_interrupted()
        if ended:
            logger.info(f"啟動清掃：{ended} 份沒有整理完的會議紀錄記成失敗")
    except Exception as e:
        logger.warning(f"啟動清掃沒有整理完的會議紀錄失敗: {without_db_details(e)}")


def purge_stale_uploads() -> None:
    """清掉暫存區裡逾時的上傳檔，還沒結束的單檔任務在用的除外；批次的只看時數。出錯時只記 log，照樣啟動；讀不到
    哪些還在用時就不清。"""
    try:
        with SessionLocal() as db:
            unfinished = TranscriptionLogRepository().unfinished_single_tasks(db)
        audio_store.purge_stale_uploads(in_use={name for _, name in unfinished if name})
    except Exception as e:
        logger.warning(f"清理暫存上傳檔失敗: {without_db_details(e)}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.is_standalone:
        # 免安裝模式把 log 也寫進 data\logs（#231 Q5）：排查問題只能靠使用者附上的日誌檔（ADR-0005）
        logs = settings.data_path / "logs"
        try:
            start_log_file(logs)
            logger.info(f"日誌檔寫在 {logs.resolve()}")
        except OSError as e:
            logger.warning(f"無法建立日誌檔，log 只輸出到主控台: {e}")
    logger.info(f"正在啟動 Mimiji API（版本 {APP_VERSION}）...")

    init_db()

    # 在清理音檔與上傳檔之前：沒有結束的任務要先救回錄音，才不會被當成過期的、沒有人要的清掉
    end_unfinished_tasks()
    if settings.is_standalone:
        end_interrupted_minutes()

    # 舊版送出的批次補上每個檔案的列：之後和這一版的批次一樣復原、取回結果、在任務頁列出檔名
    try:
        with SessionLocal() as db:
            added = older_batches.add_file_rows(db)
        if added:
            logger.info(f"舊版送出的 {added} 個批次補上了每個檔案的列")
    except Exception as e:
        logger.warning(f"替舊版送出的批次補列失敗: {without_db_details(e)}")

    # 清掉超過保留天數的保留音檔（它不是永久保存）
    try:
        audio_store.purge_expired()
    except Exception as e:
        logger.warning(f"清理過期音檔失敗: {e}")
    purge_stale_uploads()

    # 依執行模式選一次轉接器，再啟動 WebSocket 狀態監聽器
    run_mode.get()
    websocket_manager.start()

    # 免安裝模式的批次跑在本行程內：重啟之後，上傳中的批次必定已經停了，記成失敗。Docker 模式由
    # worker 啟動時收（app.celery.celery），API 單獨重啟時 worker 可能還在上傳
    if settings.is_standalone:
        try:
            ended = batch_core.end_stopped_uploads()
            if ended:
                logger.info(f"啟動清掃：{ended} 個上傳時停住的批次記成失敗")
        except Exception as e:
            logger.warning(f"啟動清掃上傳中的批次失敗: {without_db_details(e)}")

    # 預熱 VAD，避免首個任務才載模型
    try:
        from app.transcription.vad.service import initialize_vad_service
        vad_service = initialize_vad_service()
        if vad_service:
            logger.info("VAD 服務已在應用程式啟動時成功初始化")
        else:
            logger.warning("VAD 服務初始化失敗，將在首次使用時延遲載入")
    except Exception as e:
        logger.warning(f"無法預先初始化 VAD 服務: {e}")

    logger.info("應用程式啟動完成")
    try:
        yield
    finally:
        logger.info("應用程式正在關閉...")
        await websocket_manager.shutdown()
        # 用 CPU 轉錄時模型在獨立的行程裡跑（#408）：先結束它們，轉錄中的任務才停得下來、記成中斷
        model_process.stop_all()
        run_mode.close()
        stop_log_file()


app = FastAPI(title="Mimiji API",
              version=APP_VERSION, lifespan=lifespan, **api_docs_urls(get_settings()))


@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, error: SQLAlchemyError) -> JSONResponse:
    """端點沒有自己接住的資料庫例外：log 只記例外類型與原因，回固定訊息的 500。

    例外的文字有 SQL 原文，Postgres 附上的 DETAIL 還可能是寫不進去的整列（任務紀錄與批次的那一列有
    原始檔名與轉錄結果）。traceback 留著出錯的位置，但不帶訊息與成因。
    對 SQLAlchemyError 這種特定類別註冊，Starlette 處理完就不再往上拋，uvicorn 不會連同 traceback
    記進 log；對 Exception 註冊的 handler 處理完照樣往上拋。WebSocket 端點自己接住所有例外。
    """
    logger.error(f"{request.method} {request.url.path} 資料庫出錯:\n"
                 f"{traceback_without_db_details(error)}")
    return JSONResponse(status_code=500,
                        content={"detail": "資料庫出錯了，這次的操作沒有完成，請再試一次；"
                                           "一直失敗的話請回報問題。"})


@app.get("/api/v1/health", tags=["Health"])
def health():
    """launcher / 監控探活用。"""
    return {"status": "ok"}


@app.get("/api/v1/version", tags=["Health"])
def app_version():
    """設定頁顯示的版本號：免安裝版是發布的 tag，從原始碼執行時是 dev（app/core/version.py）。"""
    return {"version": APP_VERSION}


app.include_router(transcription.router, prefix="/api/v1",
                   tags=["Transcription"])
app.include_router(tasks.router, prefix="/api/v1/tasks", tags=["Transcription"])
app.include_router(providers.router, prefix="/api/v1", tags=["Providers"])
app.include_router(model_manager.router,
                   prefix="/api/v1/setting",
                   tags=["Model Settings"])
app.include_router(local_models.router,
                   prefix="/api/v1/setting",
                   tags=["Local Models"])
app.include_router(upload.router, prefix="/api/v1", tags=["Upload"])
app.include_router(batch.router, prefix="/api/v1/batch", tags=["Batch Transcription"])
app.include_router(history.router, prefix="/api/v1/history", tags=["History"])
app.include_router(transcripts.router, prefix="/api/v1/transcripts",
                   tags=["Transcripts"])
app.include_router(vad.router, prefix="/api/v1/vad", tags=["VAD"])
app.include_router(meetings.status_router, prefix="/api/v1/meetings", tags=["Meetings"])
app.include_router(meetings.router, prefix="/api/v1/meetings", tags=["Meetings"])
app.include_router(local_data.router, prefix="/api/v1/local-data", tags=["Local Data"])
app.include_router(diagnostics.router, prefix="/api/v1/diagnostics", tags=["Health"])

# Host 白名單、CORS 與 WebSocket 的 Origin 檢查，依執行模式分開設定（app/core/api_access.py）
restrict_access(app, get_settings())


class _SPAStaticFiles(StaticFiles):
    """服務前端 SPA：未知路徑退回 index.html，讓 react-router 處理。

    /api/ 與 /assets/ 底下沒有的維持 404：前者是 API 錯誤，後者是別的版本的 JS 或 CSS，都不是前端路由。

    換了版本，瀏覽器就要拿到那一版的畫面（#379）。不寫 Cache-Control 時，瀏覽器照檔案時間自己推算可以留
    多久，那段時間不問伺服器。/assets/ 是 Vite 建置的檔，檔名帶內容的雜湊，內容變了檔名就變，可以一直留著；
    其他檔案（index.html、圖示）檔名不變，每次開這個網址都要問。

    按上一頁與還原上次的分頁時，瀏覽器不管 no-cache、直接用手上的那一份，由前端提示使用者重新整理
    （frontend/src/hooks/useVersionChanged.js）。no-store 會讓它們也來問，但是瀏覽器就不一定留著離開的那一頁：
    離開 app 再按上一頁，選好的檔案、轉到一半的畫面會不見。
    """

    @staticmethod
    def _under(path: str, *folders: str) -> bool:
        # Windows 上 StaticFiles 的 path 以反斜線正規化，統一後再判斷
        return path.replace("\\", "/").startswith(folders)

    async def get_response(self, path: str, scope: Scope) -> Response:
        may_be_page = not self._under(path, "api/", "assets/")
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as e:
            if e.status_code == 404 and may_be_page:
                return await super().get_response("index.html", scope)
            raise
        if response.status_code == 404 and may_be_page:
            return await super().get_response("index.html", scope)
        return response

    def file_response(self, full_path: PathLike, stat_result: os.stat_result, scope: Scope,
                      status_code: int = 200) -> Response:
        if self._under(self.get_path(scope), "assets/"):
            response = super().file_response(full_path, stat_result, scope, status_code)
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return response
        # 有沒有變看內容，不看檔案時間與大小：降版時新資料夾的檔案比較舊，而兩版的 index.html 常常一樣大。
        # 也不把時間交給瀏覽器：v0.1.0 的伺服器看到瀏覽器的時間比較新就回「沒有變」，降回去會一直是新版的畫面
        content = Path(full_path).read_bytes()  # 都很小：最大的圖示 2.6 KB
        response = Response(content, status_code, media_type=guess_type(full_path)[0] or "text/plain", headers={
            "Cache-Control": "no-cache", "ETag": f'"{hashlib.sha256(content).hexdigest()}"'})
        if self.is_not_modified(response.headers, Headers(scope=scope)):
            return NotModifiedResponse(response.headers)
        return response

    def is_not_modified(self, response_headers: Headers, request_headers: Headers) -> bool:
        # 瀏覽器帶了 ETag 就只看 ETag（RFC 9110 第 13.1.3 節）；Starlette 在 ETag 不同時還會看時間
        if "if-none-match" in request_headers:
            request_headers = Headers({"if-none-match": request_headers["if-none-match"]})
        return super().is_not_modified(response_headers, request_headers)


# 免安裝模式：FastAPI 同源直接服務 frontend/dist（前端 API/WS 都是
# 相對路徑，無需任何前端修改）；Docker 模式維持 Vite dev server，不掛載
_static_path = get_settings().static_path
if _static_path is not None:
    if _static_path.is_dir():
        app.mount("/", _SPAStaticFiles(directory=str(_static_path), html=True),
                  name="spa")
        logger.info(f"前端靜態檔已掛載: {_static_path}")
    else:
        logger.warning(
            f"找不到前端靜態檔目錄 {_static_path}，僅提供 API（請先 vite build）")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
