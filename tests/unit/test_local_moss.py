import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.config import get_settings
from app.core.error_codes import ErrorCode
from app.exceptions import TranscriptionCancelledError
from app.provider.base import ProgressAndCancel
from app.transcription.local import asr, device_menu, moss, weights
from app.transcription.local.device import gpu
from app.transcription.local.provider import LocalProvider, local_provider, vram_notice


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
        text = "[10.0][S01]請看第[3]章的內容[15.2][16.0][S02]好[17.5]"
        assert moss.parse_output(text) == [
            {"Start": 10.0, "End": 15.2, "Speaker": 0, "Content": "請看第[3]章的內容"},
            {"Start": 16.0, "End": 17.5, "Speaker": 1, "Content": "好"},
        ]

    def test_adjacent_numeric_brackets_inside_text_do_not_end_segment(self):
        text = "[10.0][S01]請看第[3][4]章[15.2][16.0][S02]好[17.5]"
        assert [s["Content"] for s in moss.parse_output(text)] == ["請看第[3][4]章", "好"]

    def test_truncated_last_segment_is_dropped(self):
        segs = moss.parse_output("[0.0][S01]完整[1.0][2.0][S01]被截斷的")
        assert [s["Content"] for s in segs] == ["完整"]

    @pytest.mark.parametrize("cut_off", ["[4.5", "[4.50]", "[4.50][", "[4.50][S0", "[4.50][S01]"],
                             ids=["half-a-time", "next-start", "half-a-tag", "no-tag-end", "tag"])
    def test_output_cut_off_inside_the_next_start_keeps_the_complete_last_segment(self, cut_off):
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
        assert moss.parse_output("[0.00]全部的文字都在這裡[115.30]") == [
            {"Start": 0.0, "End": 115.3, "Speaker": 0, "Content": "全部的文字都在這裡"},
        ]

    def test_numeric_brackets_inside_untagged_text_do_not_end_segment(self):
        text = "[10.0]請看第[3]章的內容[15.2][16.0]好[17.5]"
        assert moss.parse_output(text) == [
            {"Start": 10.0, "End": 15.2, "Speaker": 0, "Content": "請看第[3]章的內容"},
            {"Start": 16.0, "End": 17.5, "Speaker": 0, "Content": "好"},
        ]


def digits(**probabilities: float) -> list[float]:
    return [probabilities.get(f"d{d}", 0.0) for d in range(10)]


def generate(tokens: list[str], steps: list[list[float]]) -> moss.SpeakerTagReader:
    reader = moss.SpeakerTagReader()
    remaining = list(steps)
    for token in tokens:
        if reader.wants_probabilities:
            reader.record(remaining.pop(0) if remaining else digits())
        reader.push(token)
    assert not remaining, "給的機率比要的多"
    return reader


ONE_SEGMENT = ["[", "0", ".", "4", "8", "][", "S", "0", "1", "]", "你好", "[", "1", ".", "2", "0", "]"]


