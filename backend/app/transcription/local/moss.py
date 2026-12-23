"""MOSS-Transcribe-Diarize：單次推論同時產生說話者、時間戳與文字。

輸出格式為 ``[起秒][S01]文字[迄秒]`` 連續序列；這裡轉成與 VibeVoice 相同的
``{Start, End, Speaker, Content}`` 片段，下游的 Qwen3-ASR／對齊器流程共用。

模型程式碼來自固定 commit 的 ``moss-transcribe-diarize`` 套件（不走
``trust_remote_code``），權重固定 HF revision（``weights.REPO_REVISIONS``）。
torch / transformers 一律延遲匯入：只有主機 GPU worker 與免安裝模式的執行緒池會用到。

MOSS 轉長音檔時可能約輸出 16k token 就自己停下（#94）。:func:`transcribe` 用完生成預算或輸出結尾
不完整時回報擔保轉錄到哪一秒（:func:`covered_until`）；自己停下時輸出是完整的，由分段轉錄看最後一個
片段之後還有沒有聲音，決定要不要接續。MOSS 在長段無聲處可能輸出一長串只有說話者標籤的段（#325）：
這些段丟掉，擔保點照樣算到它們的結束。

Windows：torch 沒有 Flash SDPA，memory-efficient kernel 又不接受 ``enable_gqa``，
transformers 5.x 在無遮罩時送 GQA → 退回 math kernel，prefill 顯存 O(L²)
（37.6 分鐘音檔要配置 53 GiB）。因此註冊 ``sdpa_win`` 注意力實作繞過（lab E7）。

顯存：KV cache 每生成一個 token 就用 ``torch.cat`` 變長，PyTorch 的配置器留下一堆空著、卻接不了更長
張量的區段；Windows 的驅動在顯卡記憶體滿了之後改給共用記憶體，配置器不會失敗，也就不會自己釋放，
生成慢好幾倍（#326）。生成中定期把閒置的顯存還給驅動（:class:`_IdleVramRelease`）。

說話者機率（GLOSSARY）：MOSS 寫說話者標籤的每一位數字之前，都先算出每個數字的機率，原本只取最高的那個。生成時
順便記下（:class:`SpeakerTagReader`，logits 不改，輸出一字不變），每個片段附上它的說話者標籤寫下時各說話者編號的
機率（``SpeakerProbs``），校正頁照它標出說話者不確定的片段。
"""

from __future__ import annotations

import copy
import re
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from app.core.config import get_settings
from app.transcription.local import packages
from app.transcription.local.device import Device
from app.transcription.local.weights import (
    MOSS_MODEL_ID,
    load_pretrained,
    notice_if_missing,
    require_package,
)
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

ATTN_IMPLEMENTATION = "sdpa_win"
SAMPLE_RATE = 16000
MAX_LENGTH = 131072                # 模型上下文上限（prompt + 生成）
AUDIO_TOKENS_PER_SECOND = 12.5     # Whisper 50 Hz → 編碼器 stride 2 → 4 倍時間合併
# 生成預算：實測中文對話約 6、日文 ASMR 約 5 token/秒；多人快速對答的立法院質詢 1,815.6 秒生成了 23,132
# token（每秒約 12.7），原本的 12 不夠、用完預算掉了結尾（#326）。只是上限：KV cache 隨實際生成的量長大，
# 放寬不會多佔顯存，只有模型重複個不停時會多跑一段才停
OUTPUT_TOKENS_PER_SECOND = 16
MARKER_TOKENS_PER_SECOND = 2.0     # 每 2 秒一個時間標記，最多 4 位數
_EXPECTED_OUTPUT_TOKENS_PER_SECOND = 8.0  # 決定單次長度時保留的生成空間（實測 5–6）
# 每秒音訊在一次推論中佔用的 token（prompt＋預留生成）；上下文與顯存估算共用
_PASS_TOKENS_PER_SECOND = (AUDIO_TOKENS_PER_SECOND + MARKER_TOKENS_PER_SECOND
                           + _EXPECTED_OUTPUT_TOKENS_PER_SECOND)

# 單次可處理長度的顯存估算（lab E7 實測兩點線性擬合：37.6 分 6.53 GiB、51.8 分 8.05 GiB）
_WEIGHTS_GIB = 1.67
_GIB_PER_K_TOKENS = 0.111
_VRAM_HEADROOM_GIB = 2.5           # 桌面與其他程式佔用、配置器碎片
_MIN_VRAM_SINGLE_PASS_SECONDS = 300.0  # 實測 275 秒峰值 2.32 GiB，4 GB 卡即可容納

COVERED_TAIL_SEGMENTS = 5
"""擔保點取最後這麼多段裡最晚的結束：說話者重疊時，最後一段不一定最晚結束。"""

_NUM = r"\d+(?:\.\d+)?"
# 生成被截斷時，輸出可能停在下一段開頭的半途（例如「[4.5」「[4.50][S0」）：結束時間戳後面接著這種
# 殘缺的開頭、再來就是輸出結尾，照樣是一段的結束（#94）。不然完整的最後一段會被丟掉，或下一段的
# 起點被當成結束時間，真正的結束時間戳被併進文字
_PARTIAL_START = r"\[\d*(?:\.\d*)?(?:\](?:\[(?:S\d*)?)?)?\Z"
_PARTIAL_TIME = r"\[\d*(?:\.\d*)?\Z"
# 結束時間戳後面必須緊接下一段的「[起][Sxx]」、輸出結尾，或被截斷的下一段開頭，文字裡的 [3]、[2024]
# 才不會被誤認
_SEGMENT_RE = re.compile(
    rf"\[({_NUM})\]\[S(\d+)\](.*?)\[({_NUM})\]"
    rf"(?=\s*(?:\[{_NUM}\]\[S\d+\]|\Z|{_PARTIAL_START}))", re.S)
