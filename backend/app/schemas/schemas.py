from datetime import datetime
from enum import StrEnum
from pydantic import BaseModel, BeforeValidator, Field
from typing import Annotated, Dict, List, Optional
from uuid import UUID
from pydantic import ConfigDict, StrictBool, StrictStr

from app.core import speaker_count as speakers
from app.core.speaker_count import SpeakerCount
from app.utils.recorded_at import local_time

FileTime = Annotated[Optional[datetime], BeforeValidator(local_time)]


class ProviderConfigRequest(BaseModel):
    """用於接收前端發送的模型介面設定的請求體。"""
    provider: str
    api_keys: List[str] = Field(..., alias="apiKeys")
    model: str = Field(..., alias="model")
    prompt: Optional[str] = None


class ProviderConfigResponse(BaseModel):
    """用於向前端返回模型介面設定的回應體。"""
    provider: str
    api_keys: List[str] = Field(..., serialization_alias="apiKeys")
    model: Optional[str] = Field(None, serialization_alias="model")
    prompt: Optional[str] = None


class ProviderTestRequest(BaseModel):
    """用於測試模型介面連接的請求體。api_keys 只能是設定頁顯示的遮罩值，明文會被拒收（#16 Q8b）。"""
    provider: str
    api_keys: List[str] = Field(..., alias="apiKeys")
    model: str = Field(..., alias="model")
    device: Optional[str] = None


class ModelConfigurationSchema(BaseModel):
    provider: str
    api_keys: Optional[str] = None
    model: Optional[str] = Field(None, alias="model")
    prompt: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class ServiceStatus(BaseModel):
    success: bool
    message: Optional[str] = None


class ProviderTestResponse(BaseModel):
    """用於測試模型介面連接的回應體。"""
    success: bool
    message: str


class WebSocketTranscriptionRequest(BaseModel):
    filename: str
    original_filename: str
    provider: str
    model: str
    api_keys: str = ""
    source_lang: str
    target_lang: Optional[str] = None
    prompt: Optional[str] = None
    user_supplied_text: Optional[str] = None
    speaker_count: SpeakerCount = speakers.DEFAULT
    service_tier: Optional[str] = None
    session_id: Optional[str] = None
    device: Optional[str] = None
    recorded_at: FileTime = None
    file_modified_at: FileTime = None


class TaskRequest(WebSocketTranscriptionRequest):
    """POST /tasks 的請求（#428）：設定和經 WebSocket 送出時相同，檔案代號原本寫在 WebSocket 的網址裡"""
    file_uid: str = Field(min_length=1)


class BatchFileItem(BaseModel):
    """批次處理中的單一檔案項目；per-file 設定為 None 時套用批次層級的 fallback 值"""
    filename: str
    original_filename: str
    file_uid: str
    source_lang: Optional[str] = None
    target_lang: Optional[str] = None
    prompt: Optional[str] = None
    speaker_count: Optional[SpeakerCount] = None
    recorded_at: FileTime = None
    file_modified_at: FileTime = None


class WebSocketBatchRequest(BaseModel):
    files: List[BatchFileItem]
    provider: str
    model: str
    api_keys: str = ""
    source_lang: str
    target_lang: Optional[str] = None
    prompt: Optional[str] = None
    speaker_count: SpeakerCount = speakers.DEFAULT
    session_id: Optional[str] = None


class BatchRequest(WebSocketBatchRequest):
    """POST /tasks/batches 的請求（#428）：設定和經 WebSocket 送出時相同，批次代號原本寫在 WebSocket 的網址裡"""
    batch_id: str = Field(min_length=1)
    files: List[BatchFileItem] = Field(min_length=1)


class RecoverBatchRequest(BaseModel):
    """POST /batch/{batch_id}/recover 的請求；api_keys 省略或只帶遮罩值時用資料庫裡的金鑰，明文會被拒收"""
    api_keys: Optional[str] = None


class RecoverFileResult(BaseModel):
    """恢復流程中單一檔案的結果"""
    file_uid: str
    original_filename: str
    status: str
    result: Optional[dict] = None


