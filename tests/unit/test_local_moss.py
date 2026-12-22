"""本機的 MOSS 路徑：輸出解析、長度預算、權重對照、取消檢查，以及本機轉接器的模型能力。

torch 在 conftest 已被 mock，這裡只測純邏輯；模型推論與 Windows 注意力的數值
正確性在 lab/src/moss.py（attn-check、E7）以真實 GPU 驗證過。
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.config import get_settings
from app.core.error_codes import ErrorCode
from app.exceptions import TranscriptionCancelledError
from app.provider.base import ProgressAndCancel
from app.transcription.local import asr, moss, weights
from app.transcription.local.device import FIRST_GPU
from app.transcription.local.provider import LocalProvider, local_provider, vram_notice


# ─── 輸出解析 ────────────────────────────────────────────────────────────

class TestParseOutput:
    def test_segments_and_zero_based_speakers(self):
        text = "[0.48][S01]こんにちは[1.66][12.26][S02]元気？[13.81]"
        assert moss.parse_output(text) == [
            {"Start": 0.48, "End": 1.66, "Speaker": 0, "Content": "こんにちは"},
            {"Start": 12.26, "End": 13.81, "Speaker": 1, "Content": "元気？"},
        ]

    def test_drops_empty_and_reversed_segments(self):
        text = "[1.0][S01]  [2.0][5.0][S01]倒過來[4.0][6.0][S01]保留[7.0]"
        assert [s["Content"] for s in moss.parse_output(text)] == ["保留"]

    def test_segments_with_only_speaker_tags_are_dropped(self):
        # #325：MOSS 在長段無聲處每秒輸出一段、說話者標籤重複，第二個標籤落在文字的位置。不是說出來的
        # 話，整段丟掉；前後正常的片段照樣保留
        text = ("[0.48][S01]開會前[1.66]"
                "[145.80][S01][S01][146.30][146.80][S01] [S01][147.30][147.80][S02][S01][148.30]"
                "[1440.14][S01]好，大家早安[1442.00]")
        assert moss.parse_output(text) == [
            {"Start": 0.48, "End": 1.66, "Speaker": 0, "Content": "開會前"},
            {"Start": 1440.14, "End": 1442.0, "Speaker": 0, "Content": "好，大家早安"},
        ]

    def test_speaker_tags_inside_text_are_removed(self):
        segs = moss.parse_output("[0.48][S01][S01]こんにちは[S02]、元気？[2.00]")
        assert segs == [{"Start": 0.48, "End": 2.0, "Speaker": 0, "Content": "こんにちは、元気？"}]

    def test_keeps_non_numeric_brackets_in_text(self):
        segs = moss.parse_output("[3.5][S01]あはは[笑]、そうだね[6.25]")
        assert segs[0]["Content"] == "あはは[笑]、そうだね"

    def test_numeric_brackets_inside_text_do_not_end_segment(self):
        # 文字裡的 [3] 後面不是下一段開頭，不能當成結束時間戳
        text = "[10.0][S01]請看第[3]章的內容[15.2][16.0][S02]好[17.5]"
        assert moss.parse_output(text) == [
            {"Start": 10.0, "End": 15.2, "Speaker": 0, "Content": "請看第[3]章的內容"},
            {"Start": 16.0, "End": 17.5, "Speaker": 1, "Content": "好"},
        ]

    def test_adjacent_numeric_brackets_inside_text_do_not_end_segment(self):
        # 沒有說話者標籤的段落開頭是帶小數的時間戳；文字裡相連的 [3][4] 不是下一段
        text = "[10.0][S01]請看第[3][4]章[15.2][16.0][S02]好[17.5]"
        assert [s["Content"] for s in moss.parse_output(text)] == ["請看第[3][4]章", "好"]

    def test_truncated_last_segment_is_dropped(self):
        # 生成被截斷：最後一段沒有結束時間戳，不能憑空補上
        segs = moss.parse_output("[0.0][S01]完整[1.0][2.0][S01]被截斷的")
        assert [s["Content"] for s in segs] == ["完整"]

    @pytest.mark.parametrize("cut_off", ["[4.5", "[4.50]", "[4.50][", "[4.50][S0", "[4.50][S01]"],
                             ids=["half-a-time", "next-start", "half-a-tag", "no-tag-end", "tag"])
    def test_output_cut_off_inside_the_next_start_keeps_the_complete_last_segment(self, cut_off):
        # 截斷停在下一段開頭的半途（#94）：前面那一段是完整的，照樣保留，結束時間也不會被下一段的起點
        # 取代、真正的結束時間戳被併進文字
        text = "[0.00][S01]一段目[2.00][2.50][S02]二段目[4.00]" + cut_off
        assert moss.parse_output(text) == [
            {"Start": 0.0, "End": 2.0, "Speaker": 0, "Content": "一段目"},
            {"Start": 2.5, "End": 4.0, "Speaker": 1, "Content": "二段目"},
        ]
        assert moss.incomplete_tail(text)

    def test_untagged_output_cut_off_inside_the_next_start_keeps_the_last_segment(self):
        text = "[0.00]一段目[2.00][2.50]二段目[4.00][4.5"
        assert [s["Content"] for s in moss.parse_output(text)] == ["一段目", "二段目"]
        assert moss.incomplete_tail(text)

    @pytest.mark.parametrize("text", ["", "[0.00][S01]一段目[2.00]", "[0.00][S01]一段目[2.00]\n"])
    def test_output_that_ends_a_segment_is_complete(self, text):
        assert not moss.incomplete_tail(text)

    def test_output_cut_off_inside_a_segment_is_incomplete(self):
        assert moss.incomplete_tail("[0.0][S01]完整[1.0][2.0][S01]被截斷的")
        assert moss.incomplete_tail("[0.0][S01]完整[1.0][2.0][S01]被截斷的[2.")

    def test_empty_or_garbage(self):
        assert moss.parse_output("") == []
        assert moss.parse_output("no timestamps here") == []

    def test_segments_without_speaker_tag_take_the_previous_speaker(self):
        # 上游 issue #40：有起訖時間戳、沒有 [Sxx]。文字不能丟，沿用前一位說話者（#134）
        text = "[0.0][S02]前面[1.0][2.0]沒有標記[3.0][3.5]也沒有[4.0][5.0][S01]後面[6.0]"
        assert moss.parse_output(text) == [
            {"Start": 0.0, "End": 1.0, "Speaker": 1, "Content": "前面"},
            {"Start": 2.0, "End": 3.0, "Speaker": 1, "Content": "沒有標記"},
            {"Start": 3.5, "End": 4.0, "Speaker": 1, "Content": "也沒有"},
            {"Start": 5.0, "End": 6.0, "Speaker": 0, "Content": "後面"},
        ]

    def test_untagged_segments_before_the_first_tag_are_the_first_speaker(self):
        text = "[0.0]前言[1.0][2.0][S02]本文[3.0]"
        assert moss.parse_output(text) == [
            {"Start": 0.0, "End": 1.0, "Speaker": 0, "Content": "前言"},
            {"Start": 2.0, "End": 3.0, "Speaker": 1, "Content": "本文"},
        ]

    def test_output_without_any_speaker_tag_is_kept_as_the_first_speaker(self):
        # 上游 issue #61：整段只剩開頭與結尾的時間戳。前面沒有說話者可以沿用時，當成第一位
        assert moss.parse_output("[0.00]全部的文字都在這裡[115.30]") == [
            {"Start": 0.0, "End": 115.3, "Speaker": 0, "Content": "全部的文字都在這裡"},
        ]

    def test_numeric_brackets_inside_untagged_text_do_not_end_segment(self):
        text = "[10.0]請看第[3]章的內容[15.2][16.0]好[17.5]"
        assert moss.parse_output(text) == [
            {"Start": 10.0, "End": 15.2, "Speaker": 0, "Content": "請看第[3]章的內容"},
            {"Start": 16.0, "End": 17.5, "Speaker": 0, "Content": "好"},
        ]


# ─── 說話者機率 ──────────────────────────────────────────────────────────

def digits(**probabilities: float) -> list[float]:
    """0 到 9 的機率，依序 10 個；沒寫的是 0。例如 ``digits(d1=0.7, d2=0.3)``。"""
    return [probabilities.get(f"d{d}", 0.0) for d in range(10)]


def generate(tokens: list[str], steps: list[list[float]]) -> moss.SpeakerTagReader:
    """照 generate 的順序把 token 交給讀的人：生成每個 token 之前，讀的人要機率時給 ``steps`` 的下一個。

    token 照 MOSS 的 tokenizer（Qwen3）真的切法：數字一位一個，``][`` 是一個 token。"""
    reader = moss.SpeakerTagReader()
    remaining = list(steps)
    for token in tokens:
        if reader.wants_probabilities:
            reader.record(remaining.pop(0) if remaining else digits())
        reader.push(token)
    assert not remaining, "給的機率比要的多"
    return reader


# 「[0.48][S01]你好[1.20]」
ONE_SEGMENT = ["[", "0", ".", "4", "8", "][", "S", "0", "1", "]", "你好", "[", "1", ".", "2", "0", "]"]


class TestSpeakerTagReader:
    """生成時讀出說話者標籤與它的機率（GLOSSARY 的說話者機率）。"""

    def test_reads_the_number_and_multiplies_the_probability_of_each_digit(self):
        reader = generate(ONE_SEGMENT, [digits(d0=0.99, d1=0.01), digits(d1=0.7, d2=0.25, d3=0.05),
                                        digits()])
        [tag] = reader.tags
        assert tag.number == 1
        # 其他編號用同一個第一位數字（0）、換最後一位；S00 不是說話者編號，不記
        assert tag.probabilities == pytest.approx({1: 0.99 * 0.7, 2: 0.99 * 0.25, 3: 0.99 * 0.05})

    def test_other_numbers_below_the_floor_are_left_out(self):
        reader = generate(ONE_SEGMENT, [digits(d0=1.0), digits(d1=0.9995, d2=0.0005), digits()])
        assert reader.tags[0].probabilities == pytest.approx({1: 0.9995})

    def test_two_digit_numbers(self):
        # 「[3.00][S12]好[4.00]」：第一位數字的機率乘進每個編號
        tokens = ["[", "3", ".", "0", "0", "][", "S", "1", "2", "]", "好", "[", "4", ".", "0", "0", "]"]
        reader = generate(tokens, [digits(d1=0.9, d0=0.1), digits(d2=0.8, d0=0.2), digits()])
        assert reader.tags[0].number == 12
        assert reader.tags[0].probabilities == pytest.approx({12: 0.72, 10: 0.18})

    def test_closing_bracket_glued_to_the_text_ends_the_tag(self):
        # 「]」可能和後面的文字黏成一個 token
        tokens = ["[", "0", ".", "5", "0", "][", "S", "0", "2", "]O", "K", "[", "1", ".", "0", "0", "]"]
        reader = generate(tokens, [digits(d0=1.0), digits(d2=0.6, d1=0.4), digits()])
        assert [(t.number, t.probabilities) for t in reader.tags] == [(2, pytest.approx({2: 0.6, 1: 0.4}))]

    def test_timestamps_and_other_brackets_are_not_speaker_tags(self):
        # 時間戳的數字、文字裡的 [Some]（「[S」後面接的不是數字）都不是說話者標籤，也不要機率
        tokens = ["[", "1", ".", "2", "0", "]", "看", "[S", "ome", "]", "[", "3", "]"]
        reader = moss.SpeakerTagReader()
        asked = []
        for token in tokens:
            asked.append(reader.wants_probabilities)
            if reader.wants_probabilities:
                reader.record(digits(d1=1.0))
            reader.push(token)
        assert reader.tags == []
        # 只有「[S」之後那一步要過機率
        assert asked == [False] * 8 + [True] + [False] * 4

    def test_repeated_tags_are_read_one_by_one(self):
        # #325：MOSS 在長段無聲處重複說話者標籤，「[S01][S01]」的兩個都讀
        tokens = ["][", "S", "0", "1", "][", "S", "0", "1", "][", "1", "4", "6", ".", "3", "0", "]"]
        reader = generate(tokens, [digits(d0=1.0), digits(d1=1.0), digits(),
                                   digits(d0=1.0), digits(d1=0.5, d2=0.5), digits()])
        assert [(t.number, t.probabilities) for t in reader.tags] == [
            (1, pytest.approx({1: 1.0})), (1, pytest.approx({1: 0.5, 2: 0.5}))]

    def test_tag_cut_off_before_its_closing_bracket_is_not_read(self):
        # 生成被截斷、停在「[S01」：輸出文字裡也找不到這個說話者標籤
        reader = generate(["][", "S", "0", "1"], [digits(d0=1.0), digits(d1=1.0)])
        assert reader.tags == []

    def test_tag_without_probabilities_is_read_without_them(self):
        # 沒有記到機率（例如從中途才開始讀）：照樣讀出編號，說話者標籤才和輸出文字一個對一個
        reader = moss.SpeakerTagReader()
        for token in ["][", "S", "0", "3", "]"]:
            reader.push(token)
        assert reader.tags == [moss.SpeakerTag(3, {})]


class FakeTokenizer:
    """MOSS 的 tokenizer 裡用得到的部分：數字 token 的 id 是 15 到 24（和 Qwen3 相同）。"""

    TEXTS = {15 + d: str(d) for d in range(10)} | {58: "[", 60: "]", 1457: "][", 50: "S", 13: ".",
                                                     108386: "你好", 151645: ""}

    def __init__(self):
        self.decoded: list[int] = []

    def convert_tokens_to_ids(self, token: str) -> int:
        return 15 + int(token)

    def decode(self, ids: list[int], skip_special_tokens: bool = False) -> str:
        assert skip_special_tokens
        self.decoded.extend(ids)
        return self.TEXTS[ids[0]]


def run_generate(recorder, prompt: list[int], generated: list[int], probabilities) -> list | None:
    """照 generate 的順序呼叫：生成每個 token 之前一步（看到的是到目前為止的整串），最後一個 token 生成之後收尾。
    ``probabilities`` 是每一步要機率時呼叫的函式。回傳 ``finish`` 的結果。"""
    sequence = list(prompt)
    for token_id in generated:
        recorder.step(len(sequence), lambda start: sequence[start:], probabilities)
        sequence.append(token_id)
    return recorder.finish(len(sequence), lambda start: sequence[start:])


# 「][S01]你好」＋結束的特殊 token
ONE_TAG_IDS = [1457, 50, 15, 16, 60, 108386, 151645]


class TestSpeakerTagRecorder:
    def test_reads_only_what_was_generated_after_the_prompt(self):
        tokenizer = FakeTokenizer()
        recorder = moss._SpeakerTagRecorder(tokenizer)
        # 只在說話者編號的每一位數字（與結尾的「]」）之前算機率：一共 3 次
        asked = iter([digits(d0=1.0), digits(d1=0.8, d2=0.2), digits()])
        tags = run_generate(recorder, [7, 8, 9], ONE_TAG_IDS, lambda: next(asked))
        assert recorder.digit_ids == list(range(15, 25))
        assert tags == [moss.SpeakerTag(1, pytest.approx({1: 0.8, 2: 0.2}))]
        assert next(asked, None) is None
        # 提示詞不解碼；每個 token 只解碼一次
        assert tokenizer.decoded == ONE_TAG_IDS

    def test_tokens_are_decoded_once(self):
        tokenizer = FakeTokenizer()
        recorder = moss._SpeakerTagRecorder(tokenizer)
        run_generate(recorder, [7], [58, 15, 13, 15, 60, 58, 15, 13, 15, 60], digits)  # 「[0.0][0.0]」
        assert sorted(tokenizer.decoded) == [13, 15, 58, 60]

    def test_an_error_while_recording_leaves_the_transcription_alone(self, app_log):
        # 說話者機率是附帶的：算機率時出錯，寫進 log、之後不再記也不再算，片段不附說話者機率（None），轉錄照常
        calls = []

        def broken():
            calls.append(1)
            raise RuntimeError("顯卡上的張量讀不到")

        recorder = moss._SpeakerTagRecorder(FakeTokenizer())
        assert run_generate(recorder, [7], ONE_TAG_IDS, broken) is None
        assert len(calls) == 1
        assert any("記說話者機率時出錯，這次的片段沒有說話者機率，轉錄照常: RuntimeError: 顯卡上的張量讀不到" in entry
                   for entry in app_log)

    def test_an_error_while_reading_the_last_token_gives_no_probabilities(self):
        recorder = moss._SpeakerTagRecorder(FakeTokenizer())
        sequence = [7]
        recorder.step(len(sequence), lambda start: sequence[start:], digits)

        def unreadable(start):
            raise RuntimeError("讀不到")

        assert recorder.finish(2, unreadable) is None


class TestParseWithSpeakerProbs:
    """生成時讀到的說話者標籤照順序對到輸出裡的說話者標籤，每一段附上它自己的標記的機率。"""

    def test_each_segment_gets_the_probabilities_of_its_own_tag(self):
        text = "[0.48][S01]こんにちは[1.66][12.26][S02]元気？[13.81]"
        tags = [moss.SpeakerTag(1, {1: 0.9, 2: 0.1}), moss.SpeakerTag(2, {2: 0.6, 1: 0.4})]
        assert moss._parse(text, tags).segments == [
            {"Start": 0.48, "End": 1.66, "Speaker": 0, "Content": "こんにちは", "SpeakerProbs": {0: 0.9, 1: 0.1}},
            {"Start": 12.26, "End": 13.81, "Speaker": 1, "Content": "元気？", "SpeakerProbs": {1: 0.6, 0: 0.4}},
        ]

    def test_dropped_segments_do_not_shift_the_rest(self):
        # #325：只有說話者標籤的段丟掉，它的兩個標記照樣佔位，後面的段拿到的還是自己的
        text = "[0.48][S01]開會前[1.66][145.80][S01][S01][146.30][1440.14][S02]早安[1442.00]"
        tags = [moss.SpeakerTag(1, {1: 0.99}), moss.SpeakerTag(1, {1: 0.5}), moss.SpeakerTag(1, {1: 0.4}),
                moss.SpeakerTag(2, {2: 0.7, 1: 0.3})]
        segments = moss._parse(text, tags).segments
        assert [(s["Content"], s["SpeakerProbs"]) for s in segments] == [
            ("開會前", {0: 0.99}), ("早安", {1: 0.7, 0: 0.3})]

    def test_tags_that_do_not_match_the_output_give_no_probabilities(self):
        # 個數或編號對不上時一個都不給：機率給錯片段比沒有更糟
        text = "[0.48][S01]こんにちは[1.66][12.26][S02]元気？[13.81]"
        for tags in ([moss.SpeakerTag(1, {1: 0.9})],
                     [moss.SpeakerTag(1, {1: 0.9}), moss.SpeakerTag(3, {3: 0.6})]):
            assert [s["SpeakerProbs"] for s in moss._parse(text, tags).segments] == [None, None]

    def test_pieces_without_their_own_tag_have_no_probabilities(self):
        # 第一個說話者標籤之前沒有標籤的段（#134）、併進一段裡又拆出來的段：說話者是沿用的，不是模型寫的
        text = "[0.00]開頭[1.00][2.00][S02]甲[3.00][4.00]乙[5.00]"
        segments = moss._parse(text, [moss.SpeakerTag(2, {2: 0.8, 1: 0.2})]).segments
        assert [(s["Content"], s["Speaker"], s["SpeakerProbs"]) for s in segments] == [
            ("開頭", 0, None), ("甲", 1, {1: 0.8, 0: 0.2}), ("乙", 1, None)]

    def test_tag_without_probabilities_gives_none(self):
        segments = moss._parse("[0.48][S01]好[1.00]", [moss.SpeakerTag(1, {})]).segments
        assert segments[0]["SpeakerProbs"] is None

    def test_parse_output_has_no_probabilities(self):
        # 只解析文字（沒有生成時讀到的說話者標籤）時，片段和以前一樣
        assert "SpeakerProbs" not in moss.parse_output("[0.48][S01]好[1.00]")[0]


# ─── 擔保轉錄到哪一秒（#94） ──────────────────────────────────────────────

SEVEN = [{"Start": float(i), "End": float(i) + 0.5, "Speaker": 0, "Content": "x"} for i in range(7)]


class TestCoveredUntil:
    @pytest.mark.parametrize("generated_tokens", [900, 16_341, 22_654],
                             ids=["short", "stopped-by-itself-at-16k", "past-16k"])
    def test_output_that_ends_normally_reports_nothing(self, generated_tokens):
        # 生成到約 16k token 不算跡象：MOSS 自己停在那裡時輸出是完整的，朗讀的長檔也可能超過 16k 才轉到
        # 檔尾；之後還有沒有聲音由分段轉錄看最後一個片段之後決定
        assert moss.covered_until(SEVEN, incomplete=False, generated_tokens=generated_tokens,
                                  max_new_tokens=38_000) is None

    @pytest.mark.parametrize("generated_tokens, max_new_tokens, incomplete", [
        (5000, 5000, False),      # 用完預算
        (900, 5000, True),        # 輸出停在一段的半途
    ], ids=["budget-used-up", "cut-off"])
    def test_signs_of_stopping_early_report_the_latest_end_of_the_last_five(
            self, generated_tokens, max_new_tokens, incomplete):
        # 最後 5 段裡最晚的結束：說話者重疊時最後一段不一定最晚結束
        segments = [*SEVEN[:5], {**SEVEN[5], "End": 9.0}, SEVEN[6]]
        assert moss.covered_until(segments, incomplete=incomplete, generated_tokens=generated_tokens,
                                  max_new_tokens=max_new_tokens) == 9.0

    def test_stopping_early_without_any_segment_covers_nothing(self):
        assert moss.covered_until([], incomplete=True, generated_tokens=10,
                                  max_new_tokens=5000) == 0.0

    @pytest.mark.parametrize("generated_tokens, max_new_tokens, incomplete", [
        (17_561, 44_224, False),  # 自己停下，沒有提早停止的跡象
        (5000, 5000, False),      # 用完預算
        (900, 5000, True),        # 輸出停在一段的半途
    ], ids=["stopped-by-itself", "budget-used-up", "cut-off"])
    def test_textless_segments_at_the_end_count_as_covered(
            self, generated_tokens, max_new_tokens, incomplete):
        # #325：MOSS 在長段無聲處輸出一串只有說話者標籤的段，再自己停下（17,561 token）。這些段丟掉了，
        # 擔保點照樣算到它們的結束，不然分段轉錄以為 MOSS 停在最後一個片段
        pieces = [*SEVEN, *({"Start": float(i), "End": float(i) + 0.5, "Speaker": 0, "Content": ""}
                            for i in range(7, 12))]
        assert moss.covered_until(pieces, incomplete=incomplete, generated_tokens=generated_tokens,
                                  max_new_tokens=max_new_tokens) == 11.5

    def test_textless_segments_before_the_last_segment_report_nothing(self):
        pieces = [{**SEVEN[0], "Content": ""}, *SEVEN[1:]]
        assert moss.covered_until(pieces, incomplete=False, generated_tokens=900,
                                  max_new_tokens=5000) is None

    def test_parsed_output_keeps_the_textless_segments_for_where_it_got_to(self):
        # 只有標籤的段不是片段，但照樣看得出 MOSS 轉到了 147.30 秒
        parsed = moss._parse("[0.48][S01]開會前[1.66][145.80][S01][S01][146.30]"
                             "[146.80][S01][S01][147.30]")
        assert [s["Content"] for s in parsed.segments] == ["開會前"]
        assert moss.covered_until(parsed.pieces, incomplete=False, generated_tokens=900,
                                  max_new_tokens=5000) == 147.3


class TestIsTruncated:
    @pytest.mark.parametrize("incomplete, generated_tokens, expected", [
        (False, 5000, True),      # 用完預算（#326 的立法院質詢）
        (True, 900, True),        # 輸出停在一段的半途
        (False, 900, False),      # 正常結束；最後一段沒有文字（#325）也是這樣，不算截斷
    ], ids=["budget-used-up", "cut-off", "ended-normally"])
    def test_truncated_when_budget_is_used_up_or_output_is_cut_off(
            self, incomplete, generated_tokens, expected):
        assert moss.is_truncated(incomplete=incomplete, generated_tokens=generated_tokens,
                                 max_new_tokens=5000) is expected


# ─── 長度預算 ────────────────────────────────────────────────────────────

class TestMaxNewTokens:
    def test_short_audio_keeps_floor(self):
        assert moss.max_new_tokens_for(10) == 2048

    def test_scales_with_duration(self):
        # 51.8 分鐘：16 token/秒 + 1024
        assert moss.max_new_tokens_for(3105) == 3105 * 16 + 1024

    def test_covers_the_densest_speech_measured(self):
        # #326：多人快速對答的立法院質詢（30:42.35）生成到 1,815.6 秒就用完 23,132 token 的預算，
        # 最後 26.75 秒沒轉到。照同樣的密度轉完整個檔要約 23,470 token，預算要放得下
        duration = 1842.35
        assert moss.max_new_tokens_for(duration) >= 23_132 / 1815.6 * duration


class TestGenerationBudget:
    def test_uses_length_budget_when_context_has_room(self):
        # 實測 51.8 分鐘的 prompt 為 41168 token
        assert moss.generation_budget(41168, 3105) == 3105 * 16 + 1024

    def test_clamped_to_remaining_context(self):
        assert moss.generation_budget(125000, 9000) == moss.MAX_LENGTH - 125000

    def test_no_room_raises_instead_of_truncating(self):
        with pytest.raises(ValueError, match="音檔過長"):
            moss.generation_budget(moss.MAX_LENGTH - 500, 9000)


class TestLatestSegmentStart:
    def test_ignores_numbers_in_text(self):
        text = "[10.0][S01]西暦[2024]年のこと[15.0][16.5][S02]はい"
        assert moss.latest_segment_start(text) == 16.5

    def test_no_segment_start(self):
        assert moss.latest_segment_start("西暦[2024]年") is None


class TestVramPeaks:
    def test_log_shows_allocated_and_reserved_peaks(self, monkeypatch):
        # #326：保留的峰值（評測的峰值顯存）遠大於配置的峰值時，多出來的是配置器留著沒用的顯存；
        # log 兩個都寫，才分得出來
        gib = 2 ** 30
        cuda = SimpleNamespace(max_memory_allocated=lambda device: int(6.9 * gib),
                               max_memory_reserved=lambda device: int(18.98 * gib))
        monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))

        assert moss._vram_peaks(FIRST_GPU) == "顯存峰值：配置 6.90 GiB、保留 18.98 GiB"


class TestIdleVramRelease:
    """生成中每 256 個 token 看一次，閒置的顯存超過 1 GiB 就還給驅動（#326）。"""

    @pytest.fixture
    def cuda(self, monkeypatch):
        gib = 2 ** 30
        cuda = SimpleNamespace(allocated=6 * gib, reserved=6 * gib, emptied=0)
        cuda.memory_allocated = lambda device: cuda.allocated
        cuda.memory_reserved = lambda device: cuda.reserved

        def empty_cache():
            cuda.emptied += 1
            cuda.reserved = cuda.allocated

        cuda.empty_cache = empty_cache
        monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
        return cuda

    def generate(self, release, tokens: int) -> list[bool]:
        return [release(None, None) for _ in range(tokens)]

    def test_never_stops_generation(self, cuda):
        cuda.reserved += 5 * 2 ** 30
        assert not any(self.generate(moss._IdleVramRelease(FIRST_GPU), 1024))

    def test_releases_idle_memory_over_1_gib_every_256_tokens(self, cuda):
        # KV cache 變長留下 3 GiB 空著的區段：到第 256 個 token 才看，還回去之後到第 512 個又看一次
        release = moss._IdleVramRelease(FIRST_GPU)
        cuda.reserved += 3 * 2 ** 30
        self.generate(release, 255)
        assert cuda.emptied == 0
        self.generate(release, 1)
        assert (cuda.emptied, release.releases) == (1, 1)
        cuda.reserved += 3 * 2 ** 30
        self.generate(release, 256)
        assert (cuda.emptied, release.releases) == (2, 2)

    def test_keeps_up_to_1_gib_idle(self, cuda):
        # 1 GiB 以內的閒置顯存留給下一步重用，不必每次都向驅動要
        cuda.reserved += 2 ** 30
        release = moss._IdleVramRelease(FIRST_GPU)
        self.generate(release, 1024)
        assert (cuda.emptied, release.releases) == (0, 0)


class TestMaxSinglePassSeconds:
    @pytest.fixture(autouse=True)
    def _settings(self, monkeypatch):
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=4200.0))

    def test_16gb_card_uses_setting_cap(self, monkeypatch):
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 15.99)
        assert moss.max_single_pass_seconds(FIRST_GPU) == 4200.0

    def test_smaller_card_is_limited_by_vram(self, monkeypatch):
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 8.0)
        seconds = moss.max_single_pass_seconds(FIRST_GPU)
        assert 1500 < seconds < 2000

    def test_tiny_card_keeps_floor(self, monkeypatch):
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 4.0)
        assert moss.max_single_pass_seconds(FIRST_GPU) == 300.0

    def test_no_gpu_falls_back_to_setting(self, monkeypatch):
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: None)
        assert moss.max_single_pass_seconds(FIRST_GPU) == 4200.0

    def test_user_setting_below_vram_floor_is_honored(self, monkeypatch):
        # 300 秒下限只套用在顯存估算，使用者明確設的值照用
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=180.0))
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 4.0)
        assert moss.max_single_pass_seconds(FIRST_GPU) == 180.0

    def test_zero_setting_disables_splitting(self, monkeypatch):
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=0.0))
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 15.99)
        assert moss.max_single_pass_seconds(FIRST_GPU) == 0.0

    def test_context_budget_caps_large_settings(self, monkeypatch):
        # 大顯卡＋調高設定時，上下文（prompt＋預留生成 ≤ 131072 token）才是上限
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=20000.0))
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 80.0)
        seconds = moss.max_single_pass_seconds(FIRST_GPU)
        prompt = seconds * (moss.AUDIO_TOKENS_PER_SECOND + moss.MARKER_TOKENS_PER_SECOND)
        assert 5000 < seconds < 6000
        assert prompt + seconds * 8 <= moss.MAX_LENGTH


