import re
from pathlib import Path

import pytest

from app.core.default_prompt import (
    USER_TEXT_OMITTED,
    Prompt,
    build_prompt,
    build_user_text_prompt,
    DEFAULT_PROMPT_TEMPLATE,
    LANG_MAP,
    user_text_prompt,
)

AUTO_SPEAKERS = "音檔中有多位說話者時，請用 Speaker 1:、Speaker 2: 等標籤區分不同說話者；只有一位說話者時不要加標籤。"


def counted_speakers(n: int) -> str:
    return (f"整份音檔共有 {n} 位說話者，請用 Speaker 1:、Speaker 2: 等標籤區分不同說話者。"
            f"你收到的可能只是整份音檔的其中一段，這一段不一定每一位都出現，"
            f"不要為了湊滿 {n} 位而把同一個人分成不同的說話者。")

FRONTEND_LANGUAGES = (
    Path(__file__).resolve().parents[2] / "frontend" / "src" / "constants" / "languages.js"
)


class TestLangMap:
    def test_lang_map_is_dict(self):
        assert isinstance(LANG_MAP, dict)

    def test_lang_map_has_common_languages(self):
        assert "ja-JP" in LANG_MAP
        assert "zh-TW" in LANG_MAP
        assert "en-US" in LANG_MAP

    def test_lang_map_values_are_nonempty_strings(self):
        for name in LANG_MAP.values():
            assert isinstance(name, str) and len(name) > 0


class TestDefaultPromptTemplate:
    def test_template_contains_source_lang_placeholder(self):
        assert "{source_lang}" in DEFAULT_PROMPT_TEMPLATE

    def test_template_contains_speaker_instruction_placeholder(self):
        assert "{speaker_instruction}" in DEFAULT_PROMPT_TEMPLATE

    def test_template_contains_translate_instruction_placeholder(self):
        assert "{translate_instruction}" in DEFAULT_PROMPT_TEMPLATE

    def test_template_mentions_lrc_format(self):
        assert "LRC" in DEFAULT_PROMPT_TEMPLATE


class TestBuildPrompt:
    def test_source_lang_code_replaced_with_display_name(self):
        prompt = build_prompt(source_lang="ja-JP")
        assert "日文" in prompt
        assert "ja-JP" not in prompt

    def test_unknown_source_lang_code_used_as_is(self):
        prompt = build_prompt(source_lang="xx-XX")
        assert "xx-XX" in prompt

    def test_no_target_lang_no_translate_instruction(self):
        prompt = build_prompt(source_lang="ja-JP", target_lang=None)
        assert "翻譯" not in prompt

    def test_same_source_and_target_lang_no_translate_instruction(self):
        prompt = build_prompt(source_lang="ja-JP", target_lang="ja-JP")
        assert "翻譯" not in prompt

    def test_different_target_lang_has_translate_instruction(self):
        prompt = build_prompt(source_lang="ja-JP", target_lang="zh-TW")
        assert "翻譯" in prompt

    def test_translate_instruction_contains_target_language_name(self):
        prompt = build_prompt(source_lang="ja-JP", target_lang="zh-TW")
        assert "繁體中文" in prompt

    def test_translate_instruction_contains_english_target(self):
        prompt = build_prompt(source_lang="ja-JP", target_lang="en-US")
        assert "英文" in prompt

    def test_translate_instruction_number_is_6_without_speaker_instruction(self):
        prompt = build_prompt(source_lang="ja-JP", target_lang="zh-TW", speaker_count=1)
        assert "6. 請將所有轉錄內容翻譯為繁體中文輸出。" in prompt

    @pytest.mark.parametrize("speaker_count", ["auto", 2])
    def test_translate_instruction_number_is_7_after_speaker_instruction(self, speaker_count):
        prompt = build_prompt(source_lang="ja-JP", target_lang="zh-TW", speaker_count=speaker_count)
        assert "7. 請將所有轉錄內容翻譯為繁體中文輸出。" in prompt

    def test_custom_template_overrides_default(self):
        custom = "Custom: {source_lang}{speaker_instruction}{translate_instruction}"
        prompt = build_prompt(source_lang="ja-JP", template=custom)
        assert prompt.startswith("Custom: 日文")

    def test_result_is_string(self):
        result = build_prompt()
        assert isinstance(result, str)

    def test_result_not_empty(self):
        result = build_prompt()
        assert len(result) > 0

    def test_trailing_newline_stripped(self):
        result = build_prompt(source_lang="ja-JP")
        assert not result.endswith("\n")

    def test_full_combination(self):
        prompt = build_prompt(
            source_lang="ja-JP",
            target_lang="zh-TW",
            speaker_count=3,
        )
        assert "日文" in prompt
        assert "繁體中文" in prompt
        assert "Speaker" in prompt
        assert "7." in prompt


