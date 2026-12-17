"""
送給模型的提示詞：提示詞範本加上補充說明（#144）。

- 提示詞範本：設定頁為供應商存的範本；沒存過（或只有空白）時用 DEFAULT_PROMPT_TEMPLATE，裡面要求
  輸出 LRC 與時間戳。範本代入下面三個變數，其他大括號（例如 JSON）照寫的送出，見 _fill：
    {source_lang}           — 音訊語言名稱（如 "日文"）；選 Auto Detect 時是空字串，不寫語言（#261）
    {speaker_instruction}   — 說話者的指示，照說話者人數（見 speaker_instruction；選 1 人時是空的）
    {translate_instruction} — 翻譯指令（可為空）
- 補充說明：轉錄頁填的提示詞（每個檔案自己的，沒有就是全域的），空一行接在範本後面，照寫的送出、
  不代入變數：範本已經代入過，再代入一次，說話者與翻譯的指示會重複。
- 附了使用者文稿時（#66）不用提示詞範本，改用 build_user_text_prompt：只替文稿補上時間戳，補充說明
  一樣接在後面。
- 任務記下送出的提示詞（#343，見 :class:`Prompt`）：Gemini 的任務記在任務紀錄上。使用者文稿和音檔一起
  送到 Google、不存進資料庫，所以記下的那一份把文稿換成 USER_TEXT_OMITTED，其他和送出的逐字相同。

DEFAULT_PROMPT_TEMPLATE 是系統內建範本的唯一真實來源：設定頁的「編輯參數」沒存過範本時從這裡帶出。
"""

import re
from dataclasses import dataclass
from typing import Optional

from app.core import speaker_count as speakers
from app.core.speaker_count import SpeakerCount

# 語言代碼 → 寫進提示詞的語言名稱。轉錄頁語言選單（frontend/src/constants/languages.js）上的
# 每一種都要有，由 tests/unit/test_default_prompt.py 對齊。ja-JP、en-US、zh-CN 是舊紀錄與直接呼叫
# API 會帶的代碼（重新轉錄沿用任務當初的語言）；zh-CN 照 ADR-0002 當成中文，一樣輸出繁體
LANG_MAP = {
    "ja": "日文",
    "zh-TW": "繁體中文",
    "en": "英文",
    "ko": "韓文",
    "fr": "法文",
    "de": "德文",
    "es": "西班牙文",
    "pt": "葡萄牙文",
    "it": "義大利文",
    "nl": "荷蘭文",
    "ru": "俄文",
    "ar": "阿拉伯文",
    "hi": "印地文",
    "th": "泰文",
    "vi": "越南文",
    "id": "印尼文",
    "ja-JP": "日文",
    "en-US": "英文",
    "zh-CN": "中文",
}

# 轉錄頁的 Auto Detect：不是一種語言，提示詞不寫語言，由模型自己判斷
AUTO_DETECT = "auto"

DEFAULT_PROMPT_TEMPLATE = (
    "你是一位專業的逐字稿專家。請將以下{source_lang}音檔精確轉錄為 LRC 格式。\n"
    "注意：\n"
    "1. 這是 ASMR 音檔，可能包含耳語、口腔音、環境音效等非語音聲音。\n"
    "2. 非語音的聲音請適當標注為描述（如：[耳語]、[水聲]）。\n"
    "3. 時間戳格式為 [mm:ss.xxx]（毫秒精確到三位），必須精確對應聲音的起始位置。\n"
    "4. 純靜默段落不要產生任何行。\n"
    "5. 每行文字請盡量簡短。\n"
    "{speaker_instruction}"
    "{translate_instruction}"
)

# 說話者的指示（#351 第 2 點）：照模型判斷時請它有多位說話者才標，2 到 8 人時寫明有幾位，1 人時不提。
# 說話者代號照 Gemini 轉接器解析的寫法（Speaker 1:），見 app.provider.google.provider
_SPEAKER_LABELS = "請用 Speaker 1:、Speaker 2: 等標籤區分不同說話者"
AUTO_SPEAKER_INSTRUCTION = f"音檔中有多位說話者時，{_SPEAKER_LABELS}；只有一位說話者時不要加標籤。"
# 分段轉錄時每一段是分開的請求，同一份提示詞送給每一段（app.transcription.chunked_transcription）：寫明這一段
# 不一定每一位都出現，不逼它在每一段都湊滿人數。整段一次送出時這句也成立
COUNTED_SPEAKER_INSTRUCTION = (
    "整份音檔共有 {n} 位說話者，" + _SPEAKER_LABELS + "。"
    "你收到的可能只是整份音檔的其中一段，這一段不一定每一位都出現，"
    "不要為了湊滿 {n} 位而把同一個人分成不同的說話者。"
)

