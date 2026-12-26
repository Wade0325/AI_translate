from fastapi import APIRouter

from app.services import diagnostics

router = APIRouter()


@router.get("")
def diagnostics_report():
    """``{"text": 診斷資訊}``：版本、執行模式、作業系統、顯卡與本機模型權重等，不含檔名、金鑰、
    路徑與轉錄內容。會問顯卡、nvidia-smi 與 ffmpeg，只在使用者按下按鈕時呼叫。"""
    return {"text": diagnostics.report()}