# ─── 權重對照 ────────────────────────────────────────────────────────────

class TestWeights:
    def test_default_model_needs_moss_the_aligner_and_the_speaker_embedding(self):
        # CAM++ 在分段轉錄時對齊各段的說話者編號（#93）
        assert weights.DEFAULT_LOCAL_MODEL == weights.MOSS_ALIGN
        assert weights.REQUIRED_REPOS == (
            weights.MOSS_MODEL_ID, weights.ALIGNER_MODEL_ID, weights.CAMPPLUS_MODEL_ID)

    def test_repos_per_model(self):
        assert weights.ASR_MODEL_ID in weights.repos_for_model(weights.MOSS_QWEN)
        assert weights.DIARIZATION_MODEL_ID in weights.repos_for_model(weights.VIBEVOICE_QWEN)
        assert weights.repos_for_model("unknown") == weights.REQUIRED_REPOS
        assert weights.repos_for_model(None) == weights.REQUIRED_REPOS

    def test_all_repos_is_deduplicated_union(self):
        assert len(weights.ALL_REPOS) == len(set(weights.ALL_REPOS)) == 5

    def test_is_moss_model(self):
        assert weights.is_moss_model(weights.MOSS_ALIGN)
        assert weights.is_moss_model(weights.MOSS_QWEN)
        assert not weights.is_moss_model(weights.VIBEVOICE_QWEN)

    @pytest.mark.parametrize("model", [None, "", "vibevoice", "no-such-model"])
    def test_unknown_names_normalize_to_default(self, model):
        # 分流、切段門檻、權重檢查都要對同一個模型做決定
        assert weights.normalize_model(model) == weights.DEFAULT_LOCAL_MODEL
        assert weights.is_moss_model(model)

    def test_ensure_local_ready_reports_missing_for_selected_model(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpu", lambda: weights.Gpu("GPU", 16.0, True))
        monkeypatch.setattr(weights, "repo_is_ready",
                            lambda repo: repo != weights.ASR_MODEL_ID)
        weights.ensure_local_ready(weights.MOSS_ALIGN)  # 預設模型不需要 Qwen3-ASR
        with pytest.raises(ValueError, match="Qwen3-ASR-1.7B"):
            weights.ensure_local_ready(weights.MOSS_QWEN)

    @staticmethod
    def _snapshot(folder, present=None):
        shards = ("model-1.safetensors", "model-2.safetensors")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "config.json").write_text("{}")
        (folder / "model.safetensors.index.json").write_text(
            json.dumps({"weight_map": {str(i): s for i, s in enumerate(shards)}}))
        for name in (shards if present is None else present):
            (folder / name).write_bytes(b"x")
        return folder

    @staticmethod
    def _fake_hub(monkeypatch, local, online=None):
        """離線查詢回傳 local（None＝沒快取），線上下載回傳 online（None＝連不上）。"""
        import huggingface_hub
        calls = []

        def fake(repo_id, revision=None, local_files_only=False, **kwargs):
            calls.append((repo_id, revision, local_files_only))
            if local_files_only:
                if local is None:
                    raise FileNotFoundError("not cached")
                return str(local)
            if online is None:
                raise OSError("offline")
            return str(online)

        monkeypatch.setattr(huggingface_hub, "snapshot_download", fake)
        return calls

    def test_complete_local_snapshot_stays_offline(self, monkeypatch, tmp_path):
        snap = self._snapshot(tmp_path / "snap")
        calls = self._fake_hub(monkeypatch, snap, online=None)
        assert weights.repo_is_ready(weights.MOSS_MODEL_ID)
        assert weights.resolve_repo(weights.MOSS_MODEL_ID) == str(snap)
        # 只做離線查詢，且帶釘住的 revision
        assert calls and all(local_only for _, _, local_only in calls)
        assert calls[0][1] == weights.REPO_REVISIONS[weights.MOSS_MODEL_ID]

    def test_partial_snapshot_is_completed_online(self, monkeypatch, tmp_path):
        # 中斷的下載：config 與索引在，但缺一個權重分片
        partial = self._snapshot(tmp_path / "partial", present=["model-1.safetensors"])
        done = self._snapshot(tmp_path / "done")
        calls = self._fake_hub(monkeypatch, partial, online=done)
        assert not weights.repo_is_ready(weights.ALIGNER_MODEL_ID)
        assert weights.resolve_repo(weights.ALIGNER_MODEL_ID) == str(done)
        assert calls[-1] == (weights.ALIGNER_MODEL_ID,
                             weights.REPO_REVISIONS[weights.ALIGNER_MODEL_ID], False)

    def test_missing_and_offline_raises_instead_of_unpinned_fallback(self, monkeypatch):
        # 不退回 from_pretrained(repo_id)——那會載入未釘住的最新版
        self._fake_hub(monkeypatch, None, online=None)
        with pytest.raises(OSError):
            weights.resolve_repo(weights.ALIGNER_MODEL_ID)

    def test_load_pretrained_repairs_missing_small_files(self, monkeypatch, tmp_path):
        # 權重齊全但缺 tokenizer：本機路徑載入失敗 → 線上補齊後重試
        snap = self._snapshot(tmp_path / "snap")
        repaired = self._snapshot(tmp_path / "repaired")
        self._fake_hub(monkeypatch, snap, online=repaired)
        tried = []

        def loader(path):
            tried.append(path)
            if path == str(snap):
                raise OSError("tokenizer.json not found")
            return "loaded"

        assert weights.load_pretrained(weights.ALIGNER_MODEL_ID, loader) == "loaded"
        assert tried == [str(snap), str(repaired)]

    def test_load_pretrained_keeps_original_error_when_repair_fails(self, monkeypatch, tmp_path):
        # 離線時補齊失敗：拋出原本的載入錯誤，不讓網路錯誤蓋掉真正的原因
        snap = self._snapshot(tmp_path / "snap")
        self._fake_hub(monkeypatch, snap, online=None)

        def loader(path):
            raise OSError("[WinError 1455] paging file is too small")

        with pytest.raises(OSError, match="WinError 1455"):
            weights.load_pretrained(weights.ALIGNER_MODEL_ID, loader)

    def test_notice_only_when_weights_missing(self, monkeypatch):
        messages = []
        monkeypatch.setattr(weights, "repo_is_ready", lambda repo: repo == weights.MOSS_MODEL_ID)
        weights.notice_if_missing(weights.MOSS_MODEL_ID, "MOSS", messages.append)
        weights.notice_if_missing(weights.ALIGNER_MODEL_ID, "Qwen3-ForcedAligner", messages.append)
        assert messages == ["本機模型：首次使用，下載 Qwen3-ForcedAligner 權重（約 1.9 GB）..."]

    def test_load_pretrained_does_not_retry_other_errors(self, monkeypatch, tmp_path):
        snap = self._snapshot(tmp_path / "snap")
        calls = self._fake_hub(monkeypatch, snap, online=snap)

        def loader(path):
            raise RuntimeError("CUDA out of memory")

        with pytest.raises(RuntimeError):
            weights.load_pretrained(weights.ALIGNER_MODEL_ID, loader)
        assert all(local_only for _, _, local_only in calls)

    def test_snapshot_without_weights_is_not_ready(self, monkeypatch, tmp_path):
        folder = tmp_path / "s"
        folder.mkdir()
        (folder / "config.json").write_text("{}")
        self._fake_hub(monkeypatch, folder)
        assert not weights.repo_is_ready(weights.ALIGNER_MODEL_ID)

    def test_single_file_weights_are_ready(self, monkeypatch, tmp_path):
        folder = tmp_path / "s"
        folder.mkdir()
        (folder / "config.json").write_text("{}")
        (folder / "model.safetensors").write_bytes(b"x")
        self._fake_hub(monkeypatch, folder)
        assert weights.repo_is_ready(weights.ALIGNER_MODEL_ID)

    def test_speaker_embedding_is_ready_with_its_weights_file(self, monkeypatch, tmp_path):
        # CAM++ 不是 transformers 格式（沒有 config.json 與 safetensors）：看它的權重檔在不在
        folder = tmp_path / "s"
        folder.mkdir()
        (folder / "config.yaml").write_text("model: CAMPPlus")
        self._fake_hub(monkeypatch, folder)
        assert not weights.repo_is_ready(weights.CAMPPLUS_MODEL_ID)
        (folder / "campplus_cn_common.bin").write_bytes(b"x")
        assert weights.repo_is_ready(weights.CAMPPLUS_MODEL_ID)

    def test_ensure_local_ready_requires_gpu(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpu", lambda: weights.NO_GPU)
        with pytest.raises(ValueError, match="NVIDIA 顯卡"):
            weights.ensure_local_ready()

    def test_ensure_local_ready_rejects_a_card_torch_does_not_support(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpu",
                            lambda: weights.Gpu("NVIDIA GeForce GTX 980", 4.0, False))
        monkeypatch.setattr(weights, "repo_is_ready", lambda repo: True)
        with pytest.raises(ValueError, match="PyTorch 不支援這張顯卡（NVIDIA GeForce GTX 980）"):
            weights.ensure_local_ready()



class TestVramNotice:
    """顯卡記憶體低於最低需求（12 GB）只提示、不擋（#11 Q2）。"""

    @pytest.mark.parametrize("vram_gb", [16.0, 24.0, 12.0, 11.99])
    def test_minimum_or_more_has_no_notice(self, vram_gb):
        assert weights.vram_notice(vram_gb, 3135.0) is None

    @pytest.mark.parametrize("vram_gb", [8.0, 10.0, 10.8])
    def test_8_to_12_gb_is_unverified(self, vram_gb):
        notice = weights.vram_notice(vram_gb, 1533.0)
        assert f"{round(vram_gb)} GB 沒有測過" in notice
        assert "約 26 分鐘一段" in notice
        assert "改用 Gemini" not in notice

    def test_below_8_gb_warns_it_may_be_slow(self):
        notice = weights.vram_notice(6.0, 733.0)
        assert "低於 8 GB" in notice and "可能很慢" in notice
        assert "約 12 分鐘一段" in notice
        assert "建議改用 Gemini" in notice

    def test_no_chunk_length_when_splitting_is_off(self):
        assert "分鐘一段" not in weights.vram_notice(8.0, 0.0)

    def test_local_provider_uses_the_chunk_length_of_this_card(self, monkeypatch):
        # 和轉錄時一樣依這張顯卡收斂：8 GB 的卡約 26 分鐘一段（設定的上限是 70 分鐘）
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=4200.0))
        monkeypatch.setattr(weights, "detect_gpu", lambda: weights.Gpu("GPU", 8.0, True))
        assert "約 26 分鐘一段" in vram_notice("moss-align")

    @pytest.mark.parametrize("gpu", [weights.NO_GPU,
                                     weights.Gpu("NVIDIA GeForce GTX 980", 4.0, False)])
    def test_no_notice_without_a_usable_card(self, monkeypatch, gpu):
        # 不能用的原因另外說（沒有顯卡、顯卡不支援），不再疊一段記憶體提示
        monkeypatch.setattr(weights, "detect_gpu", lambda: gpu)
        assert vram_notice("moss-align") is None