class TestSpeakerTagReader:
    def test_reads_the_number_and_multiplies_the_probability_of_each_digit(self):
        reader = generate(ONE_SEGMENT, [digits(d0=0.99, d1=0.01), digits(d1=0.7, d2=0.25, d3=0.05),
                                        digits()])
        [tag] = reader.tags
        assert tag.number == 1
        assert tag.probabilities == pytest.approx({1: 0.99 * 0.7, 2: 0.99 * 0.25, 3: 0.99 * 0.05})

    def test_other_numbers_below_the_floor_are_left_out(self):
        reader = generate(ONE_SEGMENT, [digits(d0=1.0), digits(d1=0.9995, d2=0.0005), digits()])
        assert reader.tags[0].probabilities == pytest.approx({1: 0.9995})

    def test_two_digit_numbers(self):
        tokens = ["[", "3", ".", "0", "0", "][", "S", "1", "2", "]", "好", "[", "4", ".", "0", "0", "]"]
        reader = generate(tokens, [digits(d1=0.9, d0=0.1), digits(d2=0.8, d0=0.2), digits()])
        assert reader.tags[0].number == 12
        assert reader.tags[0].probabilities == pytest.approx({12: 0.72, 10: 0.18})

    def test_closing_bracket_glued_to_the_text_ends_the_tag(self):
        tokens = ["[", "0", ".", "5", "0", "][", "S", "0", "2", "]O", "K", "[", "1", ".", "0", "0", "]"]
        reader = generate(tokens, [digits(d0=1.0), digits(d2=0.6, d1=0.4), digits()])
        assert [(t.number, t.probabilities) for t in reader.tags] == [(2, pytest.approx({2: 0.6, 1: 0.4}))]

    def test_timestamps_and_other_brackets_are_not_speaker_tags(self):
        tokens = ["[", "1", ".", "2", "0", "]", "看", "[S", "ome", "]", "[", "3", "]"]
        reader = moss.SpeakerTagReader()
        asked = []
        for token in tokens:
            asked.append(reader.wants_probabilities)
            if reader.wants_probabilities:
                reader.record(digits(d1=1.0))
            reader.push(token)
        assert reader.tags == []
        assert asked == [False] * 8 + [True] + [False] * 4

    def test_repeated_tags_are_read_one_by_one(self):
        tokens = ["][", "S", "0", "1", "][", "S", "0", "1", "][", "1", "4", "6", ".", "3", "0", "]"]
        reader = generate(tokens, [digits(d0=1.0), digits(d1=1.0), digits(),
                                   digits(d0=1.0), digits(d1=0.5, d2=0.5), digits()])
        assert [(t.number, t.probabilities) for t in reader.tags] == [
            (1, pytest.approx({1: 1.0})), (1, pytest.approx({1: 0.5, 2: 0.5}))]

    def test_tag_cut_off_before_its_closing_bracket_is_not_read(self):
        reader = generate(["][", "S", "0", "1"], [digits(d0=1.0), digits(d1=1.0)])
        assert reader.tags == []

    def test_tag_without_probabilities_is_read_without_them(self):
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
        asked = iter([digits(d0=1.0), digits(d1=0.8, d2=0.2), digits()])
        tags = run_generate(recorder, [7, 8, 9], ONE_TAG_IDS, lambda: next(asked))
        assert recorder.digit_ids == list(range(15, 25))
        assert tags == [moss.SpeakerTag(1, pytest.approx({1: 0.8, 2: 0.2}))]
        assert next(asked, None) is None
        assert tokenizer.decoded == ONE_TAG_IDS

    def test_tokens_are_decoded_once(self):
        tokenizer = FakeTokenizer()
        recorder = moss._SpeakerTagRecorder(tokenizer)
        run_generate(recorder, [7], [58, 15, 13, 15, 60, 58, 15, 13, 15, 60], digits)  # 「[0.0][0.0]」
        assert sorted(tokenizer.decoded) == [13, 15, 58, 60]

    def test_an_error_while_recording_leaves_the_transcription_alone(self, app_log):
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
    def test_each_segment_gets_the_probabilities_of_its_own_tag(self):
        text = "[0.48][S01]こんにちは[1.66][12.26][S02]元気？[13.81]"
        tags = [moss.SpeakerTag(1, {1: 0.9, 2: 0.1}), moss.SpeakerTag(2, {2: 0.6, 1: 0.4})]
        assert moss._parse(text, tags).segments == [
            {"Start": 0.48, "End": 1.66, "Speaker": 0, "Content": "こんにちは", "SpeakerProbs": {0: 0.9, 1: 0.1}},
            {"Start": 12.26, "End": 13.81, "Speaker": 1, "Content": "元気？", "SpeakerProbs": {1: 0.6, 0: 0.4}},
        ]

    def test_dropped_segments_do_not_shift_the_rest(self):
        text = "[0.48][S01]開會前[1.66][145.80][S01][S01][146.30][1440.14][S02]早安[1442.00]"
        tags = [moss.SpeakerTag(1, {1: 0.99}), moss.SpeakerTag(1, {1: 0.5}), moss.SpeakerTag(1, {1: 0.4}),
                moss.SpeakerTag(2, {2: 0.7, 1: 0.3})]
        segments = moss._parse(text, tags).segments
        assert [(s["Content"], s["SpeakerProbs"]) for s in segments] == [
            ("開會前", {0: 0.99}), ("早安", {1: 0.7, 0: 0.3})]

    def test_tags_that_do_not_match_the_output_give_no_probabilities(self):
        text = "[0.48][S01]こんにちは[1.66][12.26][S02]元気？[13.81]"
        for tags in ([moss.SpeakerTag(1, {1: 0.9})],
                     [moss.SpeakerTag(1, {1: 0.9}), moss.SpeakerTag(3, {3: 0.6})]):
            assert [s["SpeakerProbs"] for s in moss._parse(text, tags).segments] == [None, None]

    def test_pieces_without_their_own_tag_have_no_probabilities(self):
        text = "[0.00]開頭[1.00][2.00][S02]甲[3.00][4.00]乙[5.00]"
        segments = moss._parse(text, [moss.SpeakerTag(2, {2: 0.8, 1: 0.2})]).segments
        assert [(s["Content"], s["Speaker"], s["SpeakerProbs"]) for s in segments] == [
            ("開頭", 0, None), ("甲", 1, {1: 0.8, 0: 0.2}), ("乙", 1, None)]

    def test_tag_without_probabilities_gives_none(self):
        segments = moss._parse("[0.48][S01]好[1.00]", [moss.SpeakerTag(1, {})]).segments
        assert segments[0]["SpeakerProbs"] is None

    def test_parse_output_has_no_probabilities(self):
        assert "SpeakerProbs" not in moss.parse_output("[0.48][S01]好[1.00]")[0]