# 沒有說話者標籤的輸出（上游 issue #40、#61，#134）只剩時間戳可以切段。MOSS 的時間戳都帶兩位
# 小數（例如 [0.48]、[2.00]），文字裡的 [3]、[2024] 是整數，不會被當成時間戳
_TIME = r"\d+\.\d+"
_UNTAGGED_SEGMENT_RE = re.compile(
    rf"\[({_TIME})\](.*?)\[({_TIME})\](?=\s*(?:\[{_TIME}\]|\Z|{_PARTIAL_TIME}))", re.S)
# 帶標籤的段落裡夾著「[迄][起]」：後面沒有標籤的段落被併進了前一段
_UNTAGGED_BOUNDARY_RE = re.compile(rf"\[({_TIME})\]\s*\[({_TIME})\]")
# 說話者標籤不是說出來的話，不留在文字裡。MOSS 在長段無聲處可能重複標籤、不寫文字（#325）：
# 「[145.80][S01][S01][146.30]」的第二個標籤落在文字的位置
_SPEAKER_TAG_RE = re.compile(r"\[S\d+\]")
# 進度回報只看段落開頭（後面接說話者標籤）的時間戳
_SEGMENT_START_RE = re.compile(rf"\[({_NUM})\]\[S\d+\]")
# 輸出裡的每一個說話者標籤，連同文字裡夾著的：和生成時讀到的說話者標籤（SpeakerTagReader）一個對一個
_SPEAKER_NUMBER_RE = re.compile(r"\[S(\d+)\]")
_DIGITS = "0123456789"

_attention_registered = False


# ─── Windows 注意力 ──────────────────────────────────────────────────────

def _repeat_kv(x, n_rep: int):
    b, h, s, d = x.shape
    return x[:, :, None, :, :].expand(b, h, n_rep, s, d).reshape(b, h * n_rep, s, d)


def sdpa_win_attention(module, query, key, value, attention_mask,
                       dropout=0.0, scaling=None, is_causal=None, **kwargs):
    """與 transformers 的 sdpa 介面相同，但避開 GQA 退回 math kernel 的路徑。

    * prefill（q_len>1）：KV 展開成與 query 相同頭數 → memory-efficient kernel
      （L=45000 多約 0.5 GiB，預設路徑會 OOM）
    * decode（q_len==1）：批次矩陣乘法、不複製 KV cache（L=45000 每層 0.63 ms，
      預設 GQA 路徑 5.6 ms）
    """
    import torch
    import torch.nn.functional as F

    groups = int(getattr(module, "num_key_value_groups", 1) or 1)
    if is_causal is None:
        is_causal = getattr(module, "is_causal", True)
    b, h, q_len, d = query.shape

    # 遮罩須能沿 group 維度廣播：單一 query、長度與 KV 相同的 (b, 1, 1, L)；其他形狀走 SDPA
    mask_ok = attention_mask is None or (
        attention_mask.dim() == 4 and attention_mask.shape[1] == 1
        and attention_mask.shape[-2] == 1 and attention_mask.shape[-1] == key.shape[-2])
    if groups > 1 and q_len == 1 and mask_ok:
        # query 頭的排列是 kv*groups+g（與 repeat_kv 一致），reshape 後逐組對應 KV 頭
        q = query.reshape(b, key.shape[1], groups, d)
        scores = torch.matmul(q, key.transpose(-1, -2)).float()
        scores = scores * (scaling if scaling is not None else d ** -0.5)
        if attention_mask is not None:  # (b, 1, 1, L)，沿 group 維度廣播
            if attention_mask.dtype == torch.bool:
                scores = scores.masked_fill(~attention_mask, float("-inf"))
            else:
                scores = scores + attention_mask.float()
        probs = torch.softmax(scores, dim=-1).to(value.dtype)
        out = torch.matmul(probs, value).reshape(b, h, 1, d)
    else:
        if groups > 1:
            key = _repeat_kv(key, groups)
            value = _repeat_kv(value, groups)
        causal = bool(q_len > 1 and attention_mask is None and is_causal)
        out = F.scaled_dot_product_attention(
            query, key, value, attn_mask=attention_mask, dropout_p=dropout, scale=scaling,
            is_causal=causal)
    return out.transpose(1, 2).contiguous(), None


def _register_attention() -> None:
    global _attention_registered
    if _attention_registered:
        return
    from transformers import AttentionInterface, AttentionMaskInterface
    from transformers.masking_utils import sdpa_mask

    AttentionInterface.register(ATTN_IMPLEMENTATION, sdpa_win_attention)
    # 遮罩沿用 sdpa 的實作：無 padding 時回傳 None，不會實體化 L×L 遮罩
    AttentionMaskInterface.register(ATTN_IMPLEMENTATION, sdpa_mask)
    _attention_registered = True


# ─── 長度預算 ────────────────────────────────────────────────────────────

def max_new_tokens_for(duration_seconds: float) -> int:
    """模型預設 5120 只夠短檔；依長度放寬（下限 2048）。上下文剩餘空間由
    generation_budget 依實際 prompt 長度再收斂。"""
    duration = max(float(duration_seconds), 0.0)
    return int(max(2048, duration * OUTPUT_TOKENS_PER_SECOND + 1024))