# 免安裝版的 torch 2.8.0+cu128（Windows）實際回報的 torch.cuda.get_arch_list()：在 Wade 的電腦上
# 量的（2026-10-30，#240）。沒有 PTX（compute_XY）
CU128_ARCHES = ["sm_61", "sm_70", "sm_75", "sm_80", "sm_86", "sm_90", "sm_100", "sm_120"]


class TestArchSupported:
    @pytest.mark.parametrize("capability", [
        (6, 1),   # GTX 10 系列（Pascal）
        (7, 5),   # RTX 20 系列、GTX 16 系列（Turing）
        (8, 6),   # RTX 30 系列（Ampere）
        (8, 9),   # RTX 40 系列（Ada）：沒有 sm_89，跑同一代的 sm_86；RTX 4080 SUPER 實測支援
        (12, 0),  # RTX 50 系列（Blackwell）
    ])
    def test_cards_the_cu128_build_runs(self, capability):
        assert weights.arch_supported(capability, CU128_ARCHES)

    @pytest.mark.parametrize("capability", [
        (5, 2),   # GTX 900 系列（Maxwell）
        (6, 0),   # Tesla P100：同一代，但次版號比 sm_61 低
        (13, 0),  # 比清單新一代的卡：清單沒有 PTX 可以即時編譯
    ])
    def test_cards_the_cu128_build_does_not_run(self, capability):
        assert not weights.arch_supported(capability, CU128_ARCHES)

    def test_ptx_runs_on_newer_cards(self):
        # compute_120 的 PTX 可以在 12.0 以上的卡即時編譯，比它舊的卡不行
        assert weights.arch_supported((13, 0), ["sm_120", "compute_120"])
        assert not weights.arch_supported((8, 6), ["compute_120"])

    def test_newer_minor_version_needs_the_same_generation(self):
        # sm_86 跑不了 8.0 的卡：同一代只往次版號高的卡相容
        assert not weights.arch_supported((8, 0), ["sm_86"])

    def test_family_specific_variants_are_skipped(self):
        assert weights.arch_supported((9, 0), ["sm_90a", "sm_90"])
        assert not weights.arch_supported((9, 0), ["sm_90a"])

    def test_unknown_arch_list_does_not_block(self):
        assert weights.arch_supported((6, 1), [])


