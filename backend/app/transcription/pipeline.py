from pathlib import Path
from typing import Optional

from app.celery.models import TranscriptionTaskParams
from app.core.config import get_settings
from app.core.default_prompt import Prompt, build_prompt, user_text_prompt
from app.core.error_codes import ErrorCode
from app.provider.base import ProgressAndCancel, Provider, TranscribeRequest
from app.provider.registry import open_provider
from app.services.transcription.models import TranscriptionTaskResult
from app.transcription import chunked_transcription
from app.transcription.silence_removal import SpeechView, speech_view
from app.utils.audio import get_audio_duration
from app.utils.logger import setup_logger
from app.utils.paths import delete_temp_files

logger = setup_logger(__name__)


def transcribe_audio(
    params: TranscriptionTaskParams, task_uuid: str, audio: Path, progress: ProgressAndCancel,
    prompt: Optional[Prompt] = None,
) -> TranscriptionTaskResult:
    adapter = open_provider(params.provider, params.model, params.api_keys, params.device)
    try:
        progress.report("準備中")
        logger.info(f"Starting transcription. Task ID : {task_uuid}")
        return _transcribe_speech_view(adapter, params, task_uuid, audio, progress,
                                       prompt or task_prompt(params))
    finally:
        try:
            adapter.release()
        except Exception as e:
            logger.warning(f"釋放供應商資源失敗: {e}")


def _transcribe_speech_view(
    adapter: Provider, params: TranscriptionTaskParams, task_uuid: str, audio: Path,
    progress: ProgressAndCancel, prompt: Prompt,
) -> TranscriptionTaskResult:
    duration = get_audio_duration(audio)
    if duration is None:
        logger.error(f"無法取得音訊時長 {audio.name}")
        return TranscriptionTaskResult(
            success=False, text="讀不出音檔的長度", error_code=ErrorCode.AUDIO_UNREADABLE)

    # 不用 audio.parent：同一個任務再執行一次時（Docker 模式的重派）輸入音檔在保留區，
    # 暫存檔寫到那裡就清不掉
    temp_dir = get_settings().temp_uploads_path
    original_filename = params.original_filename or audio.name
    progress.report("分析靜音中")
    capabilities = adapter.capabilities()[params.model]
    view = speech_view(
        audio,
        duration,
        remove_silence=capabilities.remove_silence,
        temp_dir=temp_dir,
        task_id=str(task_uuid),
        original_filename=original_filename,
    )
    try:
        single_pass = capabilities.single_pass_seconds
        if prompt.user_text_attached and 0 < single_pass < view.duration:
            return TranscriptionTaskResult(
                success=False, text=_too_long_for_user_text(view, single_pass),
                error_code=ErrorCode.UNSUPPORTED_REQUEST)
        return chunked_transcription.transcribe(
            view,
            adapter,
            TranscribeRequest(
                model=params.model,
                prompt=prompt.text,
                source_lang=params.source_lang,
                service_tier=params.service_tier,
                speaker_count=params.speaker_count,
                single_pass_only=prompt.user_text_attached,
            ),
            progress,
            temp_dir=temp_dir,
            task_id=str(task_uuid),
            original_filename=original_filename,
        )
    finally:
        delete_temp_files(view.temp_files)


def _user_text(params: TranscriptionTaskParams) -> str:
    return (params.user_supplied_text or "").strip()


def _too_long_for_user_text(view: SpeechView, single_pass: float) -> str:
    length = (f"音檔去掉靜音之後還有 {_minutes(view.duration)} 分鐘" if view.removed_silence
              else f"音檔長 {_minutes(view.duration)} 分鐘")
    limit = _minutes(single_pass)
    return (f"附了使用者文稿時要整段一次補上時間戳，不能分段轉錄：{length}，超過單次能處理的 {limit} 分鐘。"
            f"請把音檔和使用者文稿切成 {limit} 分鐘以內的幾份，或拿掉使用者文稿再轉錄")


def _minutes(seconds: float) -> str:
    return f"{seconds / 60:.1f}".removesuffix(".0")


def task_prompt(params: TranscriptionTaskParams) -> Prompt:
    user_text = _user_text(params)
    if user_text:
        return user_text_prompt(
            user_text,
            source_lang=params.source_lang,
            speaker_count=params.speaker_count,
            supplement=params.prompt,
        )
    return Prompt.plain(build_prompt(
        source_lang=params.source_lang,
        target_lang=params.target_lang,
        speaker_count=params.speaker_count,
        template=params.prompt_template,
        supplement=params.prompt,
    ))
