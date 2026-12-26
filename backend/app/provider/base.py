"""供應商接縫：分段轉錄、任務與取消只透過這裡的介面認識供應商。

介面只做三件事：轉錄一段音檔（回傳轉錄結果與用量）、釋放這次用到的遠端與暫存資源、
回報每個模型的模型能力。供應商之間的差異收在各自的轉接器裡：

- :class:`app.transcription.local.provider.LocalProvider`：本機
- :class:`app.provider.google.provider.GeminiProvider`：Gemini

支援批次的供應商另外實作 :class:`BatchProvider`（上傳、送出、輪詢）。
依名稱找轉接器、驗證模型屬於供應商，見 :mod:`app.provider.registry`。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Optional, Protocol, Sequence, Tuple

from app.core import speaker_count as speakers
from app.core.speaker_count import SpeakerCount
from app.exceptions import TranscriptionCancelledError
from app.services.transcription.models import TranscriptionTaskResult

LOCAL_QUEUE = "local_asr"
"""本機的佇列（用顯卡或 CPU 轉錄，一次跑一個）：Docker 模式由主機端 GPU worker 消化，免安裝模式是序列化的執行緒池。"""
DEFAULT_QUEUE = "celery"

CANCEL_CHECK_SECONDS = 0.2
"""等待時（:meth:`ProgressAndCancel.wait`）多久查一次使用者取消了沒有。"""


@dataclass(frozen=True)
class ModelCapabilities:
    """一個模型支援哪些輸入與處理方式；依供應商名稱分支的規則都改讀這裡。"""

    single_pass_seconds: float
    """單次能處理的長度（秒）；更長的音檔要分段轉錄。0 = 不分段。

    不建立轉接器就列出來的（registry、模型能力端點）是上限；轉接器回報的是在執行的
    機器上的值，可能更短（本機用顯卡時依顯卡容量收斂，用 CPU 時固定 5 分鐘）。"""
    queue: str
    """工作佇列：``LOCAL_QUEUE`` 或 ``DEFAULT_QUEUE``。"""
    can_terminate: bool
    """執行中能不能強制終止；不能的只靠取消旗標合作式停止。"""
    split_retry_on_failure: bool
    """失敗後能不能切段重試；各段說話者編號互相獨立的模型不能。"""
    continuation: bool
    """某一段提早停止輸出時，要不要從停下的地方附近再轉錄一次並接回（接續，#94）。開著時，分段轉錄
    看轉接器回報的 ``covered_until`` 與語音視圖決定要不要接續（見
    :mod:`app.transcription.continuation`）。"""
    align_speakers_across_chunks: bool
    """分段轉錄合併時，要不要用說話者嵌入把各段的說話者編號對齊成同一套（#93）。各段（與接續段）的說話者
    分離互相獨立的模型才需要；只改片段的說話者編號，送進模型的音檔不變（見
    :mod:`app.transcription.speaker_alignment`）。"""
    converge_to_speaker_count: bool
    """使用者選了 2 到 8 人、轉錄結果的說話者比所選多時，要不要用說話者嵌入收斂到所選人數（#377）。不能指定人數的
    模型才需要（本機的 MOSS：把人數寫進提示詞會讓輸出不帶時間戳，#353）；Gemini 由提示詞寫人數（#352）。只改片段的
    說話者編號（見 :func:`app.transcription.speaker_alignment.converge`）。"""
    accepts_prompt: bool
    accepts_user_text: bool
    supports_batch: bool
    supports_flex: bool
    """處理模式能不能選 Flex（請求帶 ``service_tier="flex"``）。"""
    pricing: Literal["per_token", "free"]
    remove_silence: bool
    """轉錄前要不要剪掉靜音；不剪的照樣找出靜音當分段轉錄的切點（見
    :mod:`app.transcription.silence_removal`）。"""


@dataclass(frozen=True)
class UploadNotice:
    """選這個供應商時，畫面告訴使用者音檔會送到哪裡、對方怎麼使用（#231 Q6）。

    條款常改，``text`` 只寫一句重點，細節連到 ``terms_url`` 的原文，不抄條文。
    """

    text: str
    terms_url: str


@dataclass(frozen=True)
class ProviderInfo:
    """畫面怎麼列出一個供應商：名稱、模型的名稱，以及轉錄要不要使用者的 API 金鑰；
    還有設定頁的「測試」查的是什麼，以及音檔會不會送出本機。"""

    label: str
    requires_api_key: bool
    model_labels: Mapping[str, str] = field(default_factory=dict)
    """畫面上的模型名稱；沒列的模型直接顯示模型名稱。"""
    checks_transcribing_machine: bool = False
    """設定頁的「測試」查的是執行轉錄的那台機器（例如顯卡與模型權重），不是只連一次 API。"""
    upload_notice: Optional[UploadNotice] = None
    """音檔會送出本機時要告訴使用者的事；本機轉錄不送出，是 None。"""
    hidden_models: frozenset[str] = frozenset()
    """畫面上不列出的模型：不在供應商清單（``GET /providers``）上，送出任務、評測與設定頁的「測試」
    照樣接受，留給評測與之後的版本使用（#20）。"""


