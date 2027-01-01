import hashlib
import os
from mimetypes import add_type, guess_type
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
from app.meetings import schedule
from app.database.session import (
    init_db, SessionLocal, traceback_without_db_details, without_db_details)
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.services import audio_store, retained_audio
from app.tasks import batch_core, older_batches, transcribe_core
from app.transcription.local import model_process
from app.utils.logger import setup_logger, show_version_in_address, start_log_file, stop_log_file

logger = setup_logger(__name__)


def end_unfinished_tasks() -> None:
    try:
        if get_settings().is_standalone:
            ended = transcribe_core.end_interrupted_tasks()
        else:
            ended = transcribe_core.end_tasks_left_by_workers()
        if ended:
            logger.info(f"啟動清掃：收拾了上一次沒有結束的 {ended} 個單檔任務")
    except Exception as e:
        logger.warning(f"啟動清掃沒有結束的單檔任務失敗: {without_db_details(e)}")


def resume_meetings() -> None:
    try:
        schedule.resume()
    except Exception as e:
        logger.warning(f"上一次沒有整理完的會議接不回來: {without_db_details(e)}")
    schedule.wake()


def delete_marked_audio() -> None:
    with SessionLocal() as db:
        retained_audio.delete_marked(db)


def purge_expired_audio() -> None:
    try:
        with SessionLocal() as db:
            retained_audio.purge_expired(db)
    except Exception as e:
        logger.warning(f"清理過期音檔失敗: {without_db_details(e)}")


def purge_stale_uploads() -> None:
    try:
        with SessionLocal() as db:
            in_use = TranscriptionLogRepository().audio_names_in_use(db)
        if get_settings().is_standalone:
            audio_store.purge_unused_uploads(in_use)
        else:
            audio_store.purge_stale_uploads(in_use)
    except Exception as e:
        logger.warning(f"清理暫存上傳檔失敗: {without_db_details(e)}")


def clean_up_audio() -> None:
    delete_marked_audio()
    purge_expired_audio()
    purge_stale_uploads()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.is_standalone:
        logs = settings.data_path / "logs"
        try:
            start_log_file(logs)
            logger.info(f"日誌檔寫在 {logs.resolve()}")
        except OSError as e:
            logger.warning(f"無法建立日誌檔，log 只輸出到主控台: {e}")
    logger.info(f"正在啟動 Mimiji API（版本 {APP_VERSION}）...")

    init_db()

    end_unfinished_tasks()

    try:
        with SessionLocal() as db:
            added = older_batches.add_file_rows(db)
        if added:
            logger.info(f"舊版送出的 {added} 個批次補上了每個檔案的列")
    except Exception as e:
        logger.warning(f"替舊版送出的批次補列失敗: {without_db_details(e)}")

    clean_up_audio()

    run_mode.get()
    websocket_manager.start()

    if settings.is_standalone:
        try:
            ended = batch_core.end_stopped_uploads()
            if ended:
                logger.info(f"啟動清掃：{ended} 個上傳時停住的批次記成失敗")
        except Exception as e:
            logger.warning(f"啟動清掃上傳中的批次失敗: {without_db_details(e)}")
        resume_meetings()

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
    """對 SQLAlchemyError 這種特定類別註冊，Starlette 處理完就不再往上拋，uvicorn 不會連同 traceback 記進 log；
    對 Exception 註冊的 handler 處理完照樣往上拋。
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

restrict_access(app, get_settings())


class _SPAStaticFiles(StaticFiles):
    """不寫 Cache-Control 時，瀏覽器照檔案時間自己推算可以留多久，那段時間不問伺服器。

    按上一頁與還原上次的分頁時，瀏覽器不管 no-cache、直接用手上的那一份。
    no-store 會讓它們也來問，但是瀏覽器就不一定留著離開的那一頁：離開 app 再按上一頁，選好的檔案、
    轉到一半的畫面會不見。
    """

    @staticmethod
    def _under(path: str, *folders: str) -> bool:
        # Windows 上 StaticFiles 的 path 以反斜線正規化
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
        content = Path(full_path).read_bytes()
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


# Windows 上 mimetypes 讀登錄檔：有的電腦把 .js 設成 text/plain，瀏覽器不執行，整個畫面空白（#380）
add_type("text/html", ".html")
add_type("text/javascript", ".js")
add_type("text/css", ".css")
add_type("image/svg+xml", ".svg")
add_type("image/png", ".png")

_static_path = get_settings().static_path
if _static_path is not None:
    if _static_path.is_dir():
        app.mount("/", _SPAStaticFiles(directory=str(_static_path), html=True),
                  name="spa")
        show_version_in_address(APP_VERSION)
        logger.info(f"前端靜態檔已掛載: {_static_path}")
    else:
        logger.warning(
            f"找不到前端靜態檔目錄 {_static_path}，僅提供 API（請先 vite build）")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
