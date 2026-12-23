"""轉錄流程的入口：查出供應商轉接器、去靜音拿到語音視圖，經分段轉錄轉錄它（#399）。

單檔任務（:mod:`app.tasks.transcribe_core`）與評測指令（``python -m tools.eval transcribe``）都從
:func:`transcribe_audio` 轉錄，評的就是正式的轉錄流程。語音視圖與轉接器由這裡建立，也由這裡清理與釋放；
任務紀錄與狀態廣播在任務生命週期（:mod:`app.tasks.lifecycle`）。
"""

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
    """轉錄一段音檔：建立供應商轉接器，去靜音拿到語音視圖，經分段轉錄轉錄它，最後釋放轉接器。

    不碰任務紀錄與狀態廣播（那些在任務生命週期）；評測指令（``python -m tools.eval transcribe``）
    也直接呼叫這裡，評的就是正式的轉錄路徑。``prompt`` 是任務已經組好、記進任務紀錄的提示詞；沒給時
    照參數組一份。

    暫存檔寫在設定的 ``temp_uploads_path``，呼叫端要先建立它：應用程式由 API 模組在 import 時
    建立。資料夾不存在時 WAV 以外的音檔轉不成 WAV，去靜音會退回送原音檔。
    """
    # 查出供應商轉接器：模型不屬於這個供應商、或供應商還不能轉錄
    # （缺權重、金鑰無效、選的裝置用不了）都在這裡以明確訊息失敗，不必等去靜音跑完
    adapter = open_provider(params.provider, params.model, params.api_keys, params.device)
    try:
        progress.report("正在初始化模型...")
        logger.info(f"Starting transcription. Task ID : {task_uuid}")
        return _transcribe_speech_view(adapter, params, task_uuid, audio, progress,
                                       prompt or task_prompt(params))
    finally:
        # 供應商這次用到的遠端與暫存資源；輸入音檔由任務生命週期保留或清理
        try:
            adapter.release()
        except Exception as e:
            logger.warning(f"釋放供應商資源失敗: {e}")


def _transcribe_speech_view(
    adapter: Provider, params: TranscriptionTaskParams, task_uuid: str, audio: Path,
    progress: ProgressAndCancel, prompt: Prompt,
) -> TranscriptionTaskResult:
    """去靜音拿到語音視圖，經分段轉錄轉錄它；語音視圖的暫存檔用完就清掉。

    附了使用者文稿時整段一次送出（#66）：提示詞帶著整份文稿，分段的話每一段都拿到整份，時間戳會對錯地方。
    語音視圖超過單次能處理的長度時什麼都不送出（音檔不上傳），以失敗結束。
    """
    duration = get_audio_duration(audio)
    if duration is None:
        logger.error(f"無法取得音訊時長 {audio.name}")
        # 不寫檔名：這裡的檔名是上傳時換成的隨機名稱，使用者認不得
        return TranscriptionTaskResult(
            success=False, text="讀不出音檔的長度", error_code=ErrorCode.AUDIO_UNREADABLE)

    # 不用 audio.parent：同一個任務再執行一次時（Docker 模式的重派）輸入音檔在保留區，
    # 暫存檔寫到那裡就清不掉
    temp_dir = get_settings().temp_uploads_path
    original_filename = params.original_filename or audio.name
    progress.report("分析靜音位置...")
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
        # 轉成的 wav、只剩語音的音檔
        delete_temp_files(view.temp_files)


def _user_text(params: TranscriptionTaskParams) -> str:
    """這個任務的使用者文稿，去掉前後的空白；沒填、空字串或只有空白時是空字串，照一般轉錄。"""
    return (params.user_supplied_text or "").strip()


def _too_long_for_user_text(view: SpeechView, single_pass: float) -> str:
    """附了使用者文稿、語音視圖卻超過單次長度時給使用者看的原因與下一步。"""
    length = (f"音檔去掉靜音之後還有 {_minutes(view.duration)} 分鐘" if view.removed_silence
              else f"音檔長 {_minutes(view.duration)} 分鐘")
    limit = _minutes(single_pass)
    return (f"附了使用者文稿時要整段一次補上時間戳，不能分段轉錄：{length}，超過單次能處理的 {limit} 分鐘。"
            f"請把音檔和使用者文稿切成 {limit} 分鐘以內的幾份，或拿掉使用者文稿再轉錄")


def _minutes(seconds: float) -> str:
    """秒數寫成分鐘，取到小數一位，整數不寫小數點：900 → 15、1000 → 16.7。"""
    return f"{seconds / 60:.1f}".removesuffix(".0")


def task_prompt(params: TranscriptionTaskParams) -> Prompt:
    """這個任務送出的提示詞，以及記進任務紀錄的那一份（#343）。"""
    user_text = _user_text(params)
    # 有使用者文稿時改用只補時間戳的提示詞，不重新轉錄（#66）
    if user_text:
        return user_text_prompt(
            user_text,
            source_lang=params.source_lang,
            speaker_count=params.speaker_count,
            supplement=params.prompt,
        )
    # 設定頁存的提示詞範本，空一行接上轉錄頁填的補充說明（#144）
    return Prompt.plain(build_prompt(
        source_lang=params.source_lang,
        target_lang=params.target_lang,
        speaker_count=params.speaker_count,
        template=params.prompt_template,
        supplement=params.prompt,
    ))