class TestSpeakerCountInPrompt:
    def test_auto_asks_for_labels_only_when_there_are_several_speakers(self):
        prompt = build_prompt(source_lang="ja-JP", speaker_count="auto")

        assert prompt.endswith(f"\n5. 每行文字請盡量簡短。\n6. {AUTO_SPEAKERS}")

    def test_auto_is_the_default(self):
        assert build_prompt(source_lang="ja-JP") == build_prompt(source_lang="ja-JP", speaker_count="auto")

    def test_one_speaker_asks_for_no_labels(self):
        prompt = build_prompt(source_lang="ja-JP", speaker_count=1)

        assert "Speaker" not in prompt
        assert "說話者" not in prompt
        assert prompt.endswith("\n5. 每行文字請盡量簡短。")

    @pytest.mark.parametrize("n", range(2, 9))
    def test_two_to_eight_speakers_says_how_many_in_the_whole_audio(self, n):
        prompt = build_prompt(source_lang="ja-JP", speaker_count=n)

        assert prompt.endswith(f"\n5. 每行文字請盡量簡短。\n6. {counted_speakers(n)}")

    def test_count_does_not_force_every_chunk_to_have_everyone(self):
        prompt = build_prompt(source_lang="ja-JP", speaker_count=4)

        assert "整份音檔共有 4 位說話者" in prompt
        assert "這一段不一定每一位都出現" in prompt

    @pytest.mark.parametrize("speaker_count, instruction", [
        ("auto", f"6. {AUTO_SPEAKERS}\n"),
        (3, f"6. {counted_speakers(3)}\n"),
        (1, ""),
    ], ids=["auto", "three", "one"])
    def test_template_saved_in_settings_gets_the_same_instruction(self, speaker_count, instruction):
        template = "請把{source_lang}音檔轉成 LRC。\n{speaker_instruction}（以上）"

        prompt = build_prompt(source_lang="ja-JP", speaker_count=speaker_count, template=template)

        assert prompt == f"請把日文音檔轉成 LRC。\n{instruction}（以上）"
        assert build_prompt(source_lang="ja-JP", speaker_count=speaker_count,
                            template="請把{source_lang}音檔轉成 LRC。") == "請把日文音檔轉成 LRC。"

    def test_template_that_cannot_be_formatted_still_gets_the_instruction(self):
        template = '每一行寫成 {"text": "…"}\n{speaker_instruction}'

        prompt = build_prompt(source_lang="ja-JP", speaker_count=2, template=template)

        assert prompt == f'每一行寫成 {{"text": "…"}}\n6. {counted_speakers(2)}'


def _menu_languages(source: str) -> set[str]:
    codes = re.findall(r"""\bvalue:\s*(['"])([^'"]+)\1""", source)
    assert codes, "languages.js 找不到語言選項"
    assert len(codes) == len(re.findall(r"\bvalue:", source)), "languages.js 有讀不出代碼的語言選項"
    return {code for _, code in codes} - {"auto"}


class TestSourceLanguageInPrompt:
    @pytest.mark.parametrize("source_lang", ["auto", "AUTO", " auto ", ""],
                             ids=["auto", "upper-case", "spaces", "empty"])
    def test_auto_detect_writes_no_language(self, source_lang):
        prompt = build_prompt(source_lang=source_lang)

        assert prompt.startswith("你是一位專業的逐字稿專家。請將以下音檔精確轉錄為 LRC 格式。\n")
        assert "auto" not in prompt.lower()

    @pytest.mark.parametrize("source_lang, name", [
        pytest.param("ja", "日文", id="japanese"),
        pytest.param("zh-TW", "繁體中文", id="chinese"),
        pytest.param("ja-JP", "日文", id="japanese-with-region"),
        pytest.param("zh-CN", "中文", id="simplified-chinese-on-old-records"),
    ])
    def test_language_is_written_by_name(self, source_lang, name):
        prompt = build_prompt(source_lang=source_lang)

        assert prompt.startswith(f"你是一位專業的逐字稿專家。請將以下{name}音檔精確轉錄為 LRC 格式。\n")
        assert source_lang not in prompt

    def test_every_language_on_the_menu_has_a_name(self):
        menu = _menu_languages(FRONTEND_LANGUAGES.read_text(encoding="utf-8"))

        assert menu - LANG_MAP.keys() == set()

    def test_auto_detect_writes_no_language_in_the_template_saved_in_settings(self):
        template = "請把{source_lang}音檔轉成 LRC。\n{speaker_instruction}"

        assert build_prompt(source_lang="auto", speaker_count=1, template=template) == "請把音檔轉成 LRC。"
        assert build_prompt(source_lang="ja", speaker_count=1, template=template) == "請把日文音檔轉成 LRC。"

    def test_auto_detect_keeps_the_translation_instruction(self):
        prompt = build_prompt(source_lang="auto", target_lang="zh-TW", speaker_count=1)

        assert prompt.endswith("6. 請將所有轉錄內容翻譯為繁體中文輸出。")