# ─── MOSS 執行 ────────────────────────────────────────────────────────────

MOSS_SEGMENTS = [
    {"Start": 0.5, "End": 2.0, "Speaker": 0, "Content": "おはよう。"},
    {"Start": 3.0, "End": 4.5, "Speaker": 1, "Content": "  "},
]


def _progress(cancelled: bool) -> ProgressAndCancel:
    return ProgressAndCancel(report=lambda text: None, cancel_requested=lambda: cancelled)


class TestRunMoss:
    @pytest.fixture(autouse=True)
    def _no_transformers(self, monkeypatch):
        # 真的 StoppingCriteria 需要匯入 transformers（torch 已被 mock）；這裡只測取消檢查
        monkeypatch.setattr(asr, "_make_cancel_stopping_criteria", lambda progress: None)

    def test_cancel_after_generate_raises(self, monkeypatch):
        monkeypatch.setattr(moss, "transcribe",
                            lambda wav, device, stopping_criteria=None, status_callback=None:
                            moss.MossOutput(list(MOSS_SEGMENTS), "raw", None))
        with pytest.raises(TranscriptionCancelledError):
            asr._run_moss(Path("x.wav"), _progress(cancelled=True), FIRST_GPU)

    @pytest.mark.parametrize("covered, truncated", [(None, False), (2.0, False), (2.0, True)])
    def test_returns_segments_and_where_it_is_covered_until(self, monkeypatch, covered, truncated):
        output = moss.MossOutput(list(MOSS_SEGMENTS), "raw", covered, truncated=truncated)
        monkeypatch.setattr(moss, "transcribe",
                            lambda wav, device, stopping_criteria=None, status_callback=None: output)
        assert asr._run_moss(Path("x.wav"), _progress(cancelled=False), FIRST_GPU) == output