SEVEN = [{"Start": float(i), "End": float(i) + 0.5, "Speaker": 0, "Content": "x"} for i in range(7)]


class TestCoveredUntil:
    @pytest.mark.parametrize("generated_tokens", [900, 16_341, 22_654],
                             ids=["short", "stopped-by-itself-at-16k", "past-16k"])
    def test_output_that_ends_normally_reports_nothing(self, generated_tokens):
        assert moss.covered_until(SEVEN, incomplete=False, generated_tokens=generated_tokens,
                                  max_new_tokens=38_000) is None

    @pytest.mark.parametrize("generated_tokens, max_new_tokens, incomplete", [
        (5000, 5000, False),
        (900, 5000, True),
    ], ids=["budget-used-up", "cut-off"])
    def test_signs_of_stopping_early_report_the_latest_end_of_the_last_five(
            self, generated_tokens, max_new_tokens, incomplete):
        segments = [*SEVEN[:5], {**SEVEN[5], "End": 9.0}, SEVEN[6]]
        assert moss.covered_until(segments, incomplete=incomplete, generated_tokens=generated_tokens,
                                  max_new_tokens=max_new_tokens) == 9.0

    def test_stopping_early_without_any_segment_covers_nothing(self):
        assert moss.covered_until([], incomplete=True, generated_tokens=10,
                                  max_new_tokens=5000) == 0.0

    @pytest.mark.parametrize("generated_tokens, max_new_tokens, incomplete", [
        (17_561, 44_224, False),
        (5000, 5000, False),
        (900, 5000, True),
    ], ids=["stopped-by-itself", "budget-used-up", "cut-off"])
    def test_textless_segments_at_the_end_count_as_covered(
            self, generated_tokens, max_new_tokens, incomplete):
        pieces = [*SEVEN, *({"Start": float(i), "End": float(i) + 0.5, "Speaker": 0, "Content": ""}
                            for i in range(7, 12))]
        assert moss.covered_until(pieces, incomplete=incomplete, generated_tokens=generated_tokens,
                                  max_new_tokens=max_new_tokens) == 11.5

    def test_textless_segments_before_the_last_segment_report_nothing(self):
        pieces = [{**SEVEN[0], "Content": ""}, *SEVEN[1:]]
        assert moss.covered_until(pieces, incomplete=False, generated_tokens=900,
                                  max_new_tokens=5000) is None

    def test_parsed_output_keeps_the_textless_segments_for_where_it_got_to(self):
        parsed = moss._parse("[0.48][S01]開會前[1.66][145.80][S01][S01][146.30]"
                             "[146.80][S01][S01][147.30]")
        assert [s["Content"] for s in parsed.segments] == ["開會前"]
        assert moss.covered_until(parsed.pieces, incomplete=False, generated_tokens=900,
                                  max_new_tokens=5000) == 147.3