class RecoverBatchResponse(BaseModel):
    """POST /batch/{batch_id}/recover 的回應"""
    batch_id: str
    files: List[RecoverFileResult]


class BatchTaskFile(BaseModel):
    """Task 頁面中的檔案項目"""
    file_uid: str
    original_filename: str


class BatchTaskResponse(BaseModel):
    """GET /batch/tasks 的回應項目"""
    batch_id: str
    status: str
    file_count: int
    is_alive: Optional[bool] = None
    created_at: Optional[str] = None
    elapsed_seconds: Optional[float] = None
    files: List[BatchTaskFile]
    session_id: Optional[str] = None
    recoverable: bool = False


class SubmittedTask(BaseModel):
    """POST /tasks 的回應"""
    task_uuid: str
    file_uid: str


class RejectedFile(BaseModel):
    """批次裡被拒絕、沒有送出的一個檔案；欄位和經 WebSocket 送出時收到的那一則相同"""
    file_uid: str
    status_code: str
    status_text: str
    error_code: Optional[str] = None
    error_message: Optional[str] = None


class SubmittedBatch(BaseModel):
    """POST /tasks/batches 的回應；被拒絕的檔案以外都送出了"""
    batch_id: str
    rejected: List[RejectedFile]


class CurrentTask(BaseModel):
    """GET /tasks 裡的一個任務；欄位的名稱沿用狀態廣播與任務紀錄的"""
    task_uuid: str
    file_uid: Optional[str] = None
    batch_id: Optional[str] = None
    status_code: str
    status_text: str
    progress_notice: Optional[str] = None
    progress_seconds: Optional[float] = None
    progress_total_seconds: Optional[float] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    original_filename: Optional[str] = None
    provider: Optional[str] = None
    model_used: Optional[str] = None
    request_timestamp: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class CurrentBatchFile(BaseModel):
    """GET /tasks 裡一個批次的一個檔案"""
    task_uuid: str
    file_uid: str
    original_filename: str
    status_code: str


class CurrentBatch(BaseModel):
    """GET /tasks 裡一個還在進行的批次"""
    batch_id: str
    status_code: str
    status_text: str
    is_alive: Optional[bool] = None
    recoverable: bool
    created_at: Optional[datetime] = None
    files: List[CurrentBatchFile]


class CurrentTasks(BaseModel):
    """GET /tasks 的回應"""
    processing: List[CurrentTask]
    queued: List[CurrentTask]
    failed: List[CurrentTask]
    batches: List[CurrentBatch]
    unseen_completed: int


class CancelledTask(BaseModel):
    """POST /tasks/{task_uuid}/cancel：取消了沒有。已經取消的再取消一次一樣是 True。"""
    task_uuid: str
    cancelled: bool
    reason: Optional[str] = None


class CancelledTasks(BaseModel):
    """POST /tasks/cancel-queued：取消了哪幾個任務。"""
    cancelled: List[str]


class DismissedTask(BaseModel):
    """POST /tasks/{任務}/dismiss 的回應"""
    task_uuid: str


class SeenTasks(BaseModel):
    """POST /tasks/seen 的回應：這次記成看過的有幾個"""
    seen: int


class HistoryLogResponse(BaseModel):
    """歷史紀錄中的單筆任務回應（只含前端實際顯示/分組會用到的欄位）"""
    task_uuid: str
    request_timestamp: Optional[str] = None
    completed_at: Optional[str] = None
    status: Optional[str] = None
    original_filename: Optional[str] = None
    audio_duration_seconds: Optional[float] = None
    model_used: Optional[str] = None
    source_language: Optional[str] = None
    total_tokens: Optional[int] = None
    cost: Optional[float] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    is_batch: Optional[bool] = None
    session_id: Optional[str] = None
    file_uid: Optional[str] = None
    service_tier_used: Optional[str] = None
    tail_loss_from_seconds: Optional[float] = None
    correctable: bool = False
    has_corrections: bool = False

    model_config = ConfigDict(from_attributes=True)


