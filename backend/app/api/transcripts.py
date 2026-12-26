import re
import uuid
from pathlib import Path
from typing import Collection, Dict, List, Optional, Tuple, cast

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core import speaker_count as speakers
from app.core import text_replacement
from app.database.models import TranscriptionLog, TranscriptSegment
from app.database.session import get_db
from app.repositories.correction_repository import (
    Correction,
    CorrectionField,
    CorrectionRepository,
    ReviewState,
    SegmentContent,
    SpeakerNameTaken,
    UnknownSpeaker,
    speaker_name_key,
)
from app.repositories.transcript_segment_repository import TranscriptSegmentRepository
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.schemas.schemas import (
    CorrectionRecordResponse,
    ReplaceAllRequest,
    ReplaceAllResponse,
    ReviewStatesRequest,
    ReviewStatesResponse,
    SegmentCorrectionRecordsResponse,
    SegmentCorrectionRequest,
    SegmentCorrectionResponse,
    SpeakerNameRequest,
    SpeakerNameResponse,
    SpeakerReassignRequest,
    SpeakerReassignResponse,
    TranscriptResponse,
    TranscriptSegmentResponse,
    TranscriptSettingsRequest,
    TranscriptSettingsResponse,
    UndoOperationResponse,
)
from app.services import audio_store, correctability, output_format
from app.services.correctability import Uncorrectable
from app.utils.audio import get_mime_type
from app.utils.identifiers import coerce_uuid
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

router = APIRouter()
segment_repo = TranscriptSegmentRepository()

TEXT_MAX_LENGTH = 5000

_SPEAKER_ID = re.compile(r"S(?:0|[1-9][0-9]{0,2})")

_LINE_BREAKS = re.compile(r"\s*[\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]+\s*")

SPEAKER_NAME_MAX_LENGTH = 30

_SPEAKER_ID_LIKE = re.compile(r"s[0-9]+")

_TIME_LIKE = re.compile(r"[0-9]+:[0-9]+(?:[.:][0-9]+)?")
"""LRC 寫成 ``[00:01.00][00:05.00] 文字``，播放器會把它當成第二個時間戳。"""

_UNCORRECTABLE = {
    Uncorrectable.NOT_COMPLETED: "這個任務還沒完成，完成之後才能校正",
    Uncorrectable.WITH_TRANSLATION: "這個任務是轉錄並翻譯，翻譯過的結果不能校正",
    Uncorrectable.NO_SEGMENTS: "這個任務沒有可以逐段校正的片段",
}


def _get_log(db: Session, task_uuid: str) -> TranscriptionLog:
    uuid_val = coerce_uuid(task_uuid)
    if uuid_val is None:
        raise HTTPException(status_code=400, detail="task_uuid 格式不正確")
    log = (
        db.query(TranscriptionLog)
        .filter(TranscriptionLog.task_uuid == uuid_val)
        .first()
    )
    if log is None:
        raise HTTPException(status_code=404, detail="找不到此任務紀錄")
    return log


def _correctable_log(db: Session, task_uuid: str) -> TranscriptionLog:
    log = _get_log(db, task_uuid)
    has_segments = bool(segment_repo.tasks_with_segments(db, [log.task_uuid]))
    blocker = correctability.reason(log, has_segments=has_segments)
    if blocker is not None:
        raise HTTPException(status_code=409, detail=_UNCORRECTABLE[blocker])
    return log


def _segments(db: Session, log: TranscriptionLog,
              seg_keys: Optional[Collection[str]] = None) -> List[TranscriptSegmentResponse]:
    return [TranscriptSegmentResponse.model_validate({**segment, "words": segment["words"] or None})
            for segment in CorrectionRepository.corrected_version(db, log.task_uuid, seg_keys)]


