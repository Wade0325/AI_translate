"""任務生命週期模組：一個任務的狀態轉換與副作用都在這裡，單檔任務與批次的每個檔案都一樣。

    排隊中 → 開始 → 進度 … → 完成／失敗／取消 → 收尾 → 宣告結果

單檔任務送出時先寫下排隊中的任務紀錄，再交給執行模式（:meth:`TaskLifecycle.queue`）；輪到它時一次跑完
（:meth:`TaskLifecycle.run`）：呼叫端只給「怎麼轉錄」，拿到輸入音檔與進度與取消物件，回傳轉錄結果。
批次的每個檔案沒有排隊中，分兩段：送出之前開始（:meth:`TaskLifecycle.start`），批次的
結果回來時結束（:meth:`TaskLifecycle.end`）；結果可能在重啟之後才從復原入口回來，這時從任務紀錄
接回（:meth:`TaskLifecycle.resume`）。任務紀錄與片段、計價、狀態廣播、取消旗標、保留音檔與清理
輸入音檔都在這裡，每條規則只寫一次：

- 單檔任務從送出起就有紀錄（#426）：紀錄的先後就是佇列的先後；開始轉錄時才改成處理中，處理時間不含排隊的
  時間。交不出去的不留下紀錄，也不留下上傳檔；輪到時紀錄已經取消或刪掉的，不開始，也不再寫一筆。
- 取消不是失敗：任務紀錄寫 CANCELLED。開始前就取消的任務也有紀錄，不呼叫供應商；
  使用者取消之後，供應商才跑完或才出錯，都不蓋掉取消。其他狀態照實改寫：啟動清掃把
  還在跑的任務記成失敗，任務之後跑完就記成完成。
- 暫時錯誤在出錯的那一步等一段時間再做一次：分段轉錄重試出錯的那一段
  （:mod:`app.transcription.chunked_transcription`），批次重做上傳、送出或查詢（:mod:`app.tasks.batch_core`）；
  執行模式不重試整個任務。萬一有暫時錯誤漏到這裡，一律照失敗處理，任務不會停在處理中。
- 完成和轉錄結果一起寫：任務紀錄記成完成，和轉錄結果（片段、凍結的原始轉錄副本、掉尾的起點）
  在同一個交易，片段寫不進去就照失敗處理。
- 同一個任務再完成一次時（Docker 模式的重派、批次從復原入口再結束一次），任務只要有任何校正紀錄
  或確認狀態，這次的轉錄結果就不寫，原本的都留著：校正紀錄對照的原始轉錄不能在使用者背後換掉
  （ADR 0011）。完成時送給畫面的輸出從留下來的結果產生；這一次執行的紀錄（狀態、完成時間、耗時、
  用量與費用、處理模式）照常更新。沒有的任務整批換成這次的結果。
- 說話者標記照說話者人數：任務紀錄記下人數，完成時送給畫面的輸出格式照
  :func:`app.services.output_format.speaker_labels_for` 帶或不帶說話者標記，和之後下載的相同；人數做出來
  之前的任務照當時的 Multi-Speaker 開關。片段與凍結的原始轉錄副本不論人數都有說話者編號（#351、ADR-0007）。
- 可能掉尾時記下起點：轉錄結果帶著可能掉尾的起點（:mod:`app.transcription.tail_loss`）時，完成時記進
  任務紀錄、隨完成的廣播送給畫面，畫面照它告訴使用者從哪裡起可能沒有轉錄到；任務照樣完成（#257）。
- 開始轉錄時記下轉錄環境與送出的提示詞（#343）：轉錄環境（:func:`app.services.environment_manifest.for_task`）
  每個任務都記，回應寫明模型版本時（Gemini）完成時補記；送出的提示詞只有吃提示詞的模型記，附了使用者
  文稿時只記有附（:class:`app.core.default_prompt.Prompt`）。沒開始就結束的任務不記；記不下轉錄環境時
  只記 log，任務照樣轉錄。畫面不顯示這些。它們說明的是原始轉錄，跟著轉錄結果走：同一個任務再執行一次
  而原本的轉錄結果留著時，轉錄環境與提示詞也留著原本的。
- 計價照模型能力的計價方式；實際以 Flex 或批次完成的照設定打折。供應商已經回應的用量，
  不論任務完成、失敗或取消都記下用量與費用（供應商照樣收費）：例如取消之前已經轉完的段、
  回應解析不出任何一行、分段轉錄的某一段失敗、片段寫不進去。失敗與取消時 token 數是 0
  （例如本機的模型不回報 token）就不記，紀錄的用量留空。
- 先保留音檔，再清理：不論結果（連被強制終止也一樣），輸入音檔先搬進保留區。關掉保留
  音檔時刪掉上傳檔；開著卻保留不成時，上傳檔是唯一的一份，留在暫存區。最後清掉
  取消旗標。收尾的每一步各自保護，失敗只記 log。
- 不會再執行的任務也收尾（:meth:`TaskLifecycle.abandon`）：排隊時被撤銷的、應用程式關閉時還在排隊的，
  以及沒有正常關閉、下次啟動才收拾的，一樣留下紀錄、保留或清理上傳檔。應用程式關閉時還沒結束的，音檔搬進
  保留區之後才記成失敗：沒搬成、或搬到一半又被結束的，下次啟動再收。
- 收尾之後才宣告結果：畫面收到完成、失敗或取消時，紀錄、片段與保留音檔都已就緒。
- 失敗帶錯誤碼：讓任務失敗的例外由 :func:`app.core.error_codes.describe` 對應成錯誤碼與細節，
  一起記進任務紀錄、隨失敗的狀態廣播送給畫面；畫面照錯誤碼顯示原因與下一步（#24 門檻 4）。
- 資料庫出錯不轉述例外：資料庫例外一接到就換成只有類型與原因的
  :class:`~app.exceptions.TaskDatabaseError`（:func:`~app.database.session.without_db_details`），
  記進 log 與往上拋給執行模式的都是它；畫面與任務紀錄只有錯誤碼，細節是空的。
  批次在任務之外出錯時也照這條規則。

狀態廣播與查詢取消只經由執行模式模組（:mod:`app.runtime.run_mode`）。
"""

from __future__ import annotations

