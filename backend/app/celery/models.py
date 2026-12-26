from datetime import datetime
from pydantic import BaseModel
from typing import Optional, List

from app.core import speaker_count as speakers
from app.core.speaker_count import SpeakerCount


class TranscriptionTaskParams(BaseModel):
    file_path: str
    provider: str
    model: str
    api_keys: str
    source_lang: str
    original_filename: str
    client_id: str
    file_uid: str
    prompt: Optional[str] = None
    prompt_template: Optional[str] = None
    user_supplied_text: Optional[str] = None
    target_lang: Optional[str] = None
    speaker_count: SpeakerCount = speakers.DEFAULT
    service_tier: Optional[str] = None
    session_id: Optional[str] = None
    device: Optional[str] = None
    recorded_at: Optional[datetime] = None
    file_modified_at: Optional[datetime] = None
    # 升級前就排在佇列裡的訊息沒有這個欄位，也沒有紀錄，照舊在開始時寫
    has_record: bool = False


class BatchFileItemParams(BaseModel):
    file_path: str
    original_filename: str
    file_uid: str
    source_lang: Optional[str] = None
    target_lang: Optional[str] = None
    prompt: Optional[str] = None
    speaker_count: Optional[SpeakerCount] = None
    recorded_at: Optional[datetime] = None
    file_modified_at: Optional[datetime] = None


class BatchTranscriptionTaskParams(BaseModel):
    files: List[BatchFileItemParams]
    provider: str
    model: str
    api_keys: str
    source_lang: str
    target_lang: Optional[str] = None
    speaker_count: SpeakerCount = speakers.DEFAULT
    prompt: Optional[str] = None
    prompt_template: Optional[str] = None
    client_id: str
    batch_id: str
    session_id: Optional[str] = None
