"""會議（#421）：整理成會議紀錄與提問。設定好語言模型才有這個功能（:func:`app.language_model.current`）。"""

from fastapi import APIRouter, Depends, HTTPException

from app import language_model


def _require_language_model() -> None:
    if language_model.current() is None:
        raise HTTPException(status_code=404, detail="會議的功能沒有開")


status_router = APIRouter()
"""只有「有沒有開」：沒有開時也答得出來。"""

router = APIRouter(dependencies=[Depends(_require_language_model)])
"""會議的端點都加在這裡：功能沒有開時一律 404。"""


@status_router.get("/enabled")
def meetings_enabled():
    """會議的功能有沒有開；沒有開時，畫面上不出現會議的任何東西。"""
    return {"enabled": language_model.current() is not None}