class TestNothingTranscribed:
    """本機的模型沒有轉錄出任何內容（空段，#327）：算轉完、沒有片段，寫明原因與錯誤碼。分段轉錄時其他段
    照樣保留、整個任務都沒有片段才失敗，見 tests/integration/test_provider_seam.py 的 TestEmptyChunk。"""

    @pytest.fixture
    def aligned(self, monkeypatch, tmp_path):
        """不跑 ffmpeg 與對齊器；回傳每次送去強制對齊的片段。"""
        wav = tmp_path / "in_mono16k.wav"
        wav.write_bytes(b"")
        monkeypatch.setattr(asr, "_to_mono", lambda path, rate: wav)
        calls = []
        monkeypatch.setattr(asr, "_align_with_fallback",
                            lambda wav, entries, progress, device: calls.append(list(entries)))
        return calls

    @staticmethod
    def _transcribe(monkeypatch, segments, covered, truncated=False):
        output = moss.MossOutput(segments, "", covered, truncated=truncated)
        monkeypatch.setattr(asr, "_run_moss", lambda wav, progress, device: output)
        return asr.transcribe_with_local_models(Path("in.wav"), "zh", _progress(cancelled=False),
                                                device=FIRST_GPU)

    def test_no_segment_is_a_success_without_segments(self, monkeypatch, aligned):
        # MOSS 回報轉到了 907.3 秒（只有說話者標籤的段丟掉之後，#325）：照樣交給分段轉錄決定要不要接續
        result = self._transcribe(monkeypatch, [], 907.3)

        assert result["success"] is True
        assert result["segments"] == []
        assert (result["error_code"], result["text"]) == (
            ErrorCode.NO_TRANSCRIPT, "本機的模型沒有轉錄出任何內容")
        assert result["covered_until"] == 907.3
        # 只有說話者標籤的段不是截斷，掉尾照樣要一分鐘的聲音（#326）
        assert result["truncated"] is False
        # 沒有片段時不載入對齊器
        assert aligned == []

    def test_truncated_output_is_passed_on(self, monkeypatch, aligned):
        # MOSS 用完生成預算：擔保點連同「輸出被截斷」交給分段轉錄，擔保點之後還有聲音就接續（#326）
        result = self._transcribe(monkeypatch, [MOSS_SEGMENTS[0]], 1815.6, truncated=True)

        assert (result["covered_until"], result["truncated"]) == (1815.6, True)

    def test_segments_are_aligned_and_returned_without_a_reason(self, monkeypatch, aligned):
        result = self._transcribe(monkeypatch, [MOSS_SEGMENTS[0]], None)

        assert result["success"] is True
        assert [s["text"] for s in result["segments"]] == ["おはよう。"]
        assert (result["error_code"], result["text"]) == (None, "")
        assert len(aligned) == 1