@router.get("/{task_uuid}", response_model=TranscriptResponse)
def get_transcript(task_uuid: str, db: Session = Depends(get_db)):
    """取得結構化轉錄文件：片段是校正後版本，另外帶著原始轉錄；片段尚未產生時 segments 為空陣列。"""
    log = _get_log(db, task_uuid)
    segments = _segments(db, log)

    blocker = correctability.reason(log, has_segments=bool(segments))
    return TranscriptResponse(
        task_uuid=str(log.task_uuid),
        status=log.status,
        original_filename=log.original_filename,
        audio_duration_seconds=log.audio_duration_seconds,
        audio_available=audio_store.resolve(log.audio_filename) is not None,
        correctable=blocker is None,
        uncorrectable_reason=blocker,
        single_speaker=_single_speaker(log),
        speaker_count=speakers.from_column(cast(Optional[str], log.speaker_count)),
        next_speaker=CorrectionRepository.next_speaker(db, log.task_uuid),
        speaker_names=CorrectionRepository.speaker_names(db, log.task_uuid),
        segment_count=len(segments),
        segments=segments,
    )


def _single_speaker(log: TranscriptionLog) -> bool:
    return output_format.task_speaker_labels(log) is output_format.SpeakerLabels.NONE


def _set_single_speaker(db: Session, log: TranscriptionLog, single_speaker: bool) -> Optional[TranscriptionLog]:
    """整份當成同一位說話者寫 1 人，照模型分出的說話者顯示寫照模型判斷。
    本來就照模型分出的說話者顯示的任務不改，所選的人數留著，校正頁照它提醒人數不同。
    """
    if not single_speaker and not _single_speaker(log):
        return log
    count = 1 if single_speaker else speakers.AUTO
    return TranscriptionLogRepository().update_log(
        db, cast(uuid.UUID, log.task_uuid), {"speaker_count": speakers.to_column(count)})


def _normalized_text(text: str) -> str:
    return _LINE_BREAKS.sub(" ", text.strip())


def _text_to_store(text: str, original_text: str) -> str:
    text = _normalized_text(text)
    if text == _normalized_text(original_text):
        return original_text
    if len(text) > TEXT_MAX_LENGTH:
        raise HTTPException(status_code=400, detail=f"文字太長：一個片段最多 {TEXT_MAX_LENGTH} 字")
    return text


def _segment(db: Session, log: TranscriptionLog, seg_key: str) -> TranscriptSegment:
    rows = segment_repo.list_for_task(db, log.task_uuid, [seg_key])
    if not rows:
        raise HTTPException(status_code=404, detail="找不到此片段")
    return rows[0]


def _segment_changes(segment: TranscriptSegment, body: SegmentCorrectionRequest,
                     ) -> Tuple[List[Correction], Dict[str, Optional[ReviewState]]]:
    sent = body.model_fields_set
    if not sent:
        raise HTTPException(status_code=400, detail="至少要帶 text、speaker、review_state 其中一個")
    seg_key = cast(str, segment.seg_key)
    corrections: List[Correction] = []
    if "text" in sent:
        if body.text is None:
            raise HTTPException(status_code=400, detail="文字不能是 null；要刪掉片段請送空字串")
        text = _text_to_store(body.text, cast(Optional[str], segment.text) or "")
        corrections.append(Correction(seg_key, CorrectionField.TEXT, text))
    if "speaker" in sent:
        speaker = body.speaker
        if speaker is not None and speaker != segment.speaker and not _SPEAKER_ID.fullmatch(speaker):
            raise HTTPException(status_code=400, detail="說話者編號的格式不正確：要是 S 加數字，例如 S0、S1")
        corrections.append(Correction(seg_key, CorrectionField.SPEAKER, speaker))
    review_states: Dict[str, Optional[ReviewState]] = {}
    if "review_state" in sent:
        review_states[seg_key] = _review_state(body.review_state)
    return corrections, review_states


def _review_state(value: Optional[str]) -> Optional[ReviewState]:
    if value is None:
        return None
    if value not in {s.value for s in ReviewState}:
        raise HTTPException(status_code=400, detail="確認狀態只能是 verified、flagged 或 null")
    return ReviewState(value)