def generation_budget(prompt_len: int, duration_seconds: float) -> int:
    """本次 generate 的 max_new_tokens：長度預算與上下文剩餘空間取小。

    剩餘空間連一段像樣的輸出都放不下時直接報錯，而不是生成到一半被截斷
    （只會在停用切段又送入超長音檔時發生）。
    """
    room = MAX_LENGTH - int(prompt_len)
    if room < 1024:
        raise ValueError(
            f"音檔過長（{duration_seconds / 60:.0f} 分鐘），超過 MOSS 單次可處理的上下文；"
            "請勿將 local_moss_single_pass_max_seconds 設為 0")
    return min(max_new_tokens_for(duration_seconds), room)


def _total_vram_gib(device: Device) -> Optional[float]:
    try:
        import torch
        if torch.cuda.is_available():
            return float(torch.cuda.get_device_properties(device.name).total_memory) / 2**30
    except Exception:
        pass
    return None


def single_pass_limit_seconds() -> float:
    """不查顯卡的單次長度上限（秒）：設定值（使用者給多少就用多少）與上下文上限
    （prompt 加預留的生成空間不超過 131072 token，約 96 分）取小；0＝停用切段。

    列模型能力時用這個：API 行程（Docker 模式的 API 容器沒有顯卡）不 import torch。
    """
    cap = float(get_settings().local_moss_single_pass_max_seconds)
    if cap <= 0:
        return 0.0  # 與 long_audio_split_threshold_seconds 相同：0＝停用切段（使用者自負風險）
    return min(cap, (MAX_LENGTH - 1024) / _PASS_TOKENS_PER_SECOND)


def max_single_pass_seconds(device: Device) -> float:
    """MOSS 在 ``device`` 這張顯卡上單次推論能處理的最長音檔（秒）；更長的檔分段轉錄。

    依這張顯卡的容量算（:func:`single_pass_seconds_for_vram`）。會 import torch，只在真的要
    轉錄的行程呼叫。

    不是顯卡時報錯：查不到顯卡記憶體時不收斂、拿到設定的上限（約 70 分鐘），CPU 一次放不下，單次長度要另外定。
    """
    if not device.is_gpu:
        raise ValueError(f"{device.name} 不是顯卡，單次長度不能照顯卡記憶體算")
    return single_pass_seconds_for_vram(_total_vram_gib(device))


def single_pass_seconds_for_vram(total_gib: Optional[float]) -> float:
    """顯卡記憶體共 ``total_gib`` GiB 時，MOSS 單次推論能處理的最長音檔（秒）。

    :func:`single_pass_limit_seconds` 再依顯卡容量收斂（16 GB 約 79 分、12 GB 約 52 分、
    8 GB 約 26 分；估算值至少 300 秒——實測 275 秒峰值 2.32 GiB，4 GB 卡即可容納）。
    查不到容量（None）時不收斂。
    """
    limit = single_pass_limit_seconds()
    if limit <= 0:
        return limit
    if total_gib is not None:
        usable_k_tokens = (total_gib - _VRAM_HEADROOM_GIB - _WEIGHTS_GIB) / _GIB_PER_K_TOKENS
        by_vram = usable_k_tokens * 1000 / _PASS_TOKENS_PER_SECOND
        limit = min(limit, max(_MIN_VRAM_SINGLE_PASS_SECONDS, by_vram))
    return limit


# ─── 輸出解析 ────────────────────────────────────────────────────────────

def parse_output(text: str) -> List[dict]:
    """``[起][Sxx]文字[迄]`` → ``[{Start, End, Speaker, Content}]``。

    說話者 S01 → 0、S02 → 1（與 VibeVoice 的編號一致）。文字裡的說話者標籤去掉；沒有文字（空白、
    或只有說話者標籤，例如 MOSS 在長段無聲處輸出的「[起][S01][S01][迄]」，#325）與迄 < 起的片段丟棄。
    沒有說話者標籤的段落沿用前一段的說話者，前面沒有時當成第一位（#134）。生成被截斷時，沒有結束
    時間戳的最後一段丟棄，它前面完整的段照樣保留（#94）。
    """
    return _parse(text).segments


def incomplete_tail(text: str) -> bool:
    """輸出在最後一個完整的段之後還有東西，例如被截斷、沒有結束時間戳的一段或半個時間戳：生成在
    一段的半途停下了。正常結束的輸出停在一段的結束時間戳。"""
    text = text or ""
    return bool(text[_parse(text).consumed:].strip())


@dataclass(frozen=True)
class _Parsed:
    """解析一份輸出的結果。"""

    segments: List[dict]
    """有文字的片段（:func:`parse_output`）。"""
    pieces: List[dict]
    """每個完整、迄不早於起的段，依輸出的順序，和 ``segments`` 同一個形狀；連同沒有文字、被丟掉的段
    （``Content`` 是空的）。看 MOSS 轉到了哪裡用（:func:`covered_until`）。"""
    consumed: int
    """最後一個完整的段在輸出裡結束的位置；一段都沒有時是 0。"""