import threading
import time
import traceback
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional, Union, cast

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core import speaker_count as speakers
from app.core.config import get_settings
from app.core.default_prompt import Prompt
from app.core.speaker_count import SpeakerCount
from app.core.error_codes import ErrorCode, Failure, TaskFailedError, describe
from app.core.task_status import TaskStatus
from app.database.session import SessionLocal, without_db_details
from app.exceptions import TranscriptionCancelledError
from app.provider.base import ModelCapabilities, ProgressAndCancel
from app.provider.registry import UnsupportedModelError, model_capabilities
from app.repositories.correction_repository import CorrectionRepository
from app.repositories.transcript_segment_repository import TranscriptSegmentRepository
from app.repositories.transcription_log_repository import TranscriptionLogRepository
from app.runtime import run_mode
from app.runtime.run_mode import publish_status
from app.services import audio_store, environment_manifest, output_format
from app.services.calculator.models import CalculationItem
from app.services.calculator.service import CalculatorService
from app.services.transcription.models import TranscriptionResponse, TranscriptionTaskResult
from app.utils.audio import get_audio_duration
from app.utils.logger import setup_logger
from app.utils.paths import is_temp_upload

logger = setup_logger(__name__)

Transcribe = Callable[[Path, ProgressAndCancel], TranscriptionTaskResult]
"""轉錄輸入音檔；見 :meth:`TaskLifecycle.run`。"""


@dataclass(frozen=True)
class Task:
    """任務生命週期要知道的一個任務：任務紀錄的欄位、狀態廣播送到哪裡，以及輸入音檔。"""

    file_path: Optional[str]
    """輸入音檔（上傳檔），收尾時保留或清理。不知道在哪裡時是 None：改版前送出、升級後才從復原入口
    結束的批次沒有存下上傳檔。"""
    file_uid: str
    """畫面上的檔案代號：狀態廣播帶著它。同一個檔案重新轉錄時是新的任務，代號不變。"""
    client_id: str
    """狀態廣播送到哪一條 WebSocket：單檔任務是 ``file_uid``，批次的檔案是批次。"""
    original_filename: str
    provider: str
    model: str
    source_lang: str
    speaker_count: Optional[SpeakerCount]
    """說話者人數（:mod:`app.core.speaker_count`）：輸出格式帶不帶說話者標記照它（見
    :func:`app.services.output_format.speaker_labels_for`）。只有接回人數做出來之前開始的任務
    （:meth:`TaskLifecycle.resume`）時是 None，這時照 ``multi_speaker`` 的舊規則。"""
    target_lang: Optional[str] = None
    session_id: Optional[str] = None
    batch_id: Optional[str] = None
    """所屬的批次；單檔任務是 None。批次的檔案記在批次底下，狀態廣播也帶著它。"""
    prompt: Optional[Prompt] = None
    """送出的提示詞，開始時記進任務紀錄（模型不吃提示詞時不記）。不會開始轉錄的任務（:meth:`TaskLifecycle.abandon`）
    與接回的任務（:meth:`TaskLifecycle.resume`，開始時已經記了）是 None。"""
    multi_speaker: Optional[bool] = None
    """舊的 Multi-Speaker 開關，只有接回人數做出來之前開始的任務時從任務紀錄讀回來；新任務不寫。"""
    device: Optional[str] = None
    """使用者替這個任務選的本機裝置（GLOSSARY「裝置」，#406）；None 是沒選。轉錄環境照它記用的裝置。"""
    recorded_at: Optional[datetime] = None
    """檔案裡記的錄音時間（GLOSSARY，:mod:`app.utils.recorded_at`）；None 是檔案沒有記，或記的不能用（看不懂、
    不合理）。接回的任務（:meth:`TaskLifecycle.resume`）也是 None：已經記進任務紀錄了，``file_modified_at``
    也一樣。"""
    file_modified_at: Optional[datetime] = None
    """檔案修改時間；None 是瀏覽器沒有送，或送來的不能用。"""
    has_record: bool = False
    """已經有任務紀錄了（送出時寫的，:meth:`TaskLifecycle.queue`；或接回的任務）：之後查不到就是使用者刪掉了，不再
    寫一筆。"""

    @property
    def speaker_labels(self) -> output_format.SpeakerLabels:
        """這個任務的輸出帶不帶說話者標記（:func:`app.services.output_format.speaker_labels_for`）。"""
        return output_format.speaker_labels_for(self.speaker_count, self.multi_speaker)


@dataclass(frozen=True)
class _Outcome:
    """任務這一次執行的結果：要宣告的狀態，以及收尾之後要回傳或往上拋的東西。"""

    status: TaskStatus
    text: str
    """宣告時的狀態文字。"""
    broadcast_result: Optional[dict] = None
    """完成時隨宣告送給畫面的結果。"""
    error: Optional[Exception] = None
    """收尾之後往上拋，讓執行模式記下失敗。"""
    return_value: Optional[dict] = None
    """:meth:`TaskLifecycle.run` 回傳給執行模式的值。"""
    failure: Optional[Failure] = None
    """失敗時的錯誤碼與細節，隨宣告送給畫面。"""


_COMPLETED_TEXT = "完成"
CANCELLED_TEXT = "已取消"


def _failed_text(detail: Optional[str]) -> str:
    """失敗時宣告的狀態文字：帶著細節，沒有細節時只說失敗。"""
    return f"任務失敗: {detail}" if detail else "任務失敗"


def _cancelled() -> _Outcome:
    return _Outcome(TaskStatus.CANCELLED, CANCELLED_TEXT, return_value={"cancelled": True})


def _failed(failure: Failure, error: Exception) -> _Outcome:
    """失敗：宣告時的狀態文字帶著細節，錯誤碼與細節另外放在宣告的欄位裡（見 :meth:`TaskLifecycle._publish`）。"""
    return _Outcome(TaskStatus.FAILED, _failed_text(failure.detail), error=error, failure=failure)


@contextmanager
def best_effort(step: str, task_uuid) -> Iterator[None]:
    """收尾或取消這個任務的一步：失敗只記 log，接著做下一步。"""
    try:
        yield
    except Exception as e:
        logger.warning(f"{step}失敗 (task={task_uuid}): {without_db_details(e)}")