@router.patch("/{task_uuid}/segments/{seg_key}", response_model=SegmentCorrectionResponse)
def correct_segment(task_uuid: str, seg_key: str, body: SegmentCorrectionRequest,
                    db: Session = Depends(get_db)):
    """改一個片段的文字、說話者或確認狀態。

    文字與說話者有變的各記一筆校正紀錄，共用一個操作編號（復原時用）；和現在的內容相同的不記。
    確認狀態直接寫在片段上，不留校正紀錄，也不算一次操作。還原刪掉的片段、回到某一版，都是把那一版的
    內容用這個端點送出。
    """
    log = _correctable_log(db, task_uuid)
    corrections, review_states = _segment_changes(_segment(db, log, seg_key), body)
    try:
        operation_id = CorrectionRepository.record_operation(
            db, log.task_uuid, corrections, review_states=review_states)
    except ValueError as e:
        raise HTTPException(status_code=404, detail="找不到此片段") from e
    segments = _segments(db, log, [seg_key])
    if not segments:
        raise HTTPException(status_code=404, detail="找不到此片段")
    return SegmentCorrectionResponse(operation_id=operation_id, segment=segments[0])


@router.patch("/{task_uuid}/review-states", response_model=ReviewStatesResponse)
def change_review_states(task_uuid: str, body: ReviewStatesRequest, db: Session = Depends(get_db)):
    """一次改很多個片段的確認狀態（#349）：現在是 ``only_if`` 的片段改成 ``review_state``，在同一個交易裡做完。

    「其餘全部標成已確認」與它的復原都用這個端點（請求的寫法見 ``ReviewStatesRequest``）。確認狀態不是校正，
    不留校正紀錄，也不算一次操作，所以復原不走操作編號：前端把那一次改到的片段送回來，只清掉現在還是已確認的。
    """
    log = _correctable_log(db, task_uuid)
    review_state = _review_state(body.review_state)
    only_if = _review_state(body.only_if)
    if review_state == only_if:
        raise HTTPException(status_code=400, detail="review_state 和 only_if 相同，不會改到任何片段")
    try:
        changed = CorrectionRepository.change_review_states(
            db, log.task_uuid, review_state, only_if=only_if, seg_keys=body.seg_keys)
    except ValueError as e:
        raise HTTPException(status_code=404, detail="找不到此片段") from e
    return ReviewStatesResponse(changed=len(changed), seg_keys=changed)


@router.post("/{task_uuid}/replace-all", response_model=ReplaceAllResponse)
def replace_all(task_uuid: str, body: ReplaceAllRequest, db: Session = Depends(get_db)):
    """全部取代（#356）：把校正後版本裡每一處 ``find`` 換成 ``replacement``，刪掉的片段不改。

    比對的規則見 :mod:`app.core.text_replacement`（一般文字比對、英文不分大小寫）。在同一個交易裡做完，
    改到的每個片段各記一筆校正紀錄，共用一個操作編號，可以整批復原；結果和原本相同的片段不記。取代之後的
    文字照改一個片段的規則存：前後的空白去掉、換行收成一個空白，變成空的就等於刪掉這個片段。回應帶實際
    改到的片段數與處數。要找與取代的文字都不寫進日誌。
    """
    log = _correctable_log(db, task_uuid)
    if not body.find:
        raise HTTPException(status_code=400, detail="要找的文字不能是空的")
    if len(body.find) > TEXT_MAX_LENGTH or len(body.replacement) > TEXT_MAX_LENGTH:
        raise HTTPException(status_code=400, detail=f"要找與取代的文字最多 {TEXT_MAX_LENGTH} 字")

    occurrences: Dict[str, int] = {}

    def plan(segment: SegmentContent) -> List[Correction]:
        if segment.deleted:
            return []
        text, count = text_replacement.replace_occurrences(segment.text, body.find, body.replacement)
        if not count:
            return []
        occurrences[segment.seg_key] = count
        return [Correction(segment.seg_key, CorrectionField.TEXT, _text_to_store(text, segment.original_text))]

    try:
        result = CorrectionRepository.record_operation_over_segments(db, log.task_uuid, plan)
    except ValueError as e:
        raise HTTPException(status_code=404, detail="找不到此任務紀錄") from e
    return ReplaceAllResponse(
        operation_id=result.operation_id,
        changed_segments=len(result.seg_keys),
        occurrences=sum(occurrences[seg_key] for seg_key in result.seg_keys),
        segments=_segments(db, log, result.seg_keys) if result.seg_keys else [],
    )


@router.get("/{task_uuid}/segments/{seg_key}/correction-records",
            response_model=SegmentCorrectionRecordsResponse)
