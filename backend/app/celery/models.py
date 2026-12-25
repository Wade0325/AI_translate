from datetime import datetime
from pydantic import BaseModel
from typing import Optional, List

from app.core import speaker_count as speakers
from app.core.speaker_count import SpeakerCount


class TranscriptionTaskParams(BaseModel):
    """
    定義非同步轉錄任務所需的所有參數。
    這個模型將在 API 層被序列化，然後在 Celery worker 中被反序列化。
    """
    file_path: str
    provider: str
    model: str
    api_keys: str
    source_lang: str
    original_filename: str
    client_id: str
    file_uid: str
    # 補充說明（轉錄頁填的提示詞），接在提示詞範本後面送出（app.core.default_prompt.build_prompt）
    prompt: Optional[str] = None
    # 設定頁為這個供應商存的提示詞範本，派送時從資料庫讀出；None 時用系統內建的範本
    prompt_template: Optional[str] = None
    # 使用者文稿：有填時模型只替它補上時間戳，不重新轉錄（#66，app.transcription.pipeline）
    user_supplied_text: Optional[str] = None
    target_lang: Optional[str] = None
    # 說話者人數（app.core.speaker_count）：Gemini 的提示詞與輸出帶不帶說話者標記照它
    speaker_count: SpeakerCount = speakers.DEFAULT
    service_tier: Optional[str] = None  # 'flex' 啟用 Flex 推論，其餘視為 Standard
    session_id: Optional[str] = None
    # 使用者替這個任務選的本機裝置（GLOSSARY「裝置」，#406）；None 是沒選，照轉錄那台電腦偵測的結果。評測指令
    # （python -m tools.eval transcribe --device）也從這裡帶（#402 Q12、Q17）
    device: Optional[str] = None
    # 檔案裡記的錄音時間與檔案修改時間，這台電腦的當地時間；None 是沒有，或寫的不能用（看不懂、不合理）
    # （#441，app.utils.recorded_at）
    recorded_at: Optional[datetime] = None
    file_modified_at: Optional[datetime] = None
    # 送出時已經寫下任務紀錄（#426）：輪到時查不到紀錄就是使用者刪掉了，不再寫一筆。升級前就排在佇列裡的訊息
    # 沒有這個欄位，也沒有紀錄，照舊在開始時寫
    has_record: bool = False


class BatchFileItemParams(BaseModel):
    """批次中的單一檔案參數；per-file 設定為 None 時套用批次層級的 fallback 值"""
    file_path: str
    original_filename: str
    file_uid: str
    source_lang: Optional[str] = None
    target_lang: Optional[str] = None
    prompt: Optional[str] = None  # 這個檔案的補充說明；None 時用批次層級的
    speaker_count: Optional[SpeakerCount] = None  # 這個檔案的說話者人數；None 時用批次層級的
    # 這個檔案的錄音時間與檔案修改時間，和單檔的一樣；批次層級沒有這兩個
    recorded_at: Optional[datetime] = None
    file_modified_at: Optional[datetime] = None


class BatchTranscriptionTaskParams(BaseModel):
    """
    定義批次轉錄任務所需的所有參數。
    使用 Gemini Batch API 以 50% 的費用非同步處理多個檔案。
    """
    files: List[BatchFileItemParams]
    provider: str
    model: str
    api_keys: str
    source_lang: str
    target_lang: Optional[str] = None
    # 批次層級的說話者人數：補給沒帶自己人數的檔案
    speaker_count: SpeakerCount = speakers.DEFAULT
    # 批次層級的補充說明：補給沒帶自己補充說明的檔案
    prompt: Optional[str] = None
    # 設定頁為這個供應商存的提示詞範本，派送時從資料庫讀出；每個檔案共用，None 時用系統內建的範本
    prompt_template: Optional[str] = None
    client_id: str
    batch_id: str
    session_id: Optional[str] = None