class _Submissions:
    """單檔任務一個一個送出：寫下排隊中的紀錄、交給執行模式之後，才輪到下一個，紀錄的先後就是佇列的先後。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last = datetime.min

    @contextmanager
    def next(self) -> Iterator[datetime]:
        """輪到這個任務；給它送出的時間，一定比上一個任務晚：Windows 的時鐘一格約 15.6 毫秒，連續送出的任務會
        讀到同一個時間。"""
        with self._lock:
            self._last = max(datetime.now(), self._last + timedelta(microseconds=1))
            yield self._last


_submissions = _Submissions()


class TaskLifecycle:
    """一個任務的生命週期；每次執行建立一個（Docker 模式的重派會讓同一個任務再執行一次），
    批次的檔案在結果回來時另外接回一個（:meth:`resume`）。"""

    def __init__(self, task_uuid: str, task: Task, *, duration: float = 0.0,
                 started_at: Optional[float] = None, environment: Optional[Dict[str, Any]] = None):
        """``duration``、``started_at`` 與 ``environment`` 給接回的任務用：開始時量到的長度、開始的時間
        （處理時間從這裡算起），以及開始時記下的轉錄環境。新的任務在開始時才量長度、記轉錄環境，處理時間
        從建立這個物件時算起。"""
        self._task_uuid = task_uuid
        self._task = task
        self._input = _resolve_input(task.file_path, task_uuid)
        self._started_at = time.time() if started_at is None else started_at
        self._duration = duration
        self._environment = environment
        # 開始時記下的轉錄環境與提示詞（:meth:`_start`）；接回的任務沒有
        self._started: Optional[dict] = None
        # 紀錄已經不在了（使用者取消之後刪掉了，或提交失敗收回了）：收尾時不留著它的音檔，也不宣告
        self._deleted = False
        self._records = TranscriptionLogRepository()
        # 轉接器設的提示（:meth:`ProgressAndCancel.set_notice`）：處理中的廣播都帶著它，直到拿掉
        self._notice: Optional[str] = None
        self._progress = ProgressAndCancel(self._report, self._cancel_requested, self._set_notice)

    @classmethod
    def resume(cls, task_uuid: str, *, file_path: Optional[str],
               duration: float) -> Optional[TaskLifecycle]:
        """接回一個已經有紀錄的任務，接著結束它：批次的檔案在結果回來時（:meth:`end`），可能已經是
        另一個行程（重啟之後從復原入口）；上一次執行時沒有結束的單檔任務，下次啟動時收拾（:meth:`abandon`）。

        任務的資訊讀它自己的任務紀錄，處理時間從開始轉錄的時間算起；``file_path`` 與 ``duration``
        是開始時的輸入音檔與量到的長度。紀錄不在了（例如使用者把它刪掉了）時回 None。

        Raises:
            TaskDatabaseError: 讀不到任務紀錄（資料庫出錯）。
        """
        try:
            with SessionLocal() as db:
                record = TranscriptionLogRepository().get(db, task_uuid)
        except SQLAlchemyError as e:
            raise without_db_details(e) from None
        if record is None:
            return None
        task = Task(
            file_path=file_path,
            file_uid=record.file_uid or "",
            client_id=record.batch_id or record.file_uid or "",
            original_filename=record.original_filename or "",
            provider=record.provider or "",
            model=record.model_used or "",
            source_lang=record.source_language or "",
            speaker_count=speakers.from_column(cast(Optional[str], record.speaker_count)),
            target_lang=record.target_language,
            session_id=record.session_id,
            batch_id=record.batch_id,
            multi_speaker=cast(Optional[bool], record.multi_speaker),
            has_record=True,
        )
        return cls(str(task_uuid), task, duration=duration,
                   started_at=record.began_at.timestamp() if record.began_at else None,
                   environment=environment_manifest.from_record(
                       cast(Optional[str], record.transcription_environment)))

    @property
    def task_uuid(self) -> str:
        return self._task_uuid

    @property
    def progress(self) -> ProgressAndCancel:
        """這個任務的進度與取消物件；批次在送出之前用它回報這個檔案的進度。"""
        return self._progress

    @property
    def duration(self) -> float:
        """輸入音檔的長度（秒），開始時量；量不到時是 0。"""
        return self._duration

    def queue(self, hand_over: Callable[[], None]) -> None:
        """送出一個單檔任務：寫下排隊中的任務紀錄，再交給執行模式（``hand_over``）。開始轉錄時才改成處理中。

        紀錄寫不進去、或交不出去時沒有任務：收掉紀錄與上傳檔，例外照樣往上拋。
        """
        try:
            with _submissions.next() as submitted_at:
                with SessionLocal() as db:
                    self._records.insert_log(db, {
                        "task_uuid": self._task_uuid, "status": TaskStatus.QUEUED,
                        "request_timestamp": submitted_at, **self._record_fields()})
                hand_over()
        except BaseException:
            self._withdraw()
            raise

    def run(self, transcribe: Transcribe) -> dict:
        """跑完這個任務，回傳給執行模式的結果。

        ``transcribe`` 拿到輸入音檔與進度與取消物件，回傳轉錄結果。它自己產生的暫存檔與
        供應商資源要自己清，輸入音檔不能動。使用者取消時拋
        :class:`~app.exceptions.TranscriptionCancelledError`，其他例外都算失敗。

        Raises:
            Exception: 失敗時，收尾與宣告都做完之後，原本的例外往上拋，讓執行模式記下失敗；
                資料庫例外換成 :class:`~app.exceptions.TaskDatabaseError`。
        """
        outcome = self._to_the_end(lambda db: self._attempt(db, transcribe))
        if outcome.error is not None:
            raise outcome.error
        return outcome.return_value or {}

    def start(self) -> None:
        """開始：建立任務紀錄並廣播處理中，量輸入音檔的長度。批次在送出之前對每個檔案呼叫一次，
        之後由 :meth:`end` 結束。

        Raises:
            TaskDatabaseError: 任務紀錄寫不進去。
        """
        try:
            with SessionLocal() as db:
                self._start(db)
        except SQLAlchemyError as e:
            raise without_db_details(e) from None

    def end(self, result: Union[TranscriptionTaskResult, Exception]) -> Optional[dict]:
        """結束一個已經開始的任務（批次的檔案）：記下完成或失敗、收尾，再宣告結果。

        ``result`` 是供應商的轉錄結果，時間已經在原音檔的時間軸上；或是讓這個任務失敗的例外，例如
        上傳失敗、整個批次失敗。回傳完成時送給畫面的結果，沒有完成時是 None。不往上拋例外：一個
        檔案失敗不影響同一批的其他檔案。
        """
        if isinstance(result, Exception):
            error = result
            outcome = self._to_the_end(lambda db: self._failed_attempt(db, error))
        else:
            outcome = self._to_the_end(lambda db: self._conclude(db, result))
        return outcome.broadcast_result if outcome.status == TaskStatus.COMPLETED else None

    def abandon(self, *, cancelled: bool) -> None:
        """收尾一個不會再執行的任務：排隊時被撤銷（``cancelled``），或應用程式關閉時還沒結束（關閉時還在
        排隊；或沒有正常關閉，下次啟動才收）。

        留下任務紀錄（被撤銷的記成已取消，關閉時還沒結束的記成失敗），照一般的收尾保留或清理上傳檔、
        清掉取消旗標。不宣告結果：撤銷時取消端點已經宣告過了，關閉時也沒有畫面在聽。出錯時只記 log。
        """
        with SessionLocal() as db:
            if not cancelled:
                with best_effort("收拾沒有做完的任務", self._task_uuid):
                    self._interrupt(db)
                return
            try:
                self._cancel_before_start(db)
            except Exception as e:
                logger.error(
                    f"任務 {self._task_uuid} 無法更新任務紀錄: {without_db_details(e)}")
            finally:
                self._finish(db)

    # ── 狀態轉換 ──────────────────────────────────────────────────
    def _to_the_end(self, step: Callable[[Session], _Outcome]) -> _Outcome:
        """做完一次狀態轉換之後一定收尾，收尾之後才宣告：畫面收到結果時，紀錄、片段與保留音檔都已
        就緒。"""
        outcome: Optional[_Outcome] = None
        with SessionLocal() as db:
            try:
                outcome = step(db)
            except Exception as e:
                # 連任務紀錄都寫不進去（例如資料庫連不上）：照樣收尾，宣告失敗
                error = without_db_details(e)
                logger.error(f"任務 {self._task_uuid} 無法更新任務紀錄: {error}")
                outcome = _failed(describe(error), error)
            finally:
                # 一定收尾。被強制終止時（Docker 模式的 gevent 丟 GreenletExit，不是 Exception）
                # 例外照樣往上拋、不宣告結果，但上傳的音檔已經保留或清掉
                self._finish(db)
        if not self._deleted:
            # 紀錄已經不在的不宣告：取消之後刪掉的、提交失敗收回的，畫面都已經知道了
            self._announce(outcome)
        return outcome

    def _attempt(self, db: Session, transcribe: Transcribe) -> _Outcome:
        try:
            if self._progress.cancel_requested() or not self._start(db):
                return self._cancel_before_start(db)
            result = transcribe(self._input, self._progress)
        except Exception as e:
            return self._failed_attempt(db, e)
        return self._conclude(db, result)

    def _conclude(self, db: Session, result: TranscriptionTaskResult) -> _Outcome:
        """供應商轉錄完了：記下完成；使用者已經取消、或沒有轉錄結果時，改記取消或失敗。

        不論記成哪一種，``result`` 的用量都照記：供應商已經回應，照樣收費。
        """
        try:
            if self._progress.cancel_requested():
                # 供應商沒理會取消、照樣跑完：使用者已經取消，不採用這次的結果（用量照記）
                return self._cancel(db, result)
            if not result.success:
                # 失敗結果的 text 是錯誤描述而非 LRC，不能標成完成、產出空字幕
                raise TaskFailedError(result.error_code or ErrorCode.INTERNAL, result.text)
            if not result.segments:
                # 每一段都沒有內容（例如 Gemini 沒寫出任何帶時間戳的行、本機的模型沒有轉錄出任何內容）：
                # 沒有轉錄結果，一樣不能標成完成；text 是供應商寫的原因
                raise TaskFailedError(result.error_code or ErrorCode.NO_TRANSCRIPT, result.text)
            return self._complete(db, result)
        except Exception as e:
            return self._failed_attempt(db, e, usage=result)

    def _failed_attempt(self, db: Session, error: Exception,
                        usage: Optional[TranscriptionTaskResult] = None) -> _Outcome:
        """這一次沒有完成：使用者取消的記成取消，其他記成失敗。

        ``usage`` 是轉錄結果回來之後才失敗時，供應商已經回應的用量，記成哪一種都照記；使用者取消
        時，到目前為止的用量附在 :class:`~app.exceptions.TranscriptionCancelledError` 上。
        """
        # 失敗的寫入可能讓 session 停在 pending rollback，先復原才寫得進紀錄
        db.rollback()
        if isinstance(error, TranscriptionCancelledError):
            # 取消前已經轉完的段落，供應商照樣收費：用量照記
            return self._cancel(db, error.billed_usage)
        if self._progress.cancel_requested():
            # 使用者取消之後才冒出的錯誤（例如 503 剛好回來）也算取消：不算失敗
            return self._cancel(db, usage)
        return self._fail(db, without_db_details(error), usage)

    def _start(self, db: Session) -> bool:
        """開始：任務紀錄改成處理中（連同轉錄環境與送出的提示詞；還沒有紀錄的任務這時建立），廣播處理中。

        回傳有沒有開始：紀錄已經取消，或送出時寫的紀錄已經刪掉了，就不開始、也不廣播。

        同一個任務再執行一次（Docker 模式的重派）、而任務已經有校正紀錄或確認狀態時，轉錄環境與提示詞
        留著原本的：這次的轉錄結果不會寫（:meth:`_complete`），它們說明的是留下來的那份原始轉錄。
        """
        task = self._task
        self._environment = self._describe_environment()
        self._started = self._started_fields()
        kept = CorrectionRepository.touched_by_user(db, self._task_uuid)
        started = self._records.start_log(
            db, self._task_uuid, {"status": TaskStatus.PROCESSING, **({} if kept else self._started)},
            started_at=datetime.now(), new_record=None if task.has_record else self._record_fields())
        if not started:
            return False
        if task.session_id:
            logger.info(
                f"TranscriptionLog started session_id={task.session_id} file_uid={task.file_uid}")
        else:
            logger.warning(f"TranscriptionLog missing session_id file_uid={task.file_uid}")
        logger.info(f"Transcription task started. Task ID: {self._task_uuid}")

        self._progress.report("準備中")
        self._duration = get_audio_duration(self._input) or 0.0
        if self._duration > 0:
            logger.info(
                f"Audio file {self._input.name} for task {self._task_uuid}: "
                f"{self._duration:.2f} seconds")
        else:
            logger.warning(f"Could not read audio duration for {self._input.name}.")
        return True

    def _complete(self, db: Session, result: TranscriptionTaskResult) -> _Outcome:
        """完成：產生輸出格式、計價、記下這一次執行，再存這次的轉錄結果；任務已經有校正紀錄或確認狀態時
        改成留著原本的（:meth:`_keep_previous_transcript`）。"""
        logger.info(
            f"Transcription complete. Task ID: {self._task_uuid}. "
            f"Tokens used: {result.total_tokens:,}")
        if result.tail_loss_from is not None:
            logger.warning(f"任務 {self._task_uuid} 可能掉尾：原音檔 {result.tail_loss_from:.1f} 秒"
                           f"之後可能沒有轉錄到（音檔長 {self._duration:.1f} 秒）")

        self._progress.report("整理結果中")
        labels = self._task.speaker_labels
        transcripts = output_format.for_result(result, speaker_labels=labels).model_dump()

        self._progress.report("計算費用中")
        elapsed = self._elapsed()
        tokens, cost = self._price(result, elapsed)

        # 這一次執行的紀錄，和轉錄結果寫進同一個交易：看得到完成時片段已經在了；片段寫不進去就連完成
        # 一起退回，照失敗處理。這個 UPDATE 也鎖住任務紀錄到 commit 為止；記校正紀錄之前也鎖同一列
        # （app.repositories.correction_repository 的 _lock_task），下面判斷時才不會漏掉剛記下的校正紀錄。
        # 標確認狀態的寫入也要先鎖這一列，才同樣不會漏掉
        completed = self._records.update_log_unless_cancelled(db, self._task_uuid, {
            "status": TaskStatus.COMPLETED,
            "unseen": True,
            "audio_duration_seconds": self._duration,
            "processing_time_seconds": elapsed,
            "total_tokens": tokens,
            "cost": cost,
            "completed_at": datetime.now(),
            "service_tier_used": result.service_tier_used or "standard",
        }, commit=False)
        # 只有取消不蓋掉；其他狀態照實記成完成（例如啟動清掃把還在跑的任務記成了失敗）
        if not completed and self._is_record_cancelled(db):
            # 取消端點剛好先把紀錄記成已取消：完成不蓋掉取消，也不宣告完成
            return self._cancel(db, result)
        kept: Optional[dict] = None
        if completed:
            if CorrectionRepository.touched_by_user(db, self._task_uuid):
                kept = self._keep_previous_transcript(db)
            else:
                self._save_transcript(db, result)
            db.commit()
            logger.info(f"Task status updated to COMPLETED. Task ID: {self._task_uuid}")
        else:
            # 片段也不寫：沒有紀錄的片段找不到，Postgres 也會擋下
            logger.warning(f"找不到任務紀錄（可能在處理中被刪掉了）: {self._task_uuid}")
            self._deleted = self._task.has_record

        response = kept or _completed_response(
            self._task_uuid, transcripts, tokens=tokens, cost=cost, model=self._task.model,
            source_language=self._task.source_lang, duration=self._duration,
            speaker_count=output_format.speakers_in_output(result.segments, labels),
            selected_speaker_count=self._task.speaker_count, tail_loss_from=result.tail_loss_from)
        return _Outcome(TaskStatus.COMPLETED, _COMPLETED_TEXT, broadcast_result=response,
                        return_value={"raw_lrc_text": response["transcripts"]["lrc"]})

    def _cancel(self, db: Session, usage: Optional[TranscriptionTaskResult] = None) -> _Outcome:
        """取消：不是失敗，任務紀錄寫 CANCELLED。

        使用者取消之後供應商才跑完、或分段轉錄已經轉完幾段（``usage`` 是它們的用量）時，
        照樣記下用量與費用（見 :meth:`_usage`）：供應商照樣收費（例如 Gemini 已經送出的生成），
        計費頁不能少算。
        """
        logger.info(f"Transcription task {self._task_uuid} cancelled by user.")
        record = self._records.update_log(
            db, self._task_uuid, {**self._cancelled_fields(), **self._usage(usage)})
        self._deleted = record is None  # 取消之後，使用者馬上刪掉了紀錄
        return _cancelled()

    def _cancel_before_start(self, db: Session) -> _Outcome:
        """開始前就取消（或紀錄已經刪掉了）：任務紀錄是已取消，不呼叫供應商。

        任務排隊時被取消，revoke 卻沒送到 worker（例如 worker 當時離線），
        任務照樣會開始，靠取消旗標與任務紀錄在這裡攔下。不會再執行的任務（:meth:`abandon`）也記成這樣。
        """
        logger.info(
            f"任務 {self._task_uuid} 在啟動前已被取消 (file_uid={self._task.file_uid})")
        self._end_abandoned(db, self._cancelled_fields())
        return _cancelled()

    def _interrupt(self, db: Session) -> None:
        """應用程式關閉時還沒結束的任務：先收尾，最後才記成失敗，細節寫明那時在排隊還是在轉錄。

        記成失敗之後，下次啟動就不會再收它（``app.tasks.transcribe_core.end_interrupted_tasks``），留在暫存區的錄音會被
        當成沒有人要的清掉。所以錄音搬不走、紀錄寫不進去，或收到一半行程又被結束時，紀錄都還是沒有結束，下次啟動再收。
        """
        # 批次的檔案開始時才寫紀錄：關閉時還在排隊的還沒有
        status = self._records.current_status(db, self._task_uuid) if self._task.has_record else TaskStatus.QUEUED
        self._deleted = status is None
        retained = self._finish(db)
        if self._task.has_record and self._input is not None and _is_upload(self._input):
            logger.warning(f"任務 {self._task_uuid} 的上傳檔還在暫存區，下次啟動再收拾")
            return
        if retained:
            # 應用程式可能隔很久才再打開：保留天數從現在起算，剛救回來的錄音才不會馬上過期
            audio_store.restart_retention(retained)
        detail = ("應用程式在轉錄途中關閉或重新啟動了，任務沒有做完" if status == TaskStatus.PROCESSING
                  else "應用程式關閉時任務還在排隊，沒有開始轉錄")
        logger.warning(f"任務 {self._task_uuid} 沒有做完就停了: {detail}")
        self._end_abandoned(db, {
            "status": TaskStatus.FAILED,
            "unseen": True,
            **Failure(ErrorCode.INTERRUPTED, detail).fields(),
            "completed_at": datetime.now(),
            **({"audio_filename": retained} if retained else {}),
        })

    def _end_abandoned(self, db: Session, fields: dict) -> None:
        """記下不會（再）執行的任務。已經有紀錄的只改那一筆：已經記成取消的照舊，已經刪掉的不再寫。"""
        if not self._task.has_record:
            self._records.insert_log(db, {"task_uuid": self._task_uuid, **self._record_fields(), **fields})
        elif not self._records.update_log_unless_cancelled(db, self._task_uuid, fields):
            self._deleted = self._records.current_status(db, self._task_uuid) is None

    def _withdraw(self) -> None:
        """交不出去的任務不留下紀錄與上傳檔。

        紀錄已經不是排隊中時都不動：執行模式回報出錯、其實收下了任務（例如 Docker 模式的 Redis 收下訊息之後
        才斷線），任務已經開始了，紀錄與上傳檔都是它的。紀錄收不掉時上傳檔也留著，之後和它一起收拾。
        """
        withdrawn = False
        with best_effort("收掉排隊中的任務紀錄", self._task_uuid), SessionLocal() as db:
            withdrawn = self._records.withdraw_queued(db, self._task_uuid)
        if withdrawn and self._input is not None:
            with best_effort("清理上傳檔", self._task_uuid):
                _delete_upload(self._input)

    def _fail(self, db: Session, error: Exception,
              usage: Optional[TranscriptionTaskResult] = None) -> _Outcome:
        """失敗：任務紀錄寫 FAILED 與錯誤碼、細節（:func:`~app.core.error_codes.describe`）。

        供應商已經回應過（``usage`` 是它的用量）時，連同用量與費用一起記下（見 :meth:`_usage`）：
        供應商照樣收費，儀表板與計費頁不能少算。
        """
        logger.error(
            f"Transcription task failed for log ID: {self._task_uuid}\n"
            f"{''.join(traceback.format_exception(error))}")
        failure = describe(error)
        failed = self._records.update_log_unless_cancelled(db, self._task_uuid, {
            "status": TaskStatus.FAILED,
            "unseen": True,
            **failure.fields(),
            "processing_time_seconds": self._elapsed(),
            "completed_at": datetime.now(),
            **self._usage(usage),
        })
        if not failed and self._is_record_cancelled(db):
            # 取消端點剛好先把紀錄記成已取消：失敗不蓋掉取消
            return self._cancel(db, usage)
        # 開始時紀錄就寫不進資料庫的任務也查不到紀錄，它不是使用者刪掉的：照樣宣告失敗
        self._deleted = not failed and self._task.has_record
        return _failed(failure, error)

    def _finish(self, db: Session) -> Optional[str]:
        """收尾：先保留音檔，再清理。回傳保留音檔的檔名，沒有保留時是 None。

        每一步各自保護：失敗只記 log，不中斷後面的步驟，也不蓋掉任務的結果。
        """
        # 音檔搬進保留區：成功要給校正介面重播，失敗／取消要留給再開任務與診斷；
        # 同一個任務再執行一次時（Docker 模式的重派、批次從復原入口再結束一次）從保留區找回它。
        # 使用者刪掉的任務沒有紀錄可以掛，不留
        retained = None
        if self._input is not None and not self._deleted:
            with best_effort("保留音檔", self._task_uuid):
                retained = audio_store.retain(self._input, self._task_uuid)
        if retained:
            with best_effort("記下保留音檔", self._task_uuid):
                # 前面失敗的寫入可能讓 session 停在 pending rollback，先復原才寫得進去
                db.rollback()
                self._records.update_log(db, self._task_uuid, {"audio_filename": retained})

        if not retained and self._input is not None:
            if audio_store.enabled() and not self._deleted:
                # 開著保留音檔卻沒保留成（例如保留區寫不進去）：上傳檔是唯一的一份，不刪，
                # 留在暫存區，之後由啟動清掃處理
                logger.warning(
                    f"音檔沒保留成，上傳檔留在暫存區 (task={self._task_uuid}): {self._input}")
            else:
                with best_effort("清理上傳檔", self._task_uuid):
                    _delete_upload(self._input)
        # 任務結束之後沒有人再看取消旗標。應用程式正在關閉時，旗標已經跟著執行模式沒了，不必清
        with best_effort("清除取消旗標", self._task_uuid), suppress(run_mode.RunModeClosedError):
            run_mode.get().clear_cancel(self._task_uuid)
        return retained

    # ── 進度與廣播 ────────────────────────────────────────────────
    def _report(self, text: str) -> None:
        self._publish(text, TaskStatus.PROCESSING, notice=self._notice)

    def _set_notice(self, text: Optional[str]) -> None:
        self._notice = text

    def _cancel_requested(self) -> bool:
        return run_mode.get().is_cancel_requested(self._task_uuid)

    def _announce(self, outcome: _Outcome) -> None:
        self._publish(outcome.text, outcome.status, outcome.broadcast_result, outcome.failure)

    def _publish(self, text: str, status: TaskStatus, result: Optional[dict] = None,
                 failure: Optional[Failure] = None, *, notice: Optional[str] = None) -> None:
        """狀態廣播；失敗時另外帶錯誤碼與細節（``error_code``、``error_message``，和任務紀錄同名）。

        ``notice`` 是處理中的提示，放在另一個欄位（``progress_notice``），畫面寫在檔案卡下方。處理中的廣播一律帶這個
        欄位，沒有提示時是 None：畫面收到沒帶的訊息（例如連線中斷後接回時的第一則）時不動提示，要靠 None 才拿掉。
        結束的宣告不帶，畫面在任務結束時一律拿掉。"""
        task = self._task
        fields: Dict[str, Any] = {"batch_id": task.batch_id} if task.batch_id else {}
        if failure is not None:
            fields.update(failure.fields())
        if status == TaskStatus.PROCESSING:
            fields["progress_notice"] = notice
        publish_status(
            task.client_id,
            self._task_uuid,
            text,
            status_code=status,
            file_uid=task.file_uid,
            result_data=result,
            extra=fields or None,
        )

    # ── 小工具 ────────────────────────────────────────────────────
    def _record_fields(self) -> dict:
        task = self._task
        return {
            "original_filename": task.original_filename,
            "model_used": task.model,
            "source_language": task.source_lang,
            # 新任務只寫說話者人數，不寫舊的 multi_speaker
            "speaker_count": speakers.to_column(task.speaker_count),
            "provider": task.provider,
            "target_language": task.target_lang,
            "is_batch": task.batch_id is not None,
            "batch_id": task.batch_id,
            "session_id": task.session_id,
            "file_uid": task.file_uid,
            "upload_filename": Path(task.file_path).name if task.file_path else None,
            "recorded_at": task.recorded_at,
            "file_modified_at": task.file_modified_at,
        }

    def _started_fields(self) -> dict:
        """開始轉錄時才記的欄位（#343）：轉錄環境、送出的提示詞與有沒有附使用者文稿。"""
        prompt = self._task.prompt
        capabilities = self._capabilities()
        # 只有吃提示詞的模型記：本機的模型照樣收到提示詞，但不看它。模型已經從清單拿掉、
        # 不知道它吃不吃時也不記
        reads_prompt = capabilities is not None and capabilities.accepts_prompt
        return {
            "transcription_environment": environment_manifest.to_record(self._environment),
            "sent_prompt": prompt.recorded if prompt and reads_prompt else None,
            # 派送時驗證過：只有吃使用者文稿的模型會附上
            "user_supplied_text_attached": bool(prompt and prompt.user_text_attached),
        }

    def _describe_environment(self) -> Optional[Dict[str, Any]]:
        """這個任務的轉錄環境；記不下時（例如模型已經從清單拿掉）只記 log，任務照樣轉錄。"""
        task = self._task
        try:
            return environment_manifest.for_task(task.provider, task.model, task.device)
        except Exception as e:
            logger.warning(f"任務 {self._task_uuid} 記不下轉錄環境: {e}")
            return None

    def _transcript_source_fields(self, result: TranscriptionTaskResult) -> dict:
        """存這次的轉錄結果時，轉錄環境與提示詞也換成這次的（#343）：開始時記下的那些，轉錄環境再補上
        回應寫明的模型版本（Gemini）。接回的批次檔案開始時已經記過提示詞，這裡只補模型版本；沒有轉錄環境
        （這一欄加上之前開始的任務）時不補。"""
        fields = dict(self._started or {})
        if self._environment is not None and result.model_versions:
            self._environment = environment_manifest.with_model_versions(
                self._environment, result.model_versions)
            fields["transcription_environment"] = environment_manifest.to_record(self._environment)
        return fields

    def _cancelled_fields(self) -> dict:
        return {
            "status": TaskStatus.CANCELLED,
            "error_message": "使用者取消任務",
            "processing_time_seconds": self._elapsed(),
            "completed_at": datetime.now(),
        }

    def _is_record_cancelled(self, db: Session) -> bool:
        return self._records.current_status(db, self._task_uuid) == TaskStatus.CANCELLED

    def _usage(self, result: Optional[TranscriptionTaskResult]) -> dict:
        """取消或失敗時，供應商回報的用量與據此算出的費用，記進任務紀錄的欄位。

        沒有用量時是空的，紀錄的用量欄位留空：沒有結果（例如呼叫本身就出錯），或 token 數是 0
        （例如本機的模型不回報 token）。和 :meth:`_price` 一樣，token 數是 0 就沒有東西可以計價。
        """
        if result is None or result.total_tokens <= 0:
            return {}
        tokens, cost = self._price(result, self._elapsed())
        return {
            "audio_duration_seconds": self._duration,
            "total_tokens": tokens,
            "cost": cost,
            "service_tier_used": result.service_tier_used or "standard",
        }

    def _price(self, result: TranscriptionTaskResult, elapsed: float) -> tuple[int, float]:
        """計價：回傳 (總 token 數, 費用)；收不收費照模型能力的計價方式。"""
        items = []
        if result.total_tokens > 0:
            items.append(CalculationItem(
                task_name="total_transcription",
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                content_type="audio",
            ))
        metrics = CalculatorService().calculate_metrics(
            items=items,
            model=self._task.model,
            processing_time_seconds=elapsed,
            audio_duration_seconds=self._duration,
        )
        if self._pricing() == "free":
            return metrics.total_tokens, 0.0
        cost = metrics.cost
        # 實際以 Flex 完成（不是退回標準）或以批次完成才打折
        discount = _discount(result.service_tier_used)
        if discount is not None:
            cost *= discount
            logger.info(f"處理模式是 {result.service_tier_used}，費用套用 {int(discount * 100)}% 折扣")
        logger.info(f"Metrics calculated. Task ID: {self._task_uuid}. Cost: ${cost:.6f}")
        return metrics.total_tokens, cost

    def _pricing(self) -> str:
        capabilities = self._capabilities()
        # 派送時驗證過；之後才從模型清單拿掉的模型照 token 計價
        return capabilities.pricing if capabilities is not None else "per_token"

    def _capabilities(self) -> Optional[ModelCapabilities]:
        """這個模型現在的模型能力；派送之後才從模型清單拿掉的模型是 None。"""
        try:
            return model_capabilities(self._task.provider, self._task.model)
        except UnsupportedModelError:
            return None

    def _save_transcript(self, db: Session, result: TranscriptionTaskResult) -> None:
        """存這次的轉錄結果：片段、凍結的原始轉錄副本與掉尾的起點都換成這次的，這次沒有的片段也拿掉。
        只寫進目前的交易，由 :meth:`_complete` 提交。

        片段已經依開始時間排好、序號連續（分段轉錄合併時、批次放回原音檔的時間軸時排好）。
        """
        self._records.update_log_unless_cancelled(db, self._task_uuid, {
            # 凍結的原始轉錄副本（ADR-0007）：不論說話者人數都帶說話者標記
            "lrc_content": output_format.frozen_copy(result) or None,
            # 沒有掉尾時寫 None：同一個任務再完成一次時，不留著上一次的起點
            "tail_loss_from_seconds": result.tail_loss_from,
            **self._transcript_source_fields(result),
        }, commit=False)
        count = TranscriptSegmentRepository.replace_for_task(db, self._task_uuid, result.segments)
        logger.info(f"已寫入 {count} 個轉錄片段 (task={self._task_uuid})")

    def _keep_previous_transcript(self, db: Session) -> dict:
        """不存這次的轉錄結果，回傳完成時送給畫面的結果：從留下來的轉錄結果產生（:func:`completed_result`），
        和之後下載的相同，用量與費用是 :meth:`_complete` 剛記下的這一次。在提交之前讀，送出去的就是
        這個交易寫下的。
        """
        logger.info(f"任務已有校正紀錄或確認狀態，保留原本的轉錄結果 (task={self._task_uuid})")
        # _complete 的 UPDATE 不更新 session 裡已經載入的物件：還留著先前載入的任務紀錄時，它的欄位是
        # 更新前的值，先讓它過期，讀到的才是這次記下的。任務紀錄剛在這個交易裡記成完成，一定讀得到
        db.expire_all()
        return cast(dict, completed_result(db, self._task_uuid))

    def _elapsed(self) -> float:
        return time.time() - self._started_at