def get_correction_records(task_uuid: str, seg_key: str, db: Session = Depends(get_db)):
    """一個片段的校正紀錄，也就是校正頁上這個片段的歷程（#355）：文字與說話者的每一筆，依編號排序，加上原始轉錄。

    每一筆帶著操作編號，以及那次操作一共有幾筆、改到幾個片段：改到超過一個片段的是一次改很多個片段的操作，
    畫面標出來並可以整批復原（復原一次操作的端點）。回到某一版是把那一版的內容用 PATCH 送出，不另開端點。
    說話者名稱的紀錄（對象是說話者，不是片段）與確認狀態（不是校正）不列。
    """
    log = _get_log(db, task_uuid)
    history = CorrectionRepository.segment_history(db, log.task_uuid, seg_key)
    if history is None:
        raise HTTPException(status_code=404, detail="找不到此片段")
    return SegmentCorrectionRecordsResponse(
        seg_key=seg_key,
        original_text=history.original_text,
        original_speaker=history.original_speaker,
        records=[CorrectionRecordResponse(
            id=record.id,
            field=record.field.value,
            old_value=record.old_value,
            new_value=record.new_value,
            operation_id=record.operation_id,
            created_at=record.created_at.isoformat(timespec="seconds") if record.created_at else None,
            operation_record_count=record.operation.record_count,
            operation_segment_count=record.operation.segment_count,
        ) for record in history.records],
    )


@router.post("/{task_uuid}/operations/{operation_id}/undo", response_model=UndoOperationResponse)
def undo_operation(task_uuid: str, operation_id: str, db: Session = Depends(get_db)):
    """復原一次操作：那次操作改到的每一項，之後沒再改過的改回去，又被改過的略過。

    復原也是一次操作，有自己的操作編號，所以復原可以再復原。回應帶那次操作改到的片段的新內容。
    """
    log = _correctable_log(db, task_uuid)
    operation = coerce_uuid(operation_id)
    if operation is None:
        raise HTTPException(status_code=400, detail="操作編號格式不正確")
    try:
        result = CorrectionRepository.undo_operation(db, log.task_uuid, operation)
    except ValueError as e:
        raise HTTPException(status_code=404, detail="找不到此任務紀錄") from e
    if result is None:
        raise HTTPException(status_code=404, detail="這個任務沒有這次操作")
    return UndoOperationResponse(
        restored=result.restored,
        skipped=result.skipped,
        operation_id=result.operation_id,
        segments=_segments(db, log, result.seg_keys) if result.seg_keys else [],
        speaker_names=CorrectionRepository.speaker_names(db, log.task_uuid),
    )


@router.post("/{task_uuid}/speakers/reassign", response_model=SpeakerReassignResponse)
def reassign_speaker(task_uuid: str, body: SpeakerReassignRequest, db: Session = Depends(get_db)):
    """把這位說話者全部換成另一位（#354）：校正後的說話者是 ``from_speaker`` 的每個片段（null 是沒有說話者的
    片段，刪掉的片段也算），說話者都改成 ``to_speaker``。

    每個改到的片段各記一筆校正紀錄，共用一個操作編號，在同一個交易裡寫完；做完可以用復原的端點整批收回。
    ``to_speaker`` 可以是這個任務還沒出現過的編號（新的說話者）。
    """
    log = _correctable_log(db, task_uuid)
    if body.to_speaker is None or not _SPEAKER_ID.fullmatch(body.to_speaker):
        raise HTTPException(status_code=400, detail="說話者編號的格式不正確：要是 S 加數字，例如 S0、S1")
    try:
        result = CorrectionRepository.reassign_speaker(db, log.task_uuid, body.from_speaker, body.to_speaker)
    except ValueError as e:
        raise HTTPException(status_code=404, detail="找不到此任務紀錄") from e
    return SpeakerReassignResponse(
        operation_id=result.operation_id,
        changed=len(result.seg_keys),
        segments=_segments(db, log, result.seg_keys) if result.seg_keys else [],
    )