class TestIsTruncated:
    @pytest.mark.parametrize("incomplete, generated_tokens, expected", [
        (False, 5000, True),
        (True, 900, True),
        (False, 900, False),
    ], ids=["budget-used-up", "cut-off", "ended-normally"])
    def test_truncated_when_budget_is_used_up_or_output_is_cut_off(
            self, incomplete, generated_tokens, expected):
        assert moss.is_truncated(incomplete=incomplete, generated_tokens=generated_tokens,
                                 max_new_tokens=5000) is expected


class TestMaxNewTokens:
    def test_short_audio_keeps_floor(self):
        assert moss.max_new_tokens_for(10) == 2048

    def test_scales_with_duration(self):
        assert moss.max_new_tokens_for(3105) == 3105 * 16 + 1024

    def test_covers_the_densest_speech_measured(self):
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
        gib = 2 ** 30
        cuda = SimpleNamespace(max_memory_allocated=lambda device: int(6.9 * gib),
                               max_memory_reserved=lambda device: int(18.98 * gib))
        monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))

        assert moss._vram_peaks(gpu(0)) == "顯存峰值：配置 6.90 GiB、保留 18.98 GiB"


class TestIdleVramRelease:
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
        assert not any(self.generate(moss._IdleVramRelease(gpu(0)), 1024))

    def test_releases_idle_memory_over_1_gib_every_256_tokens(self, cuda):
        release = moss._IdleVramRelease(gpu(0))
        cuda.reserved += 3 * 2 ** 30
        self.generate(release, 255)
        assert cuda.emptied == 0
        self.generate(release, 1)
        assert (cuda.emptied, release.releases) == (1, 1)
        cuda.reserved += 3 * 2 ** 30
        self.generate(release, 256)
        assert (cuda.emptied, release.releases) == (2, 2)

    def test_keeps_up_to_1_gib_idle(self, cuda):
        cuda.reserved += 2 ** 30
        release = moss._IdleVramRelease(gpu(0))
        self.generate(release, 1024)
        assert (cuda.emptied, release.releases) == (0, 0)


class TestMaxSinglePassSeconds:
    @pytest.fixture(autouse=True)
    def _settings(self, monkeypatch):
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=4200.0))

    def test_16gb_card_uses_setting_cap(self, monkeypatch):
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 15.99)
        assert moss.max_single_pass_seconds(gpu(0)) == 4200.0

    def test_smaller_card_is_limited_by_vram(self, monkeypatch):
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 8.0)
        seconds = moss.max_single_pass_seconds(gpu(0))
        assert 1500 < seconds < 2000

    def test_tiny_card_keeps_floor(self, monkeypatch):
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 4.0)
        assert moss.max_single_pass_seconds(gpu(0)) == 300.0

    def test_no_gpu_falls_back_to_setting(self, monkeypatch):
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: None)
        assert moss.max_single_pass_seconds(gpu(0)) == 4200.0

    def test_user_setting_below_vram_floor_is_honored(self, monkeypatch):
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=180.0))
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 4.0)
        assert moss.max_single_pass_seconds(gpu(0)) == 180.0

    def test_zero_setting_disables_splitting(self, monkeypatch):
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=0.0))
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 15.99)
        assert moss.max_single_pass_seconds(gpu(0)) == 0.0

    def test_context_budget_caps_large_settings(self, monkeypatch):
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=20000.0))
        monkeypatch.setattr(moss, "_total_vram_gib", lambda device: 80.0)
        seconds = moss.max_single_pass_seconds(gpu(0))
        prompt = seconds * (moss.AUDIO_TOKENS_PER_SECOND + moss.MARKER_TOKENS_PER_SECOND)
        assert 5000 < seconds < 6000
        assert prompt + seconds * 8 <= moss.MAX_LENGTH