def completed_result(db: Session, task_uuid) -> Optional[dict]:
    """一個完成的任務完成時送給畫面的結果，從任務紀錄與片段重新產生（輸出格式模組），和完成時
    廣播的相同；沒有紀錄、或紀錄不是完成時是 None。批次取回結果時用它，不另外存一份。

    四種輸出格式和下載端點的預設一樣是校正後版本（#346）：完成之後校正過的任務，取回時拿到的是改好的
    內容，和之後下載的相同。還沒有校正時就是原始轉錄，和完成時廣播的相同。"""
    record = TranscriptionLogRepository().get(db, task_uuid)
    if record is None or record.status != TaskStatus.COMPLETED:
        return None
    version = output_format.Version.CORRECTED
    transcripts = {fmt.value: output_format.for_task(db, record, fmt, version) or ""
                   for fmt in output_format.OutputFormat}
    return _completed_response(
        record.task_uuid, transcripts, tokens=record.total_tokens or 0, cost=record.cost or 0.0,
        model=record.model_used or "", source_language=record.source_language or "",
        duration=record.audio_duration_seconds or 0.0,
        # 說話者數目和四種格式對著同一個版本算
        speaker_count=output_format.speakers_in_task(db, record, version),
        selected_speaker_count=speakers.from_column(cast(Optional[str], record.speaker_count)),
        tail_loss_from=cast(Optional[float], record.tail_loss_from_seconds))