@dataclass
class TranscribeRequest:
    """轉錄一段音檔需要的設定；同一個任務的每一段共用一份。"""

    model: str
    prompt: str = ""
    source_lang: Optional[str] = None
    service_tier: Optional[str] = None
    """處理模式：None／"standard" 或 "flex"；只有模型能力標明 ``supports_flex`` 的模型會收到 "flex"。"""
    speaker_count: SpeakerCount = speakers.DEFAULT
    """使用者選的說話者人數（:mod:`app.core.speaker_count`）。模型能力標明 ``converge_to_speaker_count`` 時，分段轉錄
    在合併時照它收斂；送進模型的提示詞已經照它組好，轉接器不必看。"""
    single_pass_only: bool = False
    """整段一次送出：提示詞綁著整段音檔的內容（附了使用者文稿，#66），切開的段拿到的也是整份。分段轉錄
    不依單次長度切段、失敗後不切段重試，也不接續；暫時錯誤照樣重送同一段。音檔超過單次長度時要不要送，
    由呼叫端先決定。"""


class ProgressAndCancel:
    """進度與取消物件：任務生命週期建立一個，經分段轉錄一路傳到供應商轉接器。

    同一個物件回報進度（廣播給畫面的處理中訊息），也回答使用者取消了沒有；
    分段轉錄與轉接器只收到它，不另外收 callable。轉接器在自己的檢查點呼叫
    :meth:`raise_if_cancelled`，本機轉接器另用 :meth:`cancel_requested` 產生停止生成的條件。
    沒有檢查點的轉接器照樣跑完時，任務生命週期仍把任務記為已取消、不採用結果。

    畫面只顯示最新一則進度，只報一次的提示會被下一則蓋掉；要一直看得到的提示用 :meth:`set_notice`。
    """

    def __init__(self, report: Callable[[str], None], cancel_requested: Callable[[], bool],
                 set_notice: Optional[Callable[[Optional[str]], None]] = None):
        self._report = report
        self._cancel_requested = cancel_requested
        self._set_notice = set_notice

    def report(self, text: str) -> None:
        """回報一則進度文字。"""
        self._report(text)

    def set_notice(self, text: Optional[str]) -> None:
        """設一則提示：從下一則進度起，每則進度都帶著它，直到換掉或拿掉（``None``）。例如本機用 CPU、可用的記憶體
        不夠時，那一段轉錄的整段期間都提示（#409）。建立時沒給 ``set_notice`` 的（例如評測工具）不記。"""
        if self._set_notice is not None:
            self._set_notice(text)

    def cancel_requested(self) -> bool:
        """使用者是否已要求取消這個任務。"""
        return bool(self._cancel_requested())

    def raise_if_cancelled(self) -> None:
        """使用者已要求取消時拋 :class:`~app.exceptions.TranscriptionCancelledError`。"""
        if self.cancel_requested():
            raise TranscriptionCancelledError("使用者已取消任務")

    def wait(self, seconds: float) -> None:
        """等 ``seconds`` 秒；期間使用者取消就不等了，拋
        :class:`~app.exceptions.TranscriptionCancelledError`。"""
        deadline = time.monotonic() + seconds
        while True:
            self.raise_if_cancelled()
            left = deadline - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, CANCEL_CHECK_SECONDS))