def _parse(text: str, tags: Optional[Sequence["SpeakerTag"]] = None) -> _Parsed:
    """解析輸出，見 :func:`parse_output`。

    ``tags`` 是生成時讀到的說話者標籤（:class:`SpeakerTagReader`），給了時每一段多一個 ``SpeakerProbs``：
    {說話者編號: 機率}（編號和 ``Speaker`` 同一套，S01 是 0），是這一段的說話者標籤寫下時模型給各編號的機率。
    沒有自己的說話者標籤、沿用前一段說話者的段（#134），以及輸出和生成時讀到的對不上時，是 None。
    """
    text = text or ""
    probs_at = None if tags is None else _probs_by_tag_position(text, tags)
    # 第一個說話者標籤之前（整份都沒有標籤時就是全部）沒有說話者可以沿用，當成第一位
    first_tag = _SEGMENT_START_RE.search(text)
    head = text[:first_tag.start()] if first_tag else text
    matches = list(_UNTAGGED_SEGMENT_RE.finditer(head))
    pieces: List[Tuple[float, int, str, float, Optional[Dict[int, float]]]] = [
        (float(m[1]), 0, m[2], float(m[3]), None) for m in matches]
    untagged = len(pieces)
    consumed = matches[-1].end() if matches else 0
    if first_tag:
        for m in _SEGMENT_RE.finditer(text, first_tag.start()):
            split = _split_untagged(float(m[1]), m[3], float(m[4]))
            untagged += len(split) - 1
            # 說話者標籤「[Sxx]」從數字前兩個字開始；拆出來的、沒有標籤的段沒有自己的說話者機率
            probs = probs_at.get(m.start(2) - 2) if probs_at else None
            pieces.extend((start, max(int(m[2]) - 1, 0), body, end, probs if i == 0 else None)
                          for i, (start, body, end) in enumerate(split))
            consumed = m.end()
    if untagged:
        logger.warning(f"MOSS 輸出有 {untagged} 段沒有說話者標籤，沿用前一位說話者")
    timed = [piece for piece in pieces if piece[3] >= piece[0]]
    _log_speaker_tags_in_text([body for _, _, body, _, _ in timed])
    shaped = [{"Start": start, "End": end, "Speaker": speaker, "Content": _without_speaker_tags(body),
               **({} if tags is None else {"SpeakerProbs": probs})}
              for start, speaker, body, end, probs in timed]
    return _Parsed([piece for piece in shaped if piece["Content"]], shaped, consumed)


def _probs_by_tag_position(text: str, tags: Sequence["SpeakerTag"]) -> Dict[int, Optional[Dict[int, float]]]:
    """{說話者標籤在輸出裡的位置: 那個標籤的各說話者編號的機率（:func:`_speaker_probs`）}。

    生成時讀到的說話者標籤和輸出文字裡的照順序一個對一個：兩邊看的是同一串 token。個數或編號對不上時寫進 log、
    一個都不給，任務照樣完成：機率給錯片段，比沒有機率更糟。
    """
    found = list(_SPEAKER_NUMBER_RE.finditer(text))
    if len(found) != len(tags) or any(int(m[1]) != tag.number for m, tag in zip(found, tags, strict=True)):
        logger.warning(f"生成時讀到的說話者標籤（{len(tags)} 個）和輸出裡的（{len(found)} 個）對不上，"
                       "這次的片段沒有說話者機率")
        return {}
    return {m.start(): _speaker_probs(tag) for m, tag in zip(found, tags, strict=True)}


def _speaker_probs(tag: "SpeakerTag") -> Optional[Dict[int, float]]:
    """一個說話者標籤的機率換成片段的說話者編號（S01 → 0，和 ``Speaker`` 相同）；沒有記到機率時是 None。"""
    if not tag.probabilities:
        return None
    probs: Dict[int, float] = {}
    for number, probability in tag.probabilities.items():
        speaker = max(number - 1, 0)
        probs[speaker] = probs.get(speaker, 0.0) + probability
    return probs


def _without_speaker_tags(body: str) -> str:
    return _SPEAKER_TAG_RE.sub("", body).strip()


def _log_speaker_tags_in_text(bodies: Sequence[str]) -> None:
    """文字裡有說話者標籤的段寫進 log：只有標籤、整段丟掉的有幾段，去掉標籤之後還有文字的有幾段。"""
    tagged = [body for body in bodies if _SPEAKER_TAG_RE.search(body)]
    labels_only = sum(1 for body in tagged if not _without_speaker_tags(body))
    if labels_only:
        logger.warning(f"MOSS 輸出有 {labels_only} 段只有說話者標籤、沒有文字，丟掉")
    if len(tagged) > labels_only:
        logger.warning(f"MOSS 輸出有 {len(tagged) - labels_only} 段的文字裡夾著說話者標籤，去掉標籤")


def is_truncated(*, incomplete: bool, generated_tokens: int, max_new_tokens: int) -> bool:
    """輸出被截斷：用完生成預算，或輸出結尾不完整（:func:`incomplete_tail`）。和 :func:`covered_until`
    看的提早停止跡象相同；最後一段沒有文字（#325）不算截斷。"""
    return incomplete or generated_tokens >= max_new_tokens