def ended_status(db: Session, task_uuid) -> Optional[dict]:
    """一個已經結束的任務結束時宣告的內容，從任務紀錄（與完成時的片段）重新產生，和當時宣告的相同：
    狀態碼與狀態文字，完成時另有結果（:func:`completed_result`），失敗時另有錯誤碼與細節（和任務紀錄
    同名）。沒有紀錄、或任務還沒結束時是 None。

    連線中斷、錯過了結束的宣告時，接回任務的連線用它補上（#280）。
    """
    record = TranscriptionLogRepository().get(db, task_uuid)
    if record is None:
        return None
    status = cast(str, record.status)
    if status == TaskStatus.COMPLETED:
        return {"status_code": TaskStatus.COMPLETED, "status_text": _COMPLETED_TEXT,
                "result": completed_result(db, task_uuid)}
    if status == TaskStatus.FAILED:
        return failed_status(cast(Optional[str], record.error_code), cast(Optional[str], record.error_message))
    if status == TaskStatus.CANCELLED:
        return {"status_code": TaskStatus.CANCELLED, "status_text": CANCELLED_TEXT}
    return None


def failed_status(error_code: Optional[str], detail: Optional[str]) -> dict:
    """一個失敗的任務宣告結束時的狀態碼、狀態文字、錯誤碼與細節，從任務紀錄的錯誤碼與細節重新產生。"""
    return {"status_code": TaskStatus.FAILED, "status_text": _failed_text(detail),
            "error_code": error_code, "error_message": detail}