class TestWeights:
    def test_default_model_needs_moss_the_aligner_and_the_speaker_embedding(self):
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
        assert weights.normalize_model(model) == weights.DEFAULT_LOCAL_MODEL
        assert weights.is_moss_model(model)

    def test_ensure_local_ready_reports_missing_for_selected_model(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpus", lambda: (weights.Gpu("GPU", 16.0, True),))
        monkeypatch.setattr(weights, "repo_is_ready",
                            lambda repo: repo != weights.ASR_MODEL_ID)
        device_menu.ensure_local_ready(weights.MOSS_ALIGN)
        with pytest.raises(ValueError, match="Qwen3-ASR-1.7B"):
            device_menu.ensure_local_ready(weights.MOSS_QWEN)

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
        assert calls and all(local_only for _, _, local_only in calls)
        assert calls[0][1] == weights.REPO_REVISIONS[weights.MOSS_MODEL_ID]

    def test_partial_snapshot_is_completed_online(self, monkeypatch, tmp_path):
        partial = self._snapshot(tmp_path / "partial", present=["model-1.safetensors"])
        done = self._snapshot(tmp_path / "done")
        calls = self._fake_hub(monkeypatch, partial, online=done)
        assert not weights.repo_is_ready(weights.ALIGNER_MODEL_ID)
        assert weights.resolve_repo(weights.ALIGNER_MODEL_ID) == str(done)
        assert calls[-1] == (weights.ALIGNER_MODEL_ID,
                             weights.REPO_REVISIONS[weights.ALIGNER_MODEL_ID], False)

    def test_missing_and_offline_raises_instead_of_unpinned_fallback(self, monkeypatch):
        self._fake_hub(monkeypatch, None, online=None)
        with pytest.raises(OSError):
            weights.resolve_repo(weights.ALIGNER_MODEL_ID)

    def test_load_pretrained_repairs_missing_small_files(self, monkeypatch, tmp_path):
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
        assert messages == ["下載 Qwen3-ForcedAligner 中（約 1.9 GB）"]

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
        folder = tmp_path / "s"
        folder.mkdir()
        (folder / "config.yaml").write_text("model: CAMPPlus")
        self._fake_hub(monkeypatch, folder)
        assert not weights.repo_is_ready(weights.CAMPPLUS_MODEL_ID)
        (folder / "campplus_cn_common.bin").write_bytes(b"x")
        assert weights.repo_is_ready(weights.CAMPPLUS_MODEL_ID)

    def test_ensure_local_ready_requires_gpu(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpus", lambda: weights.NO_GPU)
        with pytest.raises(ValueError, match="NVIDIA 顯卡"):
            device_menu.ensure_local_ready()

    def test_ensure_local_ready_rejects_a_card_torch_does_not_support(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpus",
                            lambda: (weights.Gpu("NVIDIA GeForce GTX 980", 4.0, False),))
        monkeypatch.setattr(weights, "repo_is_ready", lambda repo: True)
        with pytest.raises(ValueError, match="PyTorch 不支援這張顯卡（NVIDIA GeForce GTX 980）"):
            device_menu.ensure_local_ready()



class TestVramNotice:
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
        monkeypatch.setattr(moss, "get_settings",
                            lambda: SimpleNamespace(local_moss_single_pass_max_seconds=4200.0))
        assert "約 26 分鐘一段" in vram_notice("moss-align", weights.Gpu("GPU", 8.0, True))

# 免安裝版的 torch 2.8.0+cu128（Windows）實際回報的 torch.cuda.get_arch_list()
CU128_ARCHES = ["sm_61", "sm_70", "sm_75", "sm_80", "sm_86", "sm_90", "sm_100", "sm_120"]


class TestArchSupported:
    @pytest.mark.parametrize("capability", [
        (6, 1),
        (7, 5),
        (8, 6),
        (8, 9),
        (12, 0),
    ])
    def test_cards_the_cu128_build_runs(self, capability):
        assert weights.arch_supported(capability, CU128_ARCHES)

    @pytest.mark.parametrize("capability", [
        (5, 2),
        (6, 0),
        (13, 0),
    ])
    def test_cards_the_cu128_build_does_not_run(self, capability):
        assert not weights.arch_supported(capability, CU128_ARCHES)

    def test_ptx_runs_on_newer_cards(self):
        assert weights.arch_supported((13, 0), ["sm_120", "compute_120"])
        assert not weights.arch_supported((8, 6), ["compute_120"])

    def test_newer_minor_version_needs_the_same_generation(self):
        assert not weights.arch_supported((8, 0), ["sm_86"])

    def test_family_specific_variants_are_skipped(self):
        assert weights.arch_supported((9, 0), ["sm_90a", "sm_90"])
        assert not weights.arch_supported((9, 0), ["sm_90a"])

    def test_unknown_arch_list_does_not_block(self):
        assert weights.arch_supported((6, 1), [])


MOSS_SEGMENTS = [
    {"Start": 0.5, "End": 2.0, "Speaker": 0, "Content": "おはよう。"},
    {"Start": 3.0, "End": 4.5, "Speaker": 1, "Content": "  "},
]


def _progress(cancelled: bool) -> ProgressAndCancel:
    return ProgressAndCancel(report=lambda text: None, cancel_requested=lambda: cancelled)


class TestRunMoss:
    @pytest.fixture(autouse=True)
    def _no_transformers(self, monkeypatch):
        monkeypatch.setattr(asr, "_make_cancel_stopping_criteria", lambda progress: None)

    def test_cancel_after_generate_raises(self, monkeypatch):
        monkeypatch.setattr(moss, "transcribe",
                            lambda wav, device, stopping_criteria=None, status_callback=None, transcribed_to=None:
                            moss.MossOutput(list(MOSS_SEGMENTS), "raw", None))
        with pytest.raises(TranscriptionCancelledError):
            asr._run_moss(Path("x.wav"), _progress(cancelled=True), gpu(0))

    @pytest.mark.parametrize("covered, truncated", [(None, False), (2.0, False), (2.0, True)])
    def test_returns_segments_and_where_it_is_covered_until(self, monkeypatch, covered, truncated):
        output = moss.MossOutput(list(MOSS_SEGMENTS), "raw", covered, truncated=truncated)
        monkeypatch.setattr(moss, "transcribe",
                            lambda wav, device, stopping_criteria=None, status_callback=None, transcribed_to=None:
                            output)
        assert asr._run_moss(Path("x.wav"), _progress(cancelled=False), gpu(0)) == output


class TestNothingTranscribed:
    @pytest.fixture
    def aligned(self, monkeypatch, tmp_path):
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
                                                device=gpu(0))

    def test_no_segment_is_a_success_without_segments(self, monkeypatch, aligned):
        result = self._transcribe(monkeypatch, [], 907.3)

        assert result["success"] is True
        assert result["segments"] == []
        assert (result["error_code"], result["text"]) == (
            ErrorCode.NO_TRANSCRIPT, "本機的模型沒有轉錄出任何內容")
        assert result["covered_until"] == 907.3
        assert result["truncated"] is False
        assert aligned == []

    def test_truncated_output_is_passed_on(self, monkeypatch, aligned):
        result = self._transcribe(monkeypatch, [MOSS_SEGMENTS[0]], 1815.6, truncated=True)

        assert (result["covered_until"], result["truncated"]) == (1815.6, True)

    def test_segments_are_aligned_and_returned_without_a_reason(self, monkeypatch, aligned):
        result = self._transcribe(monkeypatch, [MOSS_SEGMENTS[0]], None)

        assert result["success"] is True
        assert [s["text"] for s in result["segments"]] == ["おはよう。"]
        assert (result["error_code"], result["text"]) == (None, "")
        assert len(aligned) == 1


class TestSpeakerProbsInTheResult:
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
                                                  device=gpu(0))

        assert [(s["speaker"], s.get("speaker_probs", "沒有")) for s in result["segments"]] == [
            ("S0", {"S0": 0.7, "S1": 0.3}), ("S1", "沒有"), ("S1", "沒有")]


class TestLocalCapabilities:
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
        monkeypatch.setattr(device_menu, "ensure_local_ready", lambda model, device=None: device_menu.DeviceOption(
            "GPU-test", "顯卡｜GPU（8 GB）", gpu(0)))

        caps = local_provider("moss-align").capabilities()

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
        caps = self._declared()
        assert caps["moss-align"].continuation
        assert caps["moss-qwen3-asr"].continuation
        assert not caps["vibevoice-qwen3-asr"].continuation


class TestLocalReadiness:
    def test_missing_gpu_fails_before_any_transcription(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpus", lambda: weights.NO_GPU)
        with pytest.raises(ValueError, match="NVIDIA 顯卡"):
            LocalProvider("moss-align")

    def test_missing_weights_of_selected_model_fail(self, monkeypatch):
        monkeypatch.setattr(weights, "detect_gpus", lambda: (weights.Gpu("GPU", 16.0, True),))
        monkeypatch.setattr(weights, "repo_is_ready", lambda repo: repo != weights.ASR_MODEL_ID)
        LocalProvider("moss-align")
        with pytest.raises(ValueError, match=weights.ASR_MODEL_ID):
            LocalProvider("moss-qwen3-asr")