class TestSpeakerProbsInTheResult:
    """MOSS 每一段的說話者機率照片段的說話者編號（S0、S1…）交給分段轉錄（app.transcription.speaker_confidence）。"""

    @pytest.fixture(autouse=True)
    def _no_ffmpeg_or_aligner(self, monkeypatch, tmp_path):
        wav = tmp_path / "in_mono16k.wav"
        wav.write_bytes(b"")
        monkeypatch.setattr(asr, "_to_mono", lambda path, rate: wav)
        monkeypatch.setattr(asr, "_align_with_fallback", lambda wav, entries, progress, device: None)

    def test_probabilities_use_the_segments_speaker_numbers(self, monkeypatch):
        segments = [{"Start": 0.5, "End": 2.0, "Speaker": 0, "Content": "おはよう。", "SpeakerProbs": {0: 0.7, 1: 0.3}},
                    {"Start": 3.0, "End": 4.0, "Speaker": 1, "Content": "はい", "SpeakerProbs": None},
                    {"Start": 5.0, "End": 6.0, "Speaker": 1, "Content": "うん"}]
        monkeypatch.setattr(asr, "_run_moss", lambda wav, progress, device: moss.MossOutput(segments, "", None))

        result = asr.transcribe_with_local_models(Path("in.wav"), "ja", _progress(cancelled=False),
                                                  device=FIRST_GPU)

        # 沒有說話者機率的片段不帶這一欄
        assert [(s["speaker"], s.get("speaker_probs", "沒有")) for s in result["segments"]] == [
            ("S0", {"S0": 0.7, "S1": 0.3}), ("S1", "沒有"), ("S1", "沒有")]


