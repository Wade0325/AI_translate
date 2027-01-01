import re
import shutil
import uuid
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request, Response, UploadFile, File, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.routing import APIRoute

from app.core.config import get_settings
from app.core.upload_formats import Rejected, check_upload, limits
from app.services import incoming_uploads
from app.utils.audio import EXTRACTED_AUDIO_SUFFIX, AudioExtraction, extract_audio, has_video
from app.utils.logger import setup_logger
from app.utils.paths import resolve_upload_path
from app.utils.recorded_at import read_recorded_at

logger = setup_logger(__name__)

router = APIRouter()


class _Receiving(APIRoute):
    """FastAPI 收完整個檔案才呼叫下面的函式；正在收的，只有路由知道。"""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def receive(request: Request) -> Response:
            with incoming_uploads.receiving():
                return await handle(request)

        return receive


receiving_router = APIRouter(route_class=_Receiving)

settings = get_settings()
TEMP_UPLOADS_DIR = settings.temp_uploads_path

_EXTRACTION_FAILED = {
    AudioExtraction.NO_AUDIO: "這個檔案沒有聲音，沒有可以轉錄的內容",
    AudioExtraction.FAILED: "讀不出這個檔案的聲音：檔案可能損壞，或用了不支援的編碼。"
                            "請確認檔案能正常播放；一直失敗的話請回報問題",
}


_PLAIN_SUFFIX = re.compile(r"\.[A-Za-z0-9]{1,10}")


def stored_name(filename: str) -> str:
    suffix = Path(filename).suffix
    return uuid.uuid4().hex + (suffix if _PLAIN_SUFFIX.fullmatch(suffix) else "")


@router.get("/upload/limits", tags=["Upload"])
def upload_limits():
    """轉錄頁收哪些格式、最大多大（app/core/upload_formats.py）；前端照這份清單檢查與說明。"""
    return limits()


@receiving_router.post("/upload", tags=["Upload"])
async def upload_file(
    file: UploadFile = File(..., description="要上傳的檔案")
):
    """
    上傳檔案到臨時目錄，供後續處理使用。

    收不收照 :func:`app.core.upload_formats.check_upload`（只看副檔名與大小）；不收時回 400，``detail``
    是給使用者看的原因。清單沒有標 ``kept_as_is`` 的格式，以及裡面有影像的檔案，在這裡就轉成 FLAC，回傳的是
    FLAC 的檔名，原檔刪掉：之後的任務、保留音檔與供應商都只碰得到音訊（#258、#416）。

    ``recorded_at`` 是檔案裡記的錄音時間，沒有就是 null。這時候還沒有任務紀錄可以記，由瀏覽器在送出任務時
    帶回來（#441）。
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="檔案沒有檔名，請重新選擇檔案")

    checked = check_upload(Path(file.filename).name, _received_size(file))
    if isinstance(checked, Rejected):
        raise HTTPException(status_code=400, detail=checked.reason)

    TEMP_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

    temp_file_path = resolve_upload_path(stored_name(Path(file.filename).name), TEMP_UPLOADS_DIR)

    def _write_to_disk(src, dst: Path) -> None:
        with dst.open("xb") as buffer:
            shutil.copyfileobj(src, buffer)

    try:
        await run_in_threadpool(_write_to_disk, file.file, temp_file_path)
        logger.info(f"臨時檔案已保存: {temp_file_path}")
    except Exception as e:
        logger.error(f"保存檔案失敗: {type(e).__name__}: {e}")
        raise HTTPException(
            status_code=500,
            detail="檔案沒有存進電腦，請確認磁碟空間足夠後再上傳一次；一直失敗的話請回報問題。",
        ) from e
    finally:
        await file.close()

    recorded_at = await run_in_threadpool(read_recorded_at, temp_file_path)
    if not checked.kept_as_is or await run_in_threadpool(has_video, temp_file_path):
        temp_file_path = await _audio_of(temp_file_path)
    incoming_uploads.received(temp_file_path.name)
    return {"filename": temp_file_path.name, "recorded_at": recorded_at}


router.include_router(receiving_router)


def _received_size(file: UploadFile) -> int:
    if file.size is not None:
        return file.size
    file.file.seek(0, 2)
    size = file.file.tell()
    file.file.seek(0)
    return size


async def _audio_of(source: Path) -> Path:
    audio = resolve_upload_path(stored_name(f"audio{EXTRACTED_AUDIO_SUFFIX}"), TEMP_UPLOADS_DIR)
    try:
        extraction = await run_in_threadpool(extract_audio, source, audio)
    finally:
        source.unlink(missing_ok=True)
    if extraction is not AudioExtraction.EXTRACTED:
        raise HTTPException(status_code=400, detail=_EXTRACTION_FAILED[extraction])
    return audio
