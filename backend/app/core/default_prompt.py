import re
from dataclasses import dataclass
from typing import Optional

from app.core import speaker_count as speakers
from app.core.speaker_count import SpeakerCount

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

_SPEAKER_LABELS = "請用 Speaker 1:、Speaker 2: 等標籤區分不同說話者"
AUTO_SPEAKER_INSTRUCTION = f"音檔中有多位說話者時，{_SPEAKER_LABELS}；只有一位說話者時不要加標籤。"
COUNTED_SPEAKER_INSTRUCTION = (
    "整份音檔共有 {n} 位說話者，" + _SPEAKER_LABELS + "。"
    "你收到的可能只是整份音檔的其中一段，這一段不一定每一位都出現，"
    "不要為了湊滿 {n} 位而把同一個人分成不同的說話者。"
)

TRANSLATE_INSTRUCTION = "{n}. 請將所有轉錄內容翻譯為{target_lang}輸出。\n"

USER_TEXT_PROMPT_TEMPLATE = (
    "你是一位專業的逐字稿專家。下面是使用者為這個{source_lang}音檔提供的完整逐字稿。"
    "請不要重新轉錄，只替這份逐字稿補上時間戳，輸出 LRC 格式。\n"
    "注意：\n"
    "1. 逐字稿的文字照原樣寫出，不要增刪、改寫或翻譯；一句太長時可以斷成幾行。\n"
    "2. 每一行開頭都要有時間戳，格式為 [mm:ss.xxx]（毫秒精確到三位），必須精確對應這一行開始說話的位置。\n"
    "3. 逐字稿裡沒有的聲音不要寫出來。\n"
    "{speaker_instruction}"
)

USER_TEXT_COUNTED_SPEAKER_INSTRUCTION = "音檔中共有 {n} 位說話者，" + _SPEAKER_LABELS + "。"


def speaker_instruction(speaker_count: SpeakerCount) -> str:
    return _numbered(6, _speaker_sentence(speaker_count, COUNTED_SPEAKER_INSTRUCTION))


def user_text_speaker_instruction(speaker_count: SpeakerCount) -> str:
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
    base_template = template if template and template.strip() else DEFAULT_PROMPT_TEMPLATE

    source_name = _language_name(source_lang)

    speakers_line = speaker_instruction(speaker_count)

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
    instructions = USER_TEXT_PROMPT_TEMPLATE.format(
        source_lang=_language_name(source_lang),
        speaker_instruction=user_text_speaker_instruction(speaker_count),
    )
    prompt = f"{instructions}\n完整逐字稿：\n---\n{user_text.strip()}\n---"
    return _with_supplement(prompt, supplement)


USER_TEXT_OMITTED = "（使用者文稿不存進資料庫）"


@dataclass(frozen=True)
class Prompt:
    text: str
    recorded: str
    user_text_attached: bool = False

    @classmethod
    def plain(cls, text: str) -> "Prompt":
        return cls(text=text, recorded=text)


def user_text_prompt(
    user_text: str,
    source_lang: str = "ja-JP",
    speaker_count: SpeakerCount = speakers.DEFAULT,
    supplement: Optional[str] = None,
) -> Prompt:
    def build(text: str) -> str:
        return build_user_text_prompt(text, source_lang=source_lang, speaker_count=speaker_count,
                                      supplement=supplement)

    return Prompt(text=build(user_text), recorded=build(USER_TEXT_OMITTED), user_text_attached=True)


def _with_supplement(prompt: str, supplement: Optional[str]) -> str:
    if supplement and supplement.strip():
        return f"{prompt}\n\n{supplement.strip()}"
    return prompt


def _language_name(source_lang: str) -> str:
    code = (source_lang or "").strip()
    if code.lower() in ("", AUTO_DETECT):
        return ""
    return LANG_MAP.get(code, code)


def _fill(template: str, values: dict[str, str]) -> str:
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError, AttributeError, TypeError):
        return re.sub(r"\{\{|\}\}|\{(\w+)\}",
                      lambda m: values.get(m.group(1), m.group(0)), template)