def covered_until(pieces: Sequence[Mapping[str, Any]], *, incomplete: bool,
                  generated_tokens: int, max_new_tokens: int) -> Optional[float]:
    """MOSS 可能提早停止輸出、或最後一段沒有文字時，擔保轉錄到這段音檔的哪一秒；都不是時是 None
    （#94、#325）。

    ``pieces`` 是解析出的每一段，依輸出的順序，連同沒有文字、被丟掉的段（``Content`` 是空的，見
    :class:`_Parsed`）；``incomplete`` 是輸出結尾不完整（:func:`incomplete_tail`），``generated_tokens``
    是生成了幾個 token、``max_new_tokens`` 是這次的預算。提早停止的跡象有兩個：用完預算、輸出結尾不完整，
    都表示輸出被截斷。擔保點是最後 :data:`COVERED_TAIL_SEGMENTS` 段裡最晚的結束，沒有文字的段也算：MOSS
    照樣轉到了那裡；一段都沒有時是 0。之後到底還有沒有沒轉到的語音，由分段轉錄看語音視圖決定，這裡不知道。

    生成到約 16k token 不算跡象：#94 實測日文 ASMR 與中文對話 4 次都停在 16,341～16,354 token，但朗讀的
    《坊っちゃん》1～3 章（61 分鐘）生成到 22,654 token 才轉到檔尾（#317 的 GPU 實驗），拿它當跡象會
    誤報。MOSS 自己停下時輸出是完整的，停在最後一個片段的結束，分段轉錄沒有回報時也從那裡看之後還有
    沒有聲音，結果相同。

    最後一段沒有文字時，沒有跡象也回報擔保點：MOSS 在長段無聲處可能輸出一長串只有說話者標籤的段，再在
    約 16k token 自己停下（#325）。這些段丟掉之後，最後一個片段停在那一串之前，分段轉錄會以為 MOSS 停在
    那裡，從那一串之前、甚至從這一段的開頭接續或回報掉尾。
    """
    signs = []
    if generated_tokens >= max_new_tokens:
        signs.append(f"用完 max_new_tokens={max_new_tokens}")
    if incomplete:
        signs.append("輸出結尾不完整")
    textless_tail = bool(pieces) and not pieces[-1]["Content"]
    if not signs and not textless_tail:
        return None
    covered = max((float(s["End"]) for s in pieces[-COVERED_TAIL_SEGMENTS:]), default=0.0)
    if signs:
        logger.warning(f"MOSS 可能提早停止（{'、'.join(signs)}），擔保轉錄到 {covered:.2f} 秒")
    else:
        logger.info(f"MOSS 輸出的最後一段沒有文字，擔保轉錄到 {covered:.2f} 秒")
    return covered


def _split_untagged(start: float, body: str, end: float) -> List[Tuple[float, str, float]]:
    """把併進這一段的、沒有說話者標籤的段落拆出來：``A[迄][起]B`` → ``A``、``B``。"""
    pieces = []
    last = 0
    for boundary in _UNTAGGED_BOUNDARY_RE.finditer(body):
        pieces.append((start, body[last:boundary.start()], float(boundary[1])))
        start, last = float(boundary[2]), boundary.end()
    pieces.append((start, body[last:], end))
    return pieces


def latest_segment_start(text: str) -> Optional[float]:
    """文字中最後一個段落開頭（後面接說話者標籤）的時間戳；文字內的 [2024] 等不算。"""
    starts = _SEGMENT_START_RE.findall(text or "")
    return float(starts[-1]) if starts else None


