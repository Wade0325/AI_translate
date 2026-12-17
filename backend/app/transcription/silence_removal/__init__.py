"""去靜音模組：去靜音只有一個入口 :func:`speech_view`，回傳語音視圖；單檔任務與批次都用它。

語音視圖（:class:`SpeechView`）是實際送進模型的音檔，以及把其中的時間還原回原音檔的對照；
分段轉錄照它決定送什麼、切在哪裡，轉錄完把片段放回原音檔的時間軸（:meth:`SpeechTimeline.in_original_order`）。
批次不分段，把它的序列化形式存進資料庫（:meth:`SpeechView.serialized`），結果回來時（可能在重啟
之後）用它把片段放回原音檔的時間軸。剪不剪看兩件事：

- 模型能力的「轉錄前要不要剪掉靜音」：不剪的模型（本機的模型，#95）送原音檔，但照樣找出靜音，
  每段靜音的正中間當分段轉錄的切點。
- 語音佔比：低於門檻（``VAD_SPEECH_RATIO_SKIP_THRESHOLD``，預設 90%）才剪。幾乎全是語音的音檔
  剪不到什麼，送原音檔，切點交給分段轉錄另外找（Silero），和以前一樣。不剪靜音的模型也看這個
  門檻：幾乎全是語音的音檔不拿靜音當切點，切法和剪靜音的模型相同。

語音視圖也記下去靜音找到的靜音（:attr:`SpeechView.silences`），剪不剪都有：檢查掉尾時扣掉它們，最後一個
片段之後只剩靜音就不算沒轉到（:mod:`app.transcription.tail_loss`）。

找靜音只看音量（RMS，見 :func:`app.transcription.silence_removal.preprocess.remove_silence`），用不到 Silero：
沒有 Silero 也照樣去靜音。找不到有聲段（全段靜音、轉檔失敗）時送原音檔。開了
``VAD_KEEP_ARTIFACTS`` 時，只剩語音的音檔與有聲段存進 vad_artifacts/，給本機檢查切得對不對。

去靜音與切點預覽的端點（services/split_preview.py）不轉錄，只顯示去靜音找到的有聲段，判斷會不會剪用這裡的
:func:`worth_removing`。
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.core.config import get_settings
from app.services.inspection_artifacts import persist_speech_extraction
from app.utils.logger import setup_logger

from . import preprocess

logger = setup_logger(__name__)

JUNCTION_TOLERANCE = 1e-6
"""有聲段交界的容許誤差（秒）：離交界這麼近的時間都算落在交界上，吸收浮點誤差。"""

Span = Tuple[float, float]
"""一段時間的（起, 迄）秒數。"""


@dataclass(frozen=True)
class SpeechTimeline:
    """語音視圖的時間怎麼對回原音檔：去靜音保留下來的有聲段，依序無縫接成語音視圖。

    ``voiced`` 是有聲段在原音檔時間軸上的（起, 迄）秒數，依時間排列、互不重疊；空的代表沒有
    去靜音，時間原樣對回去。
    """

    voiced: Tuple[Span, ...] = ()

    @cached_property
    def _offsets(self) -> List[float]:
        """有聲段在語音視圖上的位置：第 i 段從 ``_offsets[i]`` 秒到 ``_offsets[i + 1]`` 秒，
        最後一個是語音視圖的長度。"""
        offsets = [0.0]
        for start, end in self.voiced:
            offsets.append(offsets[-1] + (end - start))
        return offsets

    @property
    def junctions(self) -> Tuple[float, ...]:
        """有聲段在語音視圖上的交界（秒）：原本是靜音的地方，切在這裡不會切斷句子。"""
        return tuple(self._offsets[1:-1])

    def to_original(self, seconds: float, *, end: bool = False) -> float:
        """語音視圖上的一個時間還原回原音檔的時間軸；沒有去靜音時原樣傳回。

        ``end`` 是這個時間是不是一段（片段或詞）的結束，只在剛好落在有聲段的交界（前後
        :data:`JUNCTION_TOLERANCE` 秒內）時有差別：開始算後一段，結束算前一段。在交界開始的是
        從後一段才開始說，在交界結束的在前一段就說完了，都不包含中間剪掉的靜音；浮點誤差讓時間
        落在交界的哪一邊，結果都一樣。超出語音視圖的時間（模型給的時間超出音檔，或浮點誤差）
        夾到最後一段的結尾，負的時間夾到第一段的開頭。
        """
        if not self.voiced:
            return seconds
        offsets = self._offsets
        # 落在第幾段：數它前面有幾個交界（交界是 offsets[1] 到 offsets[-2]）
        last = len(self.voiced)
        if end:
            index = bisect_left(offsets, seconds - JUNCTION_TOLERANCE, 1, last) - 1
        else:
            index = bisect_right(offsets, seconds + JUNCTION_TOLERANCE, 1, last) - 1
        start, stop = self.voiced[index]
        if seconds >= offsets[index + 1]:
            # 結束剛好在交界之後一點點，或超出語音視圖：這一段的結尾
            return stop
        if seconds < offsets[index]:
            # 開始剛好在交界之前一點點：這一段的開頭
            return start
        return start + (seconds - offsets[index])

    def restore(self, segments: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        """片段（連同逐字時間）的時間還原回原音檔，回傳新的片段；沒有去靜音時時間不變。

        開始照開始、結束照結束還原（見 :meth:`to_original`）。零長度的一段（片段或詞）剛好落在
        交界時，開始算後一段、結束算前一段會顛倒，這時結束跟著開始。沒有時間的欄位（例如 Gemini
        沒寫結束的片段）維持沒有。
        """
        restored: List[Dict[str, Any]] = []
        for segment in segments:
            new = dict(segment)
            start, end = self._restored_interval(segment.get("start", 0.0), segment.get("end"))
            new["start"] = start
            if segment.get("end") is not None:
                new["end"] = end
            if segment.get("words"):
                new["words"] = [self._restored_word(word) for word in segment["words"]]
            restored.append(new)
        return restored

    def in_original_order(self, segments: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        """轉錄結果的片段放回原音檔的時間軸，回傳新的片段：去靜音過的還原時間（:meth:`restore`），
        再依開始時間排好、重編序號。分段轉錄合併之後、批次的結果回來之後都經過這裡。

        還原之後才排序：還原後開始時間相同的片段照傳進來的先後。沒有去靜音時時間不變。
        """
        placed = self.restore(segments) if self.voiced else [dict(s) for s in segments]
        placed.sort(key=lambda segment: segment.get("start", 0.0))
        for seq, segment in enumerate(placed):
            segment["seq"] = seq
        return placed

    def _restored_word(self, word: Mapping[str, Any]) -> Dict[str, Any]:
        start, end = self._restored_interval(word.get("start"), word.get("end"))
        return {**word, "start": start, "end": end}

    def _restored_interval(self, start: Optional[float],
                           end: Optional[float]) -> Tuple[Optional[float], Optional[float]]:
        if start is None or end is None:
            return (None if start is None else self.to_original(start),
                    None if end is None else self.to_original(end, end=True))
        restored_start = self.to_original(start)
        restored_end = self.to_original(end, end=True)
        if start <= end and restored_end < restored_start:
            restored_end = restored_start
        return restored_start, restored_end

    def cut_silences(self, duration: float) -> Tuple[Span, ...]:
        """去靜音剪掉的靜音（原音檔的時間軸）：有聲段以外、到原音檔的 ``duration`` 秒為止的地方；沒有
        剪靜音時是空的。

        批次只存下時間對照，檢查掉尾時用它（:mod:`app.transcription.tail_loss`）。和
        :attr:`SpeechView.silences` 不同：語音佔比不低於門檻、沒有剪靜音的音檔，這裡沒有靜音，片尾的
        靜音也當成聲音。"""
        return _silences_around(self.voiced, duration) if self.voiced else ()

    def serialized(self) -> List[Dict[str, float]]:
        """存進資料庫的形式（可以直接寫成 JSON）：有聲段在原音檔上的起訖，沒有去靜音時是空的。

        和 vad_artifacts/ 的 segments.json、改版前批次存的去靜音區間同一個形狀，升級前送出的批次
        也用 :meth:`from_serialized` 讀回來。
        """
        return [{"start": start, "end": end} for start, end in self.voiced]

    @classmethod
    def from_serialized(cls, stored: Optional[Sequence[Mapping[str, float]]]) -> SpeechTimeline:
        """:meth:`serialized` 存下來的形式讀回時間對照；空的或 None（改版前沒有去靜音的檔案）是
        沒有去靜音，時間原樣對回去。"""
        return cls(tuple((float(span["start"]), float(span["end"])) for span in stored or ()))


@dataclass(frozen=True)
class SpeechView:
    """語音視圖：實際送進模型的音檔，以及把其中的時間還原回原音檔的對照。

    由 :func:`speech_view` 產生。去靜音之後是只剩語音的音檔；沒有去靜音時就是原音檔本身，
    時間還原是恆等。
    """

    audio: Path
    """要送進模型的音檔。"""
    duration: float
    """:attr:`audio` 的長度（秒）。"""
    timeline: SpeechTimeline = SpeechTimeline()
    """:attr:`audio` 的時間怎麼對回原音檔。"""
    silence_boundaries: Tuple[float, ...] = ()
    """:attr:`audio` 裡的靜音位置（秒），分段轉錄優先切在這裡：去靜音之後是有聲段的交界，不剪
    靜音的模型是原音檔裡每段靜音的正中間；語音佔比不低於門檻時沒有，切點交給分段轉錄另外找。"""
    silences: Tuple[Span, ...] = ()
    """去靜音在原音檔裡找到的靜音（原音檔的時間軸）：有聲段以外的地方，剪不剪靜音都有。檢查掉尾時
    扣掉它們（:mod:`app.transcription.tail_loss`）；找不到有聲段時（轉檔或找有聲段失敗）是空的，整個音檔
    都當成有聲音。"""
    temp_files: Tuple[Path, ...] = ()
    """這裡產生的暫存檔（轉成的 wav、只剩語音的音檔），呼叫端用完要清掉；輸入音檔不在裡面。"""

    @property
    def removed_silence(self) -> bool:
        """送進模型的是剪掉靜音之後的音檔。"""
        return bool(self.timeline.voiced)

    def restore(self, segments: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        """轉錄結果的片段還原回原音檔的時間軸，見 :meth:`SpeechTimeline.restore`。"""
        return self.timeline.restore(segments)

    def serialized(self) -> List[Dict[str, float]]:
        """存進資料庫的形式，見 :meth:`SpeechTimeline.serialized`。只留時間對照：音檔與暫存檔在
        任務結束之後就不在了，讀回來（:meth:`SpeechTimeline.from_serialized`）只用來還原時間。"""
        return self.timeline.serialized()

    def serialized_silences(self) -> List[Dict[str, float]]:
        """:attr:`silences` 存進資料庫的形式（可以直接寫成 JSON），和 :meth:`serialized` 同一個形狀；
        讀回用 :func:`silences_from_serialized`。批次送出時存下，結果回來時檢查掉尾用。"""
        return [{"start": start, "end": end} for start, end in self.silences]


def silences_from_serialized(stored: Sequence[Mapping[str, float]]) -> Tuple[Span, ...]:
    """:meth:`SpeechView.serialized_silences` 存下來的形式讀回靜音（原音檔的時間軸）。"""
    return tuple((float(span["start"]), float(span["end"])) for span in stored)


def _silences_around(voiced: Sequence[Span], duration: float) -> Tuple[Span, ...]:
    """有聲段以外的地方（原音檔的時間軸）：第一個有聲段之前、兩個有聲段之間、最後一個有聲段之後到
    ``duration`` 秒為止；沒有長度的空隙不算。``voiced`` 依時間排列、互不重疊。"""
    edges = [0.0] + [t for span in voiced for t in span] + [duration]
    gaps = zip(edges[0::2], edges[1::2], strict=True)
    return tuple((start, end) for start, end in gaps if end > start)


def worth_removing(speech_ratio: float) -> bool:
    """語音佔比低於門檻（``VAD_SPEECH_RATIO_SKIP_THRESHOLD``，預設 90%）才值得剪掉靜音：幾乎全是
    語音的音檔剪不到什麼。"""
    return speech_ratio < get_settings().vad_speech_ratio_skip_threshold


def speech_view(
    audio: Path,
    duration: float,
    *,
    remove_silence: bool,
    temp_dir: Path,
    task_id: str,
    original_filename: str,
) -> SpeechView:
    """去靜音只有這個入口：這段音檔的語音視圖。剪不剪見模組說明。

    ``duration`` 是 ``audio`` 的長度（秒），沒剪靜音時就是語音視圖的長度；``remove_silence``
    是模型能力的「轉錄前要不要剪掉靜音」。產生的暫存檔放在 ``temp_dir``，列在語音視圖的
    ``temp_files``，剪不剪都由呼叫端清掉。``task_id`` 與 ``original_filename`` 只用來替
    vad_artifacts/ 底下的資料夾命名（見 :func:`persist_speech_extraction`）。

    轉檔、讀檔或找有聲段失敗時，送原音檔。
    """
    # 參數 remove_silence 是模型能力，蓋住了同名的函式，所以經模組呼叫
    found = preprocess.remove_silence(audio, temp_dir, write_speech_only=remove_silence)
    unchanged = SpeechView(audio=audio, duration=duration, temp_files=tuple(found.cleanup_files))
    if not found.success:
        return unchanged
    voiced = tuple((segment["start"], segment["end"]) for segment in found.segments)
    use_speech_only = worth_removing(found.speech_ratio)
    # 不論剪不剪、送哪個音檔，找到的靜音都記下，檢查掉尾時扣掉
    unchanged = replace(unchanged, silences=_silences_around(voiced, duration))

    if not remove_silence:
        # 不剪靜音的模型：送原音檔。語音佔比不低於門檻時切點交給 Silero，和剪靜音的模型相同；
        # 低於門檻時，兩個有聲段中間那段靜音的正中間當切點
        if not use_speech_only:
            logger.info(f"不剪靜音的模型：語音佔比 {found.speech_ratio:.1%}，不低於門檻，"
                        f"送原音檔，切點交給 Silero")
            return unchanged
        midpoints = tuple((end + start) / 2
                          for (_, end), (start, _) in zip(voiced, voiced[1:], strict=False))
        logger.info(f"不剪靜音的模型：語音佔比 {found.speech_ratio:.1%}，送原音檔，"
                    f"{len(midpoints)} 段靜音的正中間當切點")
        return replace(unchanged, silence_boundaries=midpoints)

    if found.speech_only_path is not None:
        persist_speech_extraction(
            task_id=task_id,
            original_filename=original_filename,
            speech_only_path=found.speech_only_path,
            segments=found.segments,
            speech_ratio=found.speech_ratio,
            speech_duration=found.speech_duration,
            total_duration=duration,
            used_for_transcription=use_speech_only,
        )
    if not use_speech_only or found.speech_only_path is None:
        logger.info(f"去靜音：語音佔比 {found.speech_ratio:.1%}，不低於門檻，送原音檔")
        return unchanged

    timeline = SpeechTimeline(voiced)
    logger.info(f"去靜音：語音佔比 {found.speech_ratio:.1%}，送只剩語音的音檔"
                f"（{found.speech_duration:.1f} 秒／{duration:.1f} 秒）")
    return replace(unchanged, audio=found.speech_only_path, duration=found.speech_duration,
                   timeline=timeline, silence_boundaries=timeline.junctions)