class Provider(Protocol):
    """一個任務專用的供應商轉接器；任務結束時呼叫 :meth:`release`。

    建立轉接器時就確認它能轉錄（權重齊備、金鑰可用），不行就拋出明確的錯誤，
    見 :func:`app.provider.registry.open_provider`。
    """

    def capabilities(self) -> Mapping[str, ModelCapabilities]:
        """這個供應商每個模型在這台機器上的模型能力，key 是模型名稱；分段轉錄照這裡的
        單次長度切。"""

    def transcribe(
        self, audio_path: Path, request: TranscribeRequest, progress: ProgressAndCancel,
    ) -> TranscriptionTaskResult:
        """轉錄一段音檔，回傳轉錄結果（片段）與用量，不附著 LRC 文字；時間軸是這段音檔本身。

        這一段沒有任何內容（例如沒人說話）時可以回傳成功、沒有片段，``text`` 寫為什麼：
        分段轉錄照樣合併其他段，整個任務都沒有片段時才由任務生命週期回報失敗。

        進度經 ``progress`` 回報。使用者取消時拋
        :class:`~app.exceptions.TranscriptionCancelledError`；暫時錯誤（429、503 之類）拋
        :class:`~app.exceptions.TransientError`，回應建議了等待秒數時帶在 ``retry_after``，
        分段轉錄等一段時間再轉這一段。其他錯誤由分段轉錄當成這一段失敗處理。
        """

    def release(self) -> None:
        """釋放這次用到的遠端資源與暫存資源；失敗只記 log，不拋例外。"""


@dataclass(frozen=True)
class BatchStatus:
    """查一次批次的結果。"""

    state: str
    """供應商回報的狀態名稱，原樣放進 log 與整批失敗的原因。"""
    done: bool
    """批次已經結束（成功或失敗），不必再查。"""
    succeeded: bool = False
    results: Tuple[TranscriptionTaskResult, ...] = ()
    """成功結束時每個請求一份轉錄結果，順序和送出時相同，處理模式（``service_tier_used``）是
    ``"batch"``。片段的時間軸是上傳的那個音檔，和 :meth:`Provider.transcribe` 一樣；失敗的請求
    ``success=False``，``text`` 是給使用者看的失敗原因。"""


class BatchProvider(Provider, Protocol):
    """支援批次（模型能力的 ``supports_batch``）的供應商轉接器。

    批次結束後同樣呼叫 :meth:`release` 刪掉遠端資源。
    新的批次用 :func:`app.provider.registry.open_batch_provider` 建立，
    重啟後復原用 :func:`app.provider.registry.reopen_batch_provider`。
    """

    def upload(self, audio_path: Path) -> Any:
        """把一個音檔交給供應商，回傳 :meth:`submit_batch` 要用的代號。"""
        ...

    def submit_batch(self, requests: Sequence[Tuple[Any, str]], display_name: str) -> str:
        """送出批次；每個請求是（:meth:`upload` 的代號, 提示詞）。

        回傳批次名稱：之後輪詢、重啟後復原都用它。
        """
        ...

    def poll_batch(self, name: str) -> BatchStatus:
        """查一次批次的狀態；成功結束時附上每個請求的轉錄結果。"""
        ...