# ─── 模型能力 ────────────────────────────────────────────────────────────

class TestLocalCapabilities:
    """registry 列的是不碰顯卡的上限；轉接器只在要轉錄的行程建立，單次長度再依顯存收斂。"""

    @pytest.fixture(autouse=True)
    def _setting_and_small_card(self, monkeypatch):
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=4200.0))
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 8.0)

    def _declared(self):
        return local_provider.capabilities()

    def test_lists_every_local_model(self):
        assert set(self._declared()) == set(weights.MODEL_REPOS)

    def test_moss_models_declare_the_setting_limit_whatever_the_card(self):
        caps = self._declared()
        assert caps["moss-align"].single_pass_seconds == 4200.0
        assert caps["moss-qwen3-asr"].single_pass_seconds == 4200.0

    def test_adapter_narrows_moss_single_pass_by_vram(self, monkeypatch):
        monkeypatch.setattr(weights, "ensure_local_ready", lambda model: None)

        caps = local_provider("moss-align").capabilities()

        # 8 GB 卡約 26 分；其餘模型能力照宣告的
        assert 1500 < caps["moss-align"].single_pass_seconds < 2000
        assert caps["moss-align"].accepts_prompt is False

    def test_vibevoice_uses_global_split_threshold(self):
        expected = get_settings().long_audio_split_threshold_seconds
        assert self._declared()["vibevoice-qwen3-asr"].single_pass_seconds == expected

    def test_runs_on_gpu_queue_and_cannot_be_terminated_or_split_retried(self):
        for caps in self._declared().values():
            assert caps.queue == "local_asr"
            assert not caps.can_terminate
            assert not caps.split_retry_on_failure

    def test_moss_models_are_continued_vibevoice_is_not(self):
        # MOSS 約輸出 16k token 就停（#94），從停下的地方附近接續；舊版的 VibeVoice 不接續
        caps = self._declared()
        assert caps["moss-align"].continuation
        assert caps["moss-qwen3-asr"].continuation
        assert not caps["vibevoice-qwen3-asr"].continuation


class TestLocalReadiness:
    def test_missing_gpu_fails_before_any_transcription(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpu", lambda: weights.NO_GPU)
        with pytest.raises(ValueError, match="NVIDIA 顯卡"):
            LocalProvider("moss-align")

    def test_missing_weights_of_selected_model_fail(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpu", lambda: weights.Gpu("GPU", 16.0, True))
        monkeypatch.setattr(weights, "repo_is_ready", lambda repo: repo != weights.ASR_MODEL_ID)
        LocalProvider("moss-align")  # 不需要 Qwen3-ASR
        with pytest.raises(ValueError, match=weights.ASR_MODEL_ID):
            LocalProvider("moss-qwen3-asr")