def _completed_response(task_uuid, transcripts: dict, *, tokens: int, cost: float, model: str,
                        source_language: str, duration: float, speaker_count: int,
                        selected_speaker_count: Optional[SpeakerCount],
                        tail_loss_from: Optional[float]) -> dict:
    """完成時送給畫面的結果：四種輸出格式、計價、結果與所選的說話者人數，以及可能掉尾的起點。"""
    response = TranscriptionResponse(
        task_uuid=task_uuid,
        transcripts=transcripts,
        tokens_used=tokens,
        cost=cost,
        model=model,
        source_language=source_language,
        audio_duration_seconds=duration,
        speaker_count=speaker_count,
        selected_speaker_count=selected_speaker_count,
        tail_loss_from_seconds=tail_loss_from,
    ).model_dump()
    response["task_uuid"] = response["task_uuid"].hex
    return response


def _discount(service_tier: Optional[str]) -> Optional[float]:
    """這個處理模式的折扣率（費用乘上它）：Flex 與批次照設定，其他不打折，是 None。"""
    settings = get_settings()
    return {"flex": settings.flex_cost_discount,
            "batch": settings.batch_cost_discount}.get(service_tier or "")


def _resolve_input(file_path: Optional[str], task_uuid: str) -> Optional[Path]:
    """輸入音檔；同一個任務再執行一次時（Docker 模式的重派、批次從復原入口再結束一次），上傳檔
    已經搬進保留區，改從那裡找。不知道上傳檔在哪裡時是 None。

    重派沿用同一個 task id，所以保留檔名找得到。
    """
    if not file_path:
        return None
    path = Path(file_path)
    if path.exists():
        return path
    retained = audio_store.resolve(f"{task_uuid}{path.suffix.lower()}")
    if retained:
        logger.info(f"輸入檔已不在 temp_uploads，改用保留的音檔: {retained.name}")
        return retained
    return path


def _is_upload(path: Path) -> bool:
    """這是還在暫存區裡的上傳檔（已經搬進保留區、刪掉了的，或路徑異常的都不是）。"""
    return path.exists() and is_temp_upload(path)


def _delete_upload(path: Path) -> None:
    """刪掉沒有保留下來的上傳檔；只刪 temp_uploads 裡的，路徑異常時寧可不刪。"""
    if _is_upload(path):
        path.unlink()
        logger.info(f"已清理上傳檔: {path.name}")