def _speaker_name(name: str) -> str:
    name = name.strip()
    if len(name) > SPEAKER_NAME_MAX_LENGTH:
        raise HTTPException(status_code=400, detail=f"名稱太長：最多 {SPEAKER_NAME_MAX_LENGTH} 個字")
    if "[" in name or "]" in name:
        raise HTTPException(status_code=400, detail="名稱不能有方括號（[ 或 ]）：輸出裡用方括號包住名稱")
    if _LINE_BREAKS.search(name):
        raise HTTPException(status_code=400, detail="名稱不能換行")
    if _SPEAKER_ID_LIKE.fullmatch(speaker_name_key(name)):
        raise HTTPException(status_code=400, detail="名稱不能寫成 S 加數字：那是說話者編號的寫法，會和沒取名字的說話者分不出來")
    if _TIME_LIKE.fullmatch(speaker_name_key(name)):
        raise HTTPException(status_code=400, detail="名稱不能寫成時間（例如 00:05.00）：LRC 會把它當成時間戳")
    return name


@router.put("/{task_uuid}/speakers/{speaker}/name", response_model=SpeakerNameResponse)
def set_speaker_name(task_uuid: str, speaker: str, body: SpeakerNameRequest, db: Session = Depends(get_db)):
    """替一個說話者編號設定或清掉說話者名稱（#359）：``name`` 是空字串時清掉，回到顯示說話者編號。

    取名字算一次校正：有變時記一筆校正紀錄（對象是說話者編號），可以用復原的端點收回；和現在的名稱相同時什麼都不記，
    沒有操作編號。名稱只在這個任務裡有效。``speaker`` 要是這個任務現有的說話者（校正後版本裡有片段是它，刪掉的片段
    也算），不然回 404。同一個任務裡另一位說話者已經用了看起來一樣的名稱時回 409，說明是哪一位；那一位已經沒有片段
    時名稱移過來，規則見 ``CorrectionRepository.set_speaker_name``。名稱不寫進日誌。
    """
    log = _correctable_log(db, task_uuid)
    name = _speaker_name(body.name)
    try:
        operation_id = CorrectionRepository.set_speaker_name(db, log.task_uuid, speaker, name)
    except UnknownSpeaker as e:
        raise HTTPException(status_code=404, detail=f"這個任務沒有說話者 {speaker}") from e
    except SpeakerNameTaken as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=404, detail="找不到此任務紀錄") from e
    names = CorrectionRepository.speaker_names(db, log.task_uuid)
    return SpeakerNameResponse(operation_id=operation_id, speaker=speaker, name=names.get(speaker),
                               speaker_names=names)


@router.patch("/{task_uuid}", response_model=TranscriptSettingsResponse)
def update_transcript_settings(task_uuid: str, body: TranscriptSettingsRequest, db: Session = Depends(get_db)):
    """改任務的設定：在「整份當成同一位說話者」與「照模型分出的說話者顯示」之間切換（#354）。

    改的是任務的設定，不算校正，不留校正紀錄，也不重新轉錄；片段照樣存著模型分出的說話者編號。切換改寫說話者
    人數（見 :func:`_set_single_speaker`），下載帶不帶說話者標記照輸出格式模組的規則
    （:func:`app.services.output_format.speaker_labels_for`）。
    """
    updated = _set_single_speaker(db, _correctable_log(db, task_uuid), body.single_speaker)
    if updated is None:
        raise HTTPException(status_code=404, detail="找不到此任務紀錄")
    return TranscriptSettingsResponse(
        single_speaker=_single_speaker(updated),
        speaker_count=speakers.from_column(cast(Optional[str], updated.speaker_count)))


@router.get("/{task_uuid}/audio")
def get_transcript_audio(task_uuid: str, db: Session = Depends(get_db)):
    """回傳保留音檔，供校正介面播放。"""
    log = _get_log(db, task_uuid)
    path = audio_store.resolve(log.audio_filename)
    if path is None:
        raise HTTPException(
            status_code=404,
            detail="音檔已不存在（未保留或已超過保留期限）",
        )
    return FileResponse(
        path,
        media_type=get_mime_type(path) or "application/octet-stream",
        filename=_retained_name(cast(Optional[str], log.original_filename), path),
        content_disposition_type="inline",
    )


def _retained_name(original_filename: Optional[str], path: Path) -> str:
    if not original_filename:
        return path.name
    return f"{Path(original_filename).stem}{path.suffix}"
