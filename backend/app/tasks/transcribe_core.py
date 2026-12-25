"""單檔轉錄任務的入口（純同步 Python，與任務框架無關）。

Docker 模式由 `app.celery.task.transcribe_media_task` 包裝執行，免安裝模式由
`app.runtime.in_process.InProcessRunMode.submit_transcription` 丟進行程內執行緒池；
兩邊共用這裡的同一份流程。任務的狀態轉換與副作用在 :mod:`app.tasks.lifecycle`，
怎麼轉錄在 :mod:`app.transcription.pipeline`。
"""

from typing import Optional

from app.celery.models import TranscriptionTaskParams
from app.core.default_prompt import Prompt
from app.provider.base import LOCAL_QUEUE
from app.provider.registry import UnsupportedModelError, model_capabilities
from app.runtime import keep_awake
from app.tasks.lifecycle import Task, TaskLifecycle
from app.transcription.pipeline import task_prompt, transcribe_audio


def run_transcription(task_params_dict: dict, task_uuid: str) -> dict:
    """單檔轉錄：去靜音 → 轉錄 → 格式轉換 → 計費 → 寫 DB。

    暫時錯誤在分段轉錄裡重試出錯的那一段，執行模式不重試整個任務。本機的任務在跑時不讓電腦自動睡眠
    （:mod:`app.runtime.keep_awake`，#411）：在執行任務的行程向系統要求，結束、失敗或取消之後過了寬限時間才
    撤銷。Gemini 的任務不要求：批次模式可能要等一整天，不該讓電腦一直醒著（#402 Q10）。
    """
    params = TranscriptionTaskParams.model_validate(task_params_dict)
    # 只組一次：送出的和任務紀錄記下的是同一份（#343）
    prompt = task_prompt(params)
    release = keep_awake.hold() if _runs_locally(params) else _nothing_held
    try:
        return TaskLifecycle(task_uuid, _task(params, prompt)).run(
            lambda audio, progress: transcribe_audio(params, task_uuid, audio, progress, prompt))
    finally:
        release()


def _runs_locally(params: TranscriptionTaskParams) -> bool:
    """本機的任務：排在本機的佇列，用這台電腦的顯卡或 CPU 轉錄。模型不在清單上時當成不是，任務會失敗。"""
    try:
        return model_capabilities(params.provider, params.model).queue == LOCAL_QUEUE
    except UnsupportedModelError:
        return False


def _nothing_held() -> None:
    pass


def abandon_transcription(task_params_dict: dict, task_uuid: str, *, cancelled: bool) -> None:
    """收尾一個不會再執行的單檔任務（見 :meth:`TaskLifecycle.abandon`）。

    執行模式在任務不會再執行時呼叫：在佇列中被撤銷（``cancelled``），或應用程式關閉時還在排隊。
    """
    params = TranscriptionTaskParams.model_validate(task_params_dict)
    TaskLifecycle(task_uuid, _task(params)).abandon(cancelled=cancelled)


def _task(params: TranscriptionTaskParams, prompt: Optional[Prompt] = None) -> Task:
    return Task(
        file_path=params.file_path,
        file_uid=params.file_uid,
        client_id=params.client_id,
        original_filename=params.original_filename,
        provider=params.provider,
        model=params.model,
        source_lang=params.source_lang,
        speaker_count=params.speaker_count,
        target_lang=params.target_lang,
        session_id=params.session_id,
        prompt=prompt,
        device=params.device,
        recorded_at=params.recorded_at,
        file_modified_at=params.file_modified_at,
    )