PROMPTS_THAT_WORKED_BEFORE = [
    pytest.param(
        {"source_lang": "ja-JP", "target_lang": "zh-TW", "speaker_count": "auto"},
        "你是一位專業的逐字稿專家。請將以下日文音檔精確轉錄為 LRC 格式。\n"
        "注意：\n"
        "1. 這是 ASMR 音檔，可能包含耳語、口腔音、環境音效等非語音聲音。\n"
        "2. 非語音的聲音請適當標注為描述（如：[耳語]、[水聲]）。\n"
        "3. 時間戳格式為 [mm:ss.xxx]（毫秒精確到三位），必須精確對應聲音的起始位置。\n"
        "4. 純靜默段落不要產生任何行。\n"
        "5. 每行文字請盡量簡短。\n"
        f"6. {AUTO_SPEAKERS}\n"
        "7. 請將所有轉錄內容翻譯為繁體中文輸出。",
        id="default-template"),
    pytest.param(
        {"source_lang": "ja-JP", "target_lang": "zh-TW", "speaker_count": "auto",
         "template": "請把{source_lang}音檔轉成 LRC。\n{speaker_instruction}{translate_instruction}"},
        "請把日文音檔轉成 LRC。\n"
        f"6. {AUTO_SPEAKERS}\n"
        "7. 請將所有轉錄內容翻譯為繁體中文輸出。",
        id="custom-template-three-variables"),
    pytest.param(
        {"source_lang": "ja-JP", "speaker_count": 1,
         "template": "請把{source_lang}音檔轉成 LRC。\n{speaker_instruction}{translate_instruction}"},
        "請把日文音檔轉成 LRC。",
        id="custom-template-empty-instructions"),
    pytest.param(
        {"source_lang": "ja-JP", "speaker_count": "auto",
         "template": '每一行輸出成 {{"speaker": "S0", "text": "…"}}，音檔是{source_lang}。\n'
                     "{speaker_instruction}"},
        '每一行輸出成 {"speaker": "S0", "text": "…"}，音檔是日文。\n'
        f"6. {AUTO_SPEAKERS}",
        id="escaped-braces"),
    pytest.param(
        {"source_lang": "ja-JP", "template": "{{source_lang}} 會換成{source_lang}"},
        "{source_lang} 會換成日文",
        id="escaped-variable-name"),
    pytest.param(
        {"template": "只要逐字稿，不要時間戳。\n\n"},
        "只要逐字稿，不要時間戳。",
        id="no-braces"),
]


class TestBracesInTemplate:
    @pytest.mark.parametrize("kwargs, expected", PROMPTS_THAT_WORKED_BEFORE)
    def test_prompt_that_worked_before_is_sent_unchanged(self, kwargs, expected):
        assert build_prompt(**kwargs) == expected

    def test_variables_are_filled_in_next_to_other_braces(self):
        template = '請轉錄{source_lang}音檔，每一行寫成 {"text": "…"}\n{speaker_instruction}{translate_instruction}'

        prompt = build_prompt(
            source_lang="ja-JP", target_lang="zh-TW", speaker_count="auto", template=template)

        assert prompt == (
            '請轉錄日文音檔，每一行寫成 {"text": "…"}\n'
            f"6. {AUTO_SPEAKERS}\n"
            "7. 請將所有轉錄內容翻譯為繁體中文輸出。")

    @pytest.mark.parametrize("template", [
        pytest.param('每一行寫成 {"speaker": "S0", "text": "…"}', id="json"),
        pytest.param('輸出 {"segment": {"start": 0, "text": "…"}}', id="nested-json"),
        pytest.param("用 { 開頭的行是註解", id="lone-open-brace"),
        pytest.param("表情符號 :} 照寫", id="lone-close-brace"),
        pytest.param("把 {name} 換成說話者的名字", id="unknown-name"),
        pytest.param("空的 {} 照寫", id="empty-braces"),
        pytest.param("{source_lang.code}", id="attribute-of-a-variable"),
        pytest.param("{source_lang[x]}", id="index-of-a-variable"),
    ])
    def test_other_braces_are_sent_as_written(self, template):
        assert build_prompt(source_lang="ja-JP", template=template) == template

    def test_escapes_next_to_other_braces_are_sent_as_written(self):
        template = '{{source_lang}} 會換成{source_lang}，例如 {"lang": "日文"}'

        prompt = build_prompt(source_lang="ja-JP", template=template)

        assert prompt == '{{source_lang}} 會換成日文，例如 {"lang": "日文"}'