class HistoryListResponse(BaseModel):
    """GET /history 的分頁回應"""
    items: List[HistoryLogResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class HistoryStatsResponse(BaseModel):
    """GET /history/stats 的回應"""
    total_tasks: int
    completed_tasks: int
    failed_tasks: int
    success_rate: float
    total_cost: float
    total_tokens: int
    total_audio_duration_seconds: float
    avg_processing_time_seconds: float


class DailyUsage(BaseModel):
    """單日用量彙總：token 與費用含失敗與取消的任務記下的用量，檔案數只算完成的"""
    date: str
    tokens: int
    cost: float
    files: int


class ModelUsage(BaseModel):
    """單一模型的用量彙總：token 與費用含失敗與取消的任務記下的用量，檔案數只算完成的"""
    model: str
    tokens: int
    cost: float
    files: int


class ModelPriceInfo(BaseModel):
    """模型計費資訊（每百萬 token，美元）"""
    model: str
    input_text: float
    input_audio: float
    output_text: float


class HistoryUsageResponse(BaseModel):
    """GET /history/usage 的回應，供 Billing 頁與轉錄頁的費用估算使用"""
    daily: List[DailyUsage]
    by_model: List[ModelUsage]
    pricing: List[ModelPriceInfo]


class TranscriptWord(BaseModel):
    """逐字時間戳（去靜音前的時間軸，秒）"""
    text: Optional[str] = None
    start: float
    end: Optional[float] = None


class TranscriptSegmentResponse(BaseModel):
    """一個轉錄片段：``text`` 與 ``speaker`` 是校正後版本，另外帶著原始轉錄（#341，算法見
    ``app.repositories.correction_repository``）。text_alt 是另一個模型對同一段的結果，供分歧標示用。"""
    seg_key: str
    seq: int
    start: float
    end: Optional[float] = None
    speaker: Optional[str] = None
    text: str = ""
    original_speaker: Optional[str] = None
    original_text: str = ""
    corrected: bool = False
    deleted: bool = False
    deleted_text: Optional[str] = None
    has_correction_records: bool = False
    text_alt: Optional[str] = None
    source: Optional[str] = None
    speaker_confidence: Optional[float] = None
    review_state: Optional[str] = None
    words: Optional[List[TranscriptWord]] = None


class SegmentCorrectionRequest(BaseModel):
    """PATCH /transcripts/{task_uuid}/segments/{seg_key}：帶 text、speaker、review_state 其中一個或多個，
    沒帶的不改。text 是空的（去掉前後的空白之後）就是刪掉這個片段；speaker 與 review_state 的 null 是清除。
    各欄位的規則在 ``app.api.transcripts`` 檢查，錯誤時回一句中文的 detail。"""
    model_config = ConfigDict(extra="forbid")

    text: Optional[str] = None
    speaker: Optional[str] = None
    review_state: Optional[str] = None


class SegmentCorrectionResponse(BaseModel):
    """改一個片段的結果：這個片段的新內容，與這次記下的校正紀錄共用的操作編號（復原時用）。
    沒有記任何一筆（只改了確認狀態，或內容和現在的相同）時沒有操作編號。"""
    operation_id: Optional[UUID] = None
    segment: TranscriptSegmentResponse


class UndoOperationResponse(BaseModel):
    """復原一次操作的結果。"""
    restored: int
    skipped: int
    operation_id: Optional[UUID] = None
    segments: List[TranscriptSegmentResponse] = []
    speaker_names: Dict[str, str] = {}


class ReviewStatesRequest(BaseModel):
    """PATCH /transcripts/{task_uuid}/review-states：一次改很多個片段的確認狀態（#349），在同一個交易裡做完。

    現在的確認狀態是 ``only_if`` 的片段改成 ``review_state``，其他的不動；兩個都只能是 verified、flagged
    或 null（null 是沒有確認狀態），而且 ``only_if`` 一定要帶。``seg_keys`` 不帶（或 null）時看這個任務的
    全部片段，帶的時候只看這些片段。

    - 其餘全部標成已確認：``{"review_state": "verified", "only_if": null}``。
    - 它的復原：``{"review_state": null, "only_if": "verified", "seg_keys": [那一次標的片段]}``，
      在這之間被改成待查（或清掉）的不動。

    和改一個片段的確認狀態一樣，不是校正，不留校正紀錄，也不算一次操作。"""
    model_config = ConfigDict(extra="forbid")

    review_state: Optional[str]
    only_if: Optional[str]
    seg_keys: Optional[List[str]] = None


class ReviewStatesResponse(BaseModel):
    """一次改很多個片段的確認狀態的結果：實際改到的片段現在都是請求的 ``review_state``。"""
    changed: int
    seg_keys: List[str] = []


class SpeakerReassignRequest(BaseModel):
    """POST /transcripts/{task_uuid}/speakers/reassign：把這位說話者全部換成另一位（#354）。

    from_speaker 一定要帶：null 是「沒有說話者的片段」，少帶時不能當成 null，否則會把那些片段全部換掉。
    to_speaker 的格式在 ``app.api.transcripts`` 檢查，錯誤時回一句中文的 detail。"""
    model_config = ConfigDict(extra="forbid")

    from_speaker: Optional[str]
    to_speaker: Optional[str]


class SpeakerReassignResponse(BaseModel):
    """把這位說話者全部換成另一位的結果：改到的片段每個各記一筆校正紀錄，共用一個操作編號（整批復原時用）。
    一個片段都沒有改到時沒有操作編號。"""
    operation_id: Optional[UUID] = None
    changed: int
    segments: List[TranscriptSegmentResponse] = []


class SpeakerNameRequest(BaseModel):
    """PUT /transcripts/{task_uuid}/speakers/{speaker}/name：替一個說話者編號設定或清掉說話者名稱（#359）。

    名稱的規則在 ``app.api.transcripts`` 檢查，錯誤時回一句中文的 detail。"""
    model_config = ConfigDict(extra="forbid")

    name: StrictStr


class SpeakerNameResponse(BaseModel):
    """設定或清掉說話者名稱的結果。"""
    operation_id: Optional[UUID] = None
    speaker: str
    name: Optional[str] = None
    speaker_names: Dict[str, str] = {}


class TranscriptSettingsRequest(BaseModel):
    """PATCH /transcripts/{task_uuid}：改任務的設定（#354）。不算校正，不留校正紀錄，也不重新轉錄。"""
    model_config = ConfigDict(extra="forbid")

    single_speaker: StrictBool


class TranscriptSettingsResponse(BaseModel):
    """改完之後任務的設定。"""
    single_speaker: bool
    speaker_count: Optional[SpeakerCount] = None


class ReplaceAllRequest(BaseModel):
    """POST /transcripts/{task_uuid}/replace-all（#356）：把校正後版本裡每一處 find 換成 replacement。
    比對的規則見 ``app.core.text_replacement``；replacement 可以是空字串。"""
    model_config = ConfigDict(extra="forbid")

    find: str
    replacement: str = ""


class ReplaceAllResponse(BaseModel):
    """全部取代的結果：實際改到的片段數與處數（結果和原本相同的片段不算），以及那些片段的新內容。"""
    operation_id: Optional[UUID] = None
    changed_segments: int
    occurrences: int
    segments: List[TranscriptSegmentResponse] = []


class CorrectionRecordResponse(BaseModel):
    """一筆校正紀錄（校正的歷程，#355）。"""
    id: int
    field: str
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    operation_id: UUID
    created_at: Optional[str] = None
    operation_record_count: int
    operation_segment_count: int


class SegmentCorrectionRecordsResponse(BaseModel):
    """GET /transcripts/{task_uuid}/segments/{seg_key}/correction-records：一個片段的校正紀錄（校正頁上的歷程）。

    records 是這個片段的文字與說話者的校正紀錄，依編號排序（舊的在前）；說話者名稱的紀錄（對象是說話者）與
    確認狀態（不是校正）不在裡面。原始轉錄是歷程最早的一版，一起帶著。"""
    seg_key: str
    original_text: str = ""
    original_speaker: Optional[str] = None
    records: List[CorrectionRecordResponse] = []


class TranscriptResponse(BaseModel):
    """GET /transcripts/{task_uuid} 的回應，供校正介面使用"""
    task_uuid: str
    status: Optional[str] = None
    original_filename: Optional[str] = None
    audio_duration_seconds: Optional[float] = None
    audio_available: bool = False
    correctable: bool = False
    uncorrectable_reason: Optional[str] = None
    single_speaker: bool = False
    speaker_count: Optional[SpeakerCount] = None
    next_speaker: str = "S0"
    speaker_names: Dict[str, str] = {}
    segment_count: int = 0
    segments: List[TranscriptSegmentResponse] = []


class RetainedAudioResponse(BaseModel):
    """保留音檔的設定與目前的用量（#231 Q1）。天數與開關只能用環境變數改。"""
    enabled: bool
    retention_days: int
    folder: str
    file_count: int
    total_bytes: int


class MeetingAudioResponse(BaseModel):
    """會議的錄音目前的用量：不會自動刪除，「立即刪除全部」也不刪，另外算。"""
    file_count: int
    total_bytes: int


class LocalDataResponse(BaseModel):
    """GET /local-data：設定頁「資料與隱私」顯示的內容（#231 Q1、Q7）"""
    data_folder: Optional[str] = None
    retained_audio: RetainedAudioResponse
    meeting_audio: Optional[MeetingAudioResponse] = None


class DeleteRetainedAudioResponse(BaseModel):
    """DELETE /local-data/retained-audio：刪掉與刪不掉（例如正被開著）的保留音檔數量。"""
    deleted: int
    failed: int


class DeletionResponse(BaseModel):
    """刪掉一筆任務或一場會議時，會一起刪掉什麼。"""
    retained_audio: int
    transcripts: int
    corrected_segments: int
    minutes: bool
    minutes_items: int


class MeetingRequest(BaseModel):
    """POST /meetings：把這個任務加成會議。"""
    task_uuid: UUID


class MinutesCitationResponse(BaseModel):
    """一個出處：哪個任務的哪個片段。說話者、時間與原話照校正後版本。"""
    task_uuid: UUID
    seg_key: str
    start: Optional[float] = None
    end: Optional[float] = None
    speaker: Optional[str] = None
    text: str


class MinutesItemResponse(BaseModel):
    """會議紀錄的一項。"""
    id: int
    text: str
    matter: Optional[str] = None
    assignee: Optional[str] = None
    due: Optional[str] = None
    citations: List[MinutesCitationResponse]


class MinutesResponse(BaseModel):
    """會議紀錄的五段；沒有的是空的。"""
    summary: List[MinutesItemResponse]
    decisions: List[MinutesItemResponse]
    action_items: List[MinutesItemResponse]
    open_items: List[MinutesItemResponse]
    discussion_points: List[MinutesItemResponse]


class MeetingStatus(StrEnum):
    """一場會議現在的狀態，由伺服器算；畫面照它寫字（``frontend/src/pages/MeetingPage.jsx``）。"""
    TRANSCRIBING = "transcribing"
    TRANSCRIPTION_FAILED = "transcription_failed"
    WAITING_FOR_FILES = "waiting_for_files"
    WAITING = "waiting"
    LANGUAGE_MODEL_NOT_OPEN = "language_model_not_open"
    ORGANIZING = "organizing"
    FAILED = "failed"
    CANCELLED = "cancelled"
    COMPLETED = "completed"


class MeetingFileResponse(BaseModel):
    """會議的一個檔案。"""
    task_uuid: UUID
    audio_available: bool


class MeetingResponse(BaseModel):
    """一場會議。"""
    id: UUID
    title: str
    held_at: datetime
    duration_seconds: Optional[float] = None
    status: MeetingStatus
    error_code: Optional[str] = None
    files: List[MeetingFileResponse]
    participants: List[str]
    minutes: Optional[MinutesResponse] = None