def _make_progress_streamer(tokenizer, duration: float, status_callback: Callable[[str], None],
                            every: int = 256):
    """生成過程中從最近的段落時間戳回報進度（每整分鐘最多一次）。"""
    from transformers.generation.streamers import BaseStreamer

    total_minutes = max(int(round(duration / 60)), 1)

    class _ProgressStreamer(BaseStreamer):
        def __init__(self):
            self._seen_prompt = False
            self._tail: deque = deque(maxlen=64)
            self._count = 0
            self._last_minute = -1

        def put(self, value):
            if not self._seen_prompt:  # 第一次是整段 prompt
                self._seen_prompt = True
                return
            ids = value.reshape(-1).tolist() if hasattr(value, "reshape") else list(value)
            self._tail.extend(ids)
            self._count += len(ids)
            if self._count % every >= len(ids):
                return
            start = latest_segment_start(
                tokenizer.decode(list(self._tail), skip_special_tokens=True))
            if start is None:
                return
            minute = int(start // 60)
            if minute != self._last_minute:
                self._last_minute = minute
                status_callback(f"本機模型：MOSS 轉錄中 {minute}/{total_minutes} 分鐘...")

        def end(self):
            return None

    return _ProgressStreamer()


# ─── 說話者機率 ──────────────────────────────────────────────────────────

SPEAKER_PROBABILITY_FLOOR = 0.001
"""其他說話者編號的機率低於這個值就不記：片段上只留得到寫下的編號，以及模型真的考慮過的其他編號。"""


@dataclass(frozen=True)
class SpeakerTag:
    """輸出裡一個說話者標籤（例如 ``[S01]``）寫下時，模型給各說話者編號的機率。"""

    number: int
    """寫下的編號：``[S01]`` 是 1。"""
    probabilities: Dict[int, float]
    """{編號: 機率}：寫下的編號，以及只差最後一位數字、機率不低於 :data:`SPEAKER_PROBABILITY_FLOOR` 的編號。
    寫下的編號的機率是每一位數字的機率相乘；其他編號用同樣的前幾位、換最後一位數字（第一位就不同的編號，例如
    寫 S01 時的 S1x，只知道合計，不記）。沒有記到機率時（例如生成中途才開始讀）是空的。"""


class SpeakerTagReader:
    """從生成的 token 依序讀出說話者標籤，以及寫每一位數字時各數字的機率（:class:`SpeakerTag`）。

    MOSS 的 tokenizer（Qwen3）把數字一位切成一個 token，說話者標籤 ``][S01]`` 是 ``][``、``S``、``0``、``1``、
    ``]``。到目前為止的文字結尾是 ``[S`` 時，接下來的數字 token 都是說話者編號的一位，直到 ``]`` 開頭的 token
    （後面可能黏著文字）；中間出現別的 token 就不是說話者標籤。和解析輸出時找說話者標籤（``[S`` 加數字加 ``]``）
    看的是同一串 token，讀到的說話者標籤和輸出文字裡的照順序一個對一個（:func:`_probs_by_tag_position`）。

    每生成一個 token 呼叫一次 :meth:`push`；:attr:`wants_probabilities` 為真時，下一個 token 可能是編號的一位
    數字，那一步的 0 到 9 的機率交給 :meth:`record`。不碰 torch，可以直接測試。
    """

    def __init__(self) -> None:
        self.tags: List[SpeakerTag] = []
        """讀完的說話者標籤，依輸出的順序。"""
        self._tail = ""
        self._digits: Optional[str] = None
        self._steps: List[Tuple[float, ...]] = []

    @property
    def wants_probabilities(self) -> bool:
        """下一個 token 可能是說話者編號的一位數字（或結束標記的 ``]``）。"""
        return self._digits is not None

    def record(self, digit_probabilities: Sequence[float]) -> None:
        """下一個 token 是 0 到 9 的機率，依序 10 個。"""
        if self._digits is not None:
            self._steps.append(tuple(float(p) for p in digit_probabilities))

    def push(self, text: str) -> None:
        """生成了一個 token，``text`` 是它解碼出的文字。"""
        if self._digits is not None:
            if len(text) == 1 and text in _DIGITS:
                self._digits += text
                self._tail = text
                return
            if self._digits and text.startswith("]"):
                self.tags.append(self._read(self._digits, self._steps))
            self._digits = None
            self._steps = []
        self._tail = (self._tail + text)[-2:]
        if self._tail == "[S":
            self._digits = ""

    @staticmethod
    def _read(digits: str, steps: Sequence[Sequence[float]]) -> SpeakerTag:
        number = int(digits)
        if len(steps) < len(digits):
            return SpeakerTag(number, {})
        prefix = 1.0
        for digit, step in zip(digits[:-1], steps[:len(digits) - 1], strict=True):
            prefix *= step[int(digit)]
        last = steps[len(digits) - 1]
        probabilities = {number: prefix * last[int(digits[-1])]}
        for digit in range(10):
            other = int(digits[:-1] + str(digit))
            probability = prefix * last[digit]
            if other not in probabilities and other > 0 and probability >= SPEAKER_PROBABILITY_FLOOR:
                probabilities[other] = probability
        return SpeakerTag(number, probabilities)


class _SpeakerTagRecorder:
    """把 generate 每一步看到的 token 交給 :class:`SpeakerTagReader`：記住看過幾個 token，每次只讀新生成的；
    token 解碼出的文字記在快取裡，同一個 token 只解碼一次。不碰 torch（logits 的部分在 :func:`_make_speaker_probabilities`）。

    說話者機率是附帶的：記的時候出錯，寫進 log、這次不再記（:meth:`finish` 回 None，片段不附說話者機率），轉錄照常。
    """

    def __init__(self, tokenizer) -> None:
        self.reader = SpeakerTagReader()
        self.digit_ids = [int(tokenizer.convert_tokens_to_ids(d)) for d in _DIGITS]
        self._tokenizer = tokenizer
        self._texts: Dict[int, str] = {}
        self._seen: Optional[int] = None
        self._failed = False

    def step(self, length: int, tail: Callable[[int], Sequence[int]],
             digit_probabilities: Callable[[], Sequence[float]]) -> None:
        """generate 的一步，到目前為止共 ``length`` 個 token（提示詞加生成的），``tail(i)`` 給第 i 個以後的 token：
        讀新生成的 token（第一步看到的是提示詞，不讀）；下一個 token 可能是說話者編號的一位數字時，把
        ``digit_probabilities()``（0 到 9 的機率）交給 :class:`SpeakerTagReader`，其他步不算。"""
        if self._failed:
            return
        try:
            self._observe(length, tail)
            if self.reader.wants_probabilities:
                self.reader.record(digit_probabilities())
        except Exception as e:
            self._fail(e)

    def finish(self, length: int, tail: Callable[[int], Sequence[int]]) -> Optional[List[SpeakerTag]]:
        """生成結束：讀最後一個 token（它之後沒有下一步），回傳讀到的說話者標籤；記的時候出錯過時是 None。"""
        if not self._failed:
            try:
                self._observe(length, tail)
            except Exception as e:
                self._fail(e)
        return None if self._failed else self.reader.tags

    def _observe(self, length: int, tail: Callable[[int], Sequence[int]]) -> None:
        """每一步只把新生成的那一個 token 從顯卡搬回來，不搬整串。"""
        if self._seen is None:
            self._seen = length
            return
        if length > self._seen:
            for token_id in tail(self._seen):
                self.reader.push(self._text(int(token_id)))
        self._seen = length

    def _fail(self, error: Exception) -> None:
        self._failed = True
        logger.warning(f"記說話者機率時出錯，這次的片段沒有說話者機率，轉錄照常: {type(error).__name__}: {error}",
                       exc_info=True)

    def _text(self, token_id: int) -> str:
        if token_id not in self._texts:
            self._texts[token_id] = self._tokenizer.decode([token_id], skip_special_tokens=True)
        return self._texts[token_id]


def _make_speaker_probabilities(tokenizer):
    """generate 的 logits processor：logits 原樣傳回（輸出一字不變），只在說話者編號的每一位數字之前，把 0 到 9 的
    機率交給 :class:`SpeakerTagReader`（經 :class:`_SpeakerTagRecorder`）。生成結束之後呼叫它的 ``finish``（最後一個
    token 生成之後沒有下一步），拿到讀到的說話者標籤；記的時候出錯過時是 None。

    每個片段只多算約三次 softmax（每一位數字與結尾各一次），轉錄的時間看不出差別。
    """
    import torch
    from transformers import LogitsProcessor

    class _SpeakerProbabilities(LogitsProcessor):
        def __init__(self) -> None:
            self.recorder = _SpeakerTagRecorder(tokenizer)
            self._digit_ids = torch.tensor(self.recorder.digit_ids)

        def __call__(self, input_ids, scores):
            def digit_probabilities():
                probabilities = torch.softmax(scores[0].float(), dim=-1)
                return probabilities[self._digit_ids.to(probabilities.device)].tolist()

            self.recorder.step(int(input_ids.shape[-1]), lambda start: input_ids[0, start:].tolist(),
                               digit_probabilities)
            return scores

        def finish(self, sequence) -> Optional[List[SpeakerTag]]:
            """``sequence`` 是 generate 輸出的整串 token（一維）。"""
            return self.recorder.finish(int(sequence.shape[-1]), lambda start: sequence[start:].tolist())

    return _SpeakerProbabilities()


# ─── 推論 ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class MossOutput:
    """MOSS 跑一次的結果。"""

    segments: List[dict]
    """解析出的片段（:func:`parse_output`），每一段另有生成時記下的說話者機率 ``SpeakerProbs``（見 :func:`_parse`）；
    記說話者機率時出錯過，就沒有這一欄。"""
    text: str
    """未解析的輸出文字。"""
    covered_until: Optional[float]
    """可能提早停止、或最後一段沒有文字時，擔保轉錄到哪一秒（:func:`covered_until`）；都不是時是 None。"""
    truncated: bool = False
    """輸出被截斷：用完生成預算，或輸出結尾不完整。擔保點之後幾乎一定還有沒轉到的話，分段轉錄不等
    一分鐘的聲音就接續（#326）；最後一段沒有文字（#325）不算。"""


def transcribe(
    wav_path: Path,
    *,
    device: Device,
    stopping_criteria=None,
    status_callback: Optional[Callable[[str], None]] = None,
    loaded: Optional[Callable[[], None]] = None,
) -> MossOutput:
    """在 ``device`` 上對 16 kHz mono wav 跑 MOSS，回傳片段、未解析的輸出文字與擔保轉錄到哪一秒。

    ``device`` 是用的裝置與精度，由呼叫端決定。stopping_criteria 由呼叫端傳入（取消旗標）；被中途停下時
    輸出不完整，呼叫端必須先檢查取消再使用結果。``loaded`` 在模型載入完、讀錄音（``prepare_inputs``）之前呼叫：
    用 CPU 時跑 MOSS 的行程在這時才調低優先順序（#408）。
    """
    import soundfile as sf

    # 匯入不了時寫明是沒裝還是載入失敗（#311）
    require_package(packages.MOSS)
    from moss_transcribe_diarize import (
        MossTranscribeDiarizeForConditionalGeneration,
        MossTranscribeDiarizeProcessor,
    )

    _register_attention()
    duration = float(sf.info(str(wav_path)).duration)
    notice_if_missing(MOSS_MODEL_ID, "MOSS", status_callback)
    processor = load_pretrained(MOSS_MODEL_ID, MossTranscribeDiarizeProcessor.from_pretrained)
    model = None
    try:
        # 照官方 README：dtype="auto" 載入後再轉精度（直接指定 dtype 反而 OOM，上游 issue #20）
        model = load_pretrained(
            MOSS_MODEL_ID,
            lambda path: MossTranscribeDiarizeForConditionalGeneration.from_pretrained(
                path, dtype="auto", attn_implementation=ATTN_IMPLEMENTATION),
        ).to(dtype=device.torch_dtype()).to(device.name).eval()
        if loaded is not None:
            loaded()
        # 推論放在獨立函式裡：返回時輸入特徵、輸出等張量都已離開作用域，
        # 下面才真的釋放得掉（顯卡上把閒置的顯存還給驅動）
        text, generated_tokens, max_new_tokens, tags = _generate(
            model, processor, wav_path, duration, stopping_criteria, status_callback, device)
    finally:
        del model
        device.free_memory()

    parsed = _parse(text, tags)
    incomplete = bool(text[parsed.consumed:].strip())
    return MossOutput(parsed.segments, text, covered_until(
        parsed.pieces, incomplete=incomplete,
        generated_tokens=generated_tokens, max_new_tokens=max_new_tokens),
        truncated=is_truncated(incomplete=incomplete, generated_tokens=generated_tokens,
                               max_new_tokens=max_new_tokens))


RELEASE_EVERY_TOKENS = 256
"""生成中每這麼多個 token 看一次閒置的顯存。"""
RELEASE_IDLE_GIB = 1.0
"""PyTorch 保留的顯存比張量用到的多出這麼多 GiB 時，把閒置的還給驅動。"""


class _IdleVramRelease:
    """generate 的停止生成條件，但從不停止：每生成 :data:`RELEASE_EVERY_TOKENS` 個 token 看一次，PyTorch
    在 ``device`` 這張顯卡上保留的顯存比張量用到的多出 :data:`RELEASE_IDLE_GIB` 以上時，把閒置的區段還給驅動
    （``torch.cuda.empty_cache``）。

    #326 在 16 GB 的卡上轉立法院質詢（30:42，多人快速對答）：不釋放時生成到 19,712 個 token，張量只用
    6.47 GiB，保留卻到 14.39 GiB，多的幾乎都是整段空著的區段（87 段長到 197 段，切開的區塊裡閒置的
    一直只有約 0.5 GiB），之前一路長到 18.98 GiB、溢到共用記憶體，RTF 3.09。照這裡的規則釋放了 20 次，
    整個檔保留峰值 10.00 GiB、RTF 0.63，每 256 個 token 的耗時從頭到尾沒有變；不釋放的那次停下之前的
    輸出，和釋放時的開頭逐字相同。
    """

    def __init__(self, device: Device):
        import torch

        self._cuda = torch.cuda
        self._card = device.name
        self._tokens = 0
        self.releases = 0
        """釋放了幾次，寫進 log。"""

    def __call__(self, input_ids, scores, **kwargs) -> bool:
        self._tokens += 1
        if self._tokens % RELEASE_EVERY_TOKENS == 0:
            idle = self._cuda.memory_reserved(self._card) - self._cuda.memory_allocated(self._card)
            if idle > RELEASE_IDLE_GIB * 2 ** 30:
                self._cuda.empty_cache()
                self.releases += 1
        return False


def _vram_peaks(device: Device) -> str:
    """這個行程到目前為止 PyTorch 在 ``device`` 這張顯卡上配置過與保留過的最大顯存，寫進 log。

    保留（``max_memory_reserved``，評測的峰值顯存也是看它）遠大於配置（``max_memory_allocated``）時，
    多出來的是配置器留著、沒有在用的顯存，例如 KV cache 一路變長留下的碎片；兩者差不多時是真的要用
    那麼多。#326 的立法院質詢靠這兩個數字查出是碎片（見 :class:`_IdleVramRelease`）。
    """
    import torch

    gib = 2 ** 30
    return (f"顯存峰值：配置 {torch.cuda.max_memory_allocated(device.name) / gib:.2f} GiB、"
            f"保留 {torch.cuda.max_memory_reserved(device.name) / gib:.2f} GiB")


def _generate(model, processor, wav_path: Path, duration: float, stopping_criteria, status_callback,
              device: Device) -> Tuple[str, int, int, Optional[List[SpeakerTag]]]:
    """在 ``device`` 上跑一次 generate，回傳（輸出文字, 生成了幾個 token, max_new_tokens, 讀到的說話者標籤）；記說話者
    機率時出錯過，讀到的說話者標籤是 None。"""
    import torch
    from moss_transcribe_diarize.inference_utils import (
        DEFAULT_PROMPT,
        build_transcription_messages,
        prepare_inputs,
    )
    from transformers import LogitsProcessorList, StoppingCriteriaList

    torch_device = device.torch_device()
    messages = build_transcription_messages(str(wav_path), DEFAULT_PROMPT)
    with device.autocast():
        inputs = prepare_inputs(processor, messages, max_length=MAX_LENGTH,
                                device=torch_device).to(torch_device)
    if device.dtype == "float32":
        # 不開 autocast（CPU）時，輸入特徵要和模型同一個精度（2026-12-21 的 CPU 實測也這樣做）。transformers 5.13 的
        # 處理器在 CPU 上給的本來就是 float32，這裡是保險；顯卡照舊交給 bf16 的 autocast，不轉
        inputs["input_features"] = inputs["input_features"].to(device.torch_dtype())
    # generate 的輸出含完整輸入序列（包括任何 padding），以輸入長度切出生成部分
    prompt_len = int(inputs["input_ids"].shape[1])
    max_new_tokens = generation_budget(prompt_len, duration)
    logger.info(f"MOSS 輸入 {prompt_len} tokens（音檔 {duration:.0f}s），"
                f"max_new_tokens={max_new_tokens}")

    generation_config = copy.deepcopy(model.generation_config)
    generation_config.max_new_tokens = max_new_tokens
    generation_config.do_sample = False
    streamer = (_make_progress_streamer(processor.tokenizer, duration, status_callback)
                if status_callback else None)
    criteria = [*(stopping_criteria or ())]
    # 生成中把閒置的顯存還給驅動（#326）只在顯卡上做
    release = _IdleVramRelease(device) if device.is_gpu else None
    if release is not None:
        criteria.append(release)
    speaker_probabilities = _make_speaker_probabilities(processor.tokenizer)
    with torch.inference_mode(), device.autocast():
        output_ids = model.generate(
            input_ids=inputs["input_ids"],
            attention_mask=inputs["attention_mask"],
            input_features=inputs["input_features"],
            audio_feature_lengths=inputs["audio_feature_lengths"],
            audio_chunk_mapping=inputs["audio_chunk_mapping"],
            generation_config=generation_config,
            logits_processor=LogitsProcessorList([speaker_probabilities]),
            stopping_criteria=StoppingCriteriaList(criteria),
            streamer=streamer,
        )
    generated = output_ids[0][prompt_len:]
    generated_tokens = int(generated.numel())
    tags = speaker_probabilities.finish(output_ids[0])
    vram = ("" if release is None
            else f"{_vram_peaks(device)}；生成中釋放閒置顯存 {release.releases} 次；")
    logger.info(f"MOSS 生成 {generated_tokens} tokens；{vram}"
                f"說話者標籤 {'沒有記到' if tags is None else f'{len(tags)} 個'}")
    text = processor.tokenizer.decode(generated, skip_special_tokens=True).strip()
    return text, generated_tokens, max_new_tokens, tags