class TestSupplementAfterTemplate:
    def test_supplement_follows_the_built_in_template(self):
        prompt = build_prompt(source_lang="ja-JP", supplement="說話者是兩位主持人")

        assert prompt == build_prompt(source_lang="ja-JP") + "\n\n說話者是兩位主持人"

    def test_supplement_follows_the_template_saved_in_settings(self):
        prompt = build_prompt(
            source_lang="ja-JP", speaker_count="auto",
            template="請把{source_lang}音檔轉成 LRC。\n{speaker_instruction}",
            supplement="人名照寫：佐藤、鈴木")

        assert prompt == (
            "請把日文音檔轉成 LRC。\n"
            f"6. {AUTO_SPEAKERS}\n"
            "\n"
            "人名照寫：佐藤、鈴木")

    @pytest.mark.parametrize("supplement", [
        pytest.param("說話者是兩位主持人", id="note"),
        pytest.param("只要逐字稿，不要時間戳。", id="contradicts-the-template"),
        pytest.param("{speaker_instruction}{translate_instruction}", id="template-variables"),
    ])
    @pytest.mark.parametrize("settings", [
        pytest.param({"speaker_count": 1}, id="single-speaker"),
        pytest.param({"speaker_count": 2, "target_lang": "zh-TW"}, id="speakers-and-translation"),
    ])
    def test_template_instructions_are_always_kept(self, supplement, settings):
        template_alone = build_prompt(source_lang="ja-JP", **settings)

        prompt = build_prompt(source_lang="ja-JP", supplement=supplement, **settings)

        assert prompt.startswith(template_alone + "\n\n")
        assert "LRC 格式" in prompt
        assert "時間戳格式為 [mm:ss.xxx]" in prompt

    @pytest.mark.parametrize("supplement", [
        pytest.param('每一行寫成 {"speaker": "S0", "text": "…"}', id="json"),
        pytest.param('輸出 {"segment": {"start": 0, "text": "…"}}', id="nested-json"),
        pytest.param("用 { 開頭的行是註解", id="lone-open-brace"),
        pytest.param("表情符號 :} 照寫", id="lone-close-brace"),
        pytest.param("把 {name} 換成說話者的名字", id="unknown-name"),
        pytest.param("{{source_lang}} 照寫", id="escaped-variable-name"),
        pytest.param("音檔是{source_lang}", id="template-variable"),
    ])
    def test_braces_in_the_supplement_are_sent_as_written(self, supplement):
        prompt = build_prompt(source_lang="ja-JP", speaker_count=2, supplement=supplement)

        assert prompt == build_prompt(source_lang="ja-JP", speaker_count=2) + "\n\n" + supplement

    @pytest.mark.parametrize("supplement", [None, "", " \n\t", "　"],
                             ids=["none", "empty", "blank", "full-width-space"])
    def test_blank_supplement_sends_the_template_alone(self, supplement):
        assert build_prompt(source_lang="ja-JP", supplement=supplement) == build_prompt(
            source_lang="ja-JP")

    def test_blank_lines_around_the_supplement_are_not_sent(self):
        prompt = build_prompt(source_lang="ja-JP", supplement="\n\n人名照寫：佐藤\n \n")

        assert prompt == build_prompt(source_lang="ja-JP") + "\n\n人名照寫：佐藤"

    @pytest.mark.parametrize("template", ["", "  \n"], ids=["empty", "blank"])
    def test_blank_template_saved_in_settings_means_the_built_in_template(self, template):
        prompt = build_prompt(source_lang="ja-JP", template=template, supplement="人名照寫：佐藤")

        assert prompt == build_prompt(source_lang="ja-JP") + "\n\n人名照寫：佐藤"