TRANSLATE_INSTRUCTION = "{n}. 請將所有轉錄內容翻譯為{target_lang}輸出。\n"

# 附了使用者文稿時改用這份（#66）：模型只替文稿補上時間戳，不重新轉錄。和提示詞範本一樣要求 LRC 與
# [mm:ss.xxx]，Gemini 轉接器照同一套規則解析。使用者文稿接在最後，不代入變數：文稿裡的大括號照寫的送出
USER_TEXT_PROMPT_TEMPLATE = (
    "你是一位專業的逐字稿專家。下面是使用者為這個{source_lang}音檔提供的完整逐字稿。"
    "請不要重新轉錄，只替這份逐字稿補上時間戳，輸出 LRC 格式。\n"
    "注意：\n"
    "1. 逐字稿的文字照原樣寫出，不要增刪、改寫或翻譯；一句太長時可以斷成幾行。\n"
    "2. 每一行開頭都要有時間戳，格式為 [mm:ss.xxx]（毫秒精確到三位），必須精確對應這一行開始說話的位置。\n"
    "3. 逐字稿裡沒有的聲音不要寫出來。\n"
    "{speaker_instruction}"
)

# 附了使用者文稿時整段一次送出、不分段轉錄（app.transcription.pipeline），2 到 8 人只寫有幾位
USER_TEXT_COUNTED_SPEAKER_INSTRUCTION = "音檔中共有 {n} 位說話者，" + _SPEAKER_LABELS + "。"


def speaker_instruction(speaker_count: SpeakerCount) -> str:
    """提示詞範本的 ``{speaker_instruction}``：範本的第 6 條，換行結尾；選 1 人時是空字串。"""
    return _numbered(6, _speaker_sentence(speaker_count, COUNTED_SPEAKER_INSTRUCTION))


def user_text_speaker_instruction(speaker_count: SpeakerCount) -> str:
    """附了使用者文稿時的說話者指示：第 4 條，換行結尾；選 1 人時是空字串。"""
    return _numbered(4, _speaker_sentence(speaker_count, USER_TEXT_COUNTED_SPEAKER_INSTRUCTION))


def _speaker_sentence(speaker_count: SpeakerCount, counted: str) -> str:
    if speaker_count == speakers.AUTO:
        return AUTO_SPEAKER_INSTRUCTION
    if speakers.is_single(speaker_count):
        return ""
    return counted.format(n=speaker_count)


def _numbered(number: int, sentence: str) -> str:
    return f"{number}. {sentence}\n" if sentence else ""


def build_prompt(
    source_lang: str = "ja-JP",
    target_lang: Optional[str] = None,
    speaker_count: SpeakerCount = speakers.DEFAULT,
    template: Optional[str] = None,
    supplement: Optional[str] = None,
) -> str:
    """
    組出送給模型的提示詞：提示詞範本代入變數，再空一行接上補充說明（規則見檔頭）。

    Args:
        source_lang:   音訊語言代碼 (如 "ja")；"auto" 或空字串時提示詞不寫語言
        target_lang:   翻譯目標語言代碼 (如 "zh-TW")，None 表示不翻譯
        speaker_count: 說話者人數：照模型判斷（預設）或 1 到 8 人，見 :func:`speaker_instruction`
        template:      設定頁存的提示詞範本；None 或只有空白時用 DEFAULT_PROMPT_TEMPLATE
        supplement:    補充說明（每個檔案的，沒有就是全域的提示詞）；None 或只有空白時只送範本
    """
    base_template = template if template and template.strip() else DEFAULT_PROMPT_TEMPLATE

    source_name = _language_name(source_lang)

    speakers_line = speaker_instruction(speaker_count)

    # 翻譯指令是第 6 條，有說話者的指示時它佔了第 6 條，翻譯改成第 7 條
    if target_lang and target_lang != source_lang:
        target_name = LANG_MAP.get(target_lang, target_lang)
        n = 7 if speakers_line else 6
        translate_instruction = TRANSLATE_INSTRUCTION.format(
            n=n, target_lang=target_name
        )
    else:
        translate_instruction = ""

    prompt = _fill(base_template, {
        "source_lang": source_name,
        "speaker_instruction": speakers_line,
        "translate_instruction": translate_instruction,
    }).rstrip("\n")
    return _with_supplement(prompt, supplement)