class TestUserTextPrompt:
    def test_asks_only_for_timestamps_on_the_text_as_written(self):
        assert build_user_text_prompt("おはよう。\nこんにちは。", source_lang="ja", speaker_count=1) == (
            "你是一位專業的逐字稿專家。下面是使用者為這個日文音檔提供的完整逐字稿。"
            "請不要重新轉錄，只替這份逐字稿補上時間戳，輸出 LRC 格式。\n"
            "注意：\n"
            "1. 逐字稿的文字照原樣寫出，不要增刪、改寫或翻譯；一句太長時可以斷成幾行。\n"
            "2. 每一行開頭都要有時間戳，格式為 [mm:ss.xxx]（毫秒精確到三位），必須精確對應這一行開始說話的位置。\n"
            "3. 逐字稿裡沒有的聲音不要寫出來。\n"
            "\n"
            "完整逐字稿：\n"
            "---\n"
            "おはよう。\nこんにちは。\n"
            "---")

    def test_auto_asks_for_speaker_codes_only_when_there_are_several_speakers(self):
        prompt = build_user_text_prompt("おはよう。", source_lang="ja", speaker_count="auto")

        assert f"3. 逐字稿裡沒有的聲音不要寫出來。\n4. {AUTO_SPEAKERS}\n\n完整逐字稿：" in prompt
        assert build_user_text_prompt("おはよう。", source_lang="ja") == prompt

    @pytest.mark.parametrize("n", [2, 8])
    def test_count_says_how_many_speakers(self, n):
        prompt = build_user_text_prompt("おはよう。", source_lang="ja", speaker_count=n)

        assert (f"3. 逐字稿裡沒有的聲音不要寫出來。\n"
                f"4. 音檔中共有 {n} 位說話者，請用 Speaker 1:、Speaker 2: 等標籤區分不同說話者。\n"
                f"\n完整逐字稿：") in prompt

    def test_one_speaker_asks_for_no_speaker_codes(self):
        prompt = build_user_text_prompt("おはよう。", source_lang="ja", speaker_count=1)

        assert "Speaker" not in prompt
        assert "說話者" not in prompt

    @pytest.mark.parametrize("source_lang", ["auto", "Auto", ""])
    def test_auto_detect_writes_no_language(self, source_lang):
        prompt = build_user_text_prompt("おはよう。", source_lang=source_lang)

        assert "為這個音檔提供" in prompt

    def test_text_is_sent_as_written_braces_included(self):
        text = '{source_lang}は {"speaker": "S0"} です。'

        prompt = build_user_text_prompt(f"\n  {text}  \n", source_lang="ja")

        assert prompt.endswith(f"---\n{text}\n---")

    def test_supplement_follows_the_text(self):
        prompt = build_user_text_prompt("おはよう。", source_lang="ja", supplement=" 說話者是兩位主持人\n")

        assert prompt == build_user_text_prompt("おはよう。", source_lang="ja") + "\n\n說話者是兩位主持人"

    @pytest.mark.parametrize("supplement", [None, "", " \n"], ids=["null", "empty", "blank"])
    def test_without_a_supplement_nothing_follows_the_text(self, supplement):
        assert build_user_text_prompt("おはよう。", supplement=supplement).endswith("---")

    def test_template_instructions_are_not_used(self):
        prompt = build_user_text_prompt("おはよう。", source_lang="ja")

        assert "請將以下" not in prompt
        assert "ASMR" not in prompt


class TestRecordedPrompt:
    def test_without_user_text_the_recorded_prompt_is_the_one_sent(self):
        prompt = Prompt.plain(build_prompt(source_lang="ja", supplement="人名照寫：佐藤"))

        assert prompt.recorded == prompt.text == build_prompt(source_lang="ja", supplement="人名照寫：佐藤")
        assert not prompt.user_text_attached

    def test_with_user_text_only_the_text_is_left_out_of_the_recorded_prompt(self):
        text = "\n  おはようございます。\n今日は晴れです。  \n"
        options = {"source_lang": "ja", "speaker_count": 2, "supplement": "說話者是兩位主持人"}

        prompt = user_text_prompt(text, **options)

        assert prompt.text == build_user_text_prompt(text, **options)
        assert prompt.recorded == build_user_text_prompt(USER_TEXT_OMITTED, **options)
        assert prompt.recorded == prompt.text.replace(text.strip(), USER_TEXT_OMITTED)
        assert "おはようございます" not in prompt.recorded and "晴れ" not in prompt.recorded
        assert "說話者是兩位主持人" in prompt.recorded
        assert prompt.user_text_attached