def build_user_text_prompt(
    user_text: str,
    source_lang: str = "ja-JP",
    speaker_count: SpeakerCount = speakers.DEFAULT,
    supplement: Optional[str] = None,
) -> str:
    """附了使用者文稿時送給模型的提示詞：只替文稿補上時間戳（#66）。

    取代提示詞範本：範本要求的是重新轉錄。補充說明照樣空一行接在最後。不翻譯：使用者文稿照原樣寫出。

    Args:
        user_text:     使用者文稿；前後的空白去掉，其他照寫的送出
        source_lang:   音訊語言代碼，規則同 :func:`build_prompt`
        speaker_count: 說話者人數，見 :func:`user_text_speaker_instruction`
        supplement:    補充說明；None 或只有空白時不接
    """
    instructions = USER_TEXT_PROMPT_TEMPLATE.format(
        source_lang=_language_name(source_lang),
        speaker_instruction=user_text_speaker_instruction(speaker_count),
    )
    prompt = f"{instructions}\n完整逐字稿：\n---\n{user_text.strip()}\n---"
    return _with_supplement(prompt, supplement)


USER_TEXT_OMITTED = "（使用者文稿不存進資料庫）"
"""記進任務紀錄的提示詞裡，使用者文稿換成這一句（#343）。"""


@dataclass(frozen=True)
class Prompt:
    """一個任務送出的提示詞，以及記進任務紀錄的那一份（#343）。

    兩份由同一個函式組出：記下的就是送出的，只有使用者文稿換成 :data:`USER_TEXT_OMITTED`。
    """

    text: str
    """送給模型的全文。"""
    recorded: str
    """記進任務紀錄的那一份：沒附使用者文稿時和 ``text`` 相同。"""
    user_text_attached: bool = False
    """附了使用者文稿；任務紀錄只記有附，不記內容。"""

    @classmethod
    def plain(cls, text: str) -> "Prompt":
        """沒附使用者文稿的提示詞（:func:`build_prompt` 組出的）：記下的就是送出的全文。"""
        return cls(text=text, recorded=text)


def user_text_prompt(
    user_text: str,
    source_lang: str = "ja-JP",
    speaker_count: SpeakerCount = speakers.DEFAULT,
    supplement: Optional[str] = None,
) -> Prompt:
    """附了使用者文稿時的提示詞：送出的是 :func:`build_user_text_prompt` 組出的全文，記下的是同一個函式
    把文稿換成 :data:`USER_TEXT_OMITTED` 組出的，指示與補充說明逐字相同。參數同 :func:`build_user_text_prompt`。
    """
    def build(text: str) -> str:
        return build_user_text_prompt(text, source_lang=source_lang, speaker_count=speaker_count,
                                      supplement=supplement)

    return Prompt(text=build(user_text), recorded=build(USER_TEXT_OMITTED), user_text_attached=True)


def _with_supplement(prompt: str, supplement: Optional[str]) -> str:
    """空一行接上補充說明（照寫的送出、不代入變數）；None 或只有空白時照原樣。"""
    if supplement and supplement.strip():
        return f"{prompt}\n\n{supplement.strip()}"
    return prompt


def _language_name(source_lang: str) -> str:
    """寫進提示詞的語言名稱：Auto Detect（不分大小寫）或沒指定時是空字串，不認得的代碼照寫。

    提示詞範本寫成「請將以下{source_lang}音檔」，空字串代入後就是「請將以下音檔」（#261）。
    """
    code = (source_lang or "").strip()
    if code.lower() in ("", AUTO_DETECT):
        return ""
    return LANG_MAP.get(code, code)


def _fill(template: str, values: dict[str, str]) -> str:
    """把範本裡的變數換成值。

    str.format 代入得了的範本照舊由它代入（``{{``、``}}`` 收成單一大括號），以前能用的
    範本送出的字串逐字不變。

    代入不了的範本（使用者寫了 JSON、單獨的大括號或不認得的 ``{名稱}``，以前會讓任務
    失敗）只把寫成 ``{名稱}`` 的已知變數換成值，其他字元照寫的送出（#143）。這時
    ``{{``、``}}`` 不收成單一大括號，巢狀 JSON 結尾的 ``}}`` 才不會被改掉；但它們仍算
    跳脫，``{{source_lang}}`` 不會被代入。
    """
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError, AttributeError, TypeError):
        # {{、}} 先比對到就照寫的保留，裡面的名稱不會被當成變數；不認得的 {名稱} 也照寫的保留
        return re.sub(r"\{\{|\}\}|\{(\w+)\}",
                      lambda m: values.get(m.group(1), m.group(0)), template)
