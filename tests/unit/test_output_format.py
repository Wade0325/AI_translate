import importlib.util
import json
import random
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app.services import output_format
from app.services.transcription.models import TranscriptionTaskResult

ALIGNER_PARITY = Path(__file__).resolve().parents[1] / "support" / "aligner_parity.py"


def formats(*segments):
    return output_format.for_result(
        TranscriptionTaskResult(success=True, segments=list(segments)))


def lrc_lines(*segments) -> list[str]:
    return formats(*segments).lrc.split("\n")


def words(*items):
    return [{"text": text, "start": start, "end": end} for text, start, end in items]


GREETINGS = [
    {"start": 1.5, "end": 2.8, "speaker": "S0", "text": "おはよう。"},
    {"start": 3.25, "end": 4.0, "speaker": "S1", "text": "こんにちは。"},
    {"start": 3725.5, "end": 3727.0, "speaker": "S0", "text": "またね。"},
]
GREETINGS_LRC = [
    "[00:01.50][S0] おはよう。",
    "[00:03.25][S1] こんにちは。",
    "[62:05.50][S0] またね。",
]


class TestOneLinePerSegment:
    def test_each_segment_is_one_lrc_line_with_its_speaker_label(self):
        assert lrc_lines(*GREETINGS) == GREETINGS_LRC

    def test_lines_are_in_time_order_like_the_stored_segments(self):
        assert lrc_lines(GREETINGS[2], GREETINGS[0], GREETINGS[1]) == GREETINGS_LRC

    @pytest.mark.parametrize("text", [None, "", " \n "])
    def test_segment_without_text_has_no_line(self, text):
        silent = {"start": 2.0, "end": 2.5, "speaker": "S1", "text": text}
        assert lrc_lines(GREETINGS[0], silent, GREETINGS[1]) == GREETINGS_LRC[:2]


class TestLineBreaksInsideSegmentText:
    def test_newline_inside_a_sentence_becomes_a_space(self):
        segment = {"start": 5.0, "end": 7.0, "speaker": "S0", "text": "おはよう\nございます。",
                   "words": words(("おはよう", 5.08, 5.6), ("ございます", 5.8, 6.4))}
        assert formats(segment).lrc == "[00:05.08][S0] おはよう ございます。"

    def test_blank_line_does_not_break_any_format(self):
        segment = {"start": 5.0, "end": 9.0, "speaker": "S0", "text": "おはよう。\n\nこんにちは。"}
        result = formats(segment)
        assert result.lrc == "[00:05.00][S0] おはよう。 こんにちは。"
        assert result.srt == "1\n00:00:05,000 --> 00:00:09,000\n[S0] おはよう。 こんにちは。\n"
        assert result.vtt == "WEBVTT\n\n00:00:05.000 --> 00:00:09.000\n[S0] おはよう。 こんにちは。\n"
        assert result.txt == "[S0] おはよう。 こんにちは。"

    def test_sentences_around_a_blank_line_still_break_by_word_timings(self):
        segment = {"start": 5.0, "end": 9.0, "speaker": "S1", "text": "おはよう。\n\nこんにちは。",
                   "words": words(("おはよう", 5.08, 5.6), ("こんにちは", 7.0, 7.8))}
        assert formats(segment).lrc == "[00:05.08][S1] おはよう。\n[00:07.00][S1] こんにちは。"


SENTENCES = [
    {"start": 10.0, "end": 13.7, "speaker": "S0",
     "text": "おはようございます。今日は、いい天気ですね！",
     "words": words(("おはようございます", 10.08, 11.2), ("今", 11.6, 11.76),
                    ("日", 11.76, 11.92), ("は", 11.92, 12.08), ("いい", 12.4, 12.64),
                    ("天", 12.64, 12.8), ("気", 12.8, 12.96), ("ですね", 12.96, 13.6))},
    {"start": 14.0, "end": 17.0, "speaker": "S1", "text": "ラーメン食べた？人々も来た。",
     "words": words(("ラーメン", 14.08, 14.72), ("食", 14.72, 14.96), ("べた", 14.96, 15.36),
                    ("人", 15.84, 16.0), ("々も", 16.0, 16.32), ("来", 16.32, 16.56),
                    ("た", 16.56, 16.8))},
]


class TestLineBreaksFromWordTimings:
    def test_each_sentence_is_a_line_starting_at_its_first_word(self):
        assert lrc_lines(*SENTENCES) == [
            "[00:10.08][S0] おはようございます。",
            "[00:11.60][S0] 今日は、いい天気ですね！",
            "[00:14.08][S1] ラーメン食べた？",
            "[00:15.84][S1] 人々も来た。",
        ]

    def test_sentence_longer_than_12_seconds_breaks_at_reading_marks(self):
        segment = {
            "start": 20.0, "end": 36.5, "speaker": "S0",
            "text": "今日はね、ずっと待ってたんだよ、本当に、ありがとう。",
            "words": words(("今", 20.08, 20.4), ("日", 20.4, 20.56), ("はね", 20.56, 21.2),
                           ("ずっと", 22.0, 23.0), ("待", 23.0, 23.4),
                           ("ってたんだよ", 23.4, 33.0), ("本", 33.6, 34.0),
                           ("当", 34.0, 34.4), ("に", 34.4, 34.8),
                           ("ありがとう", 35.0, 36.4)),
        }
        assert lrc_lines(segment) == [
            "[00:20.08][S0] 今日はね、",
            "[00:22.00][S0] ずっと待ってたんだよ、",
            "[00:33.60][S0] 本当に、ありがとう。",
        ]

    def test_chinese_breaks_at_full_width_commas_with_one_word_per_character(self):
        segment = {
            "start": 99.8, "end": 114.2, "speaker": "S0", "text": "預算先定，再談時程。",
            "words": words(("預", 100.0, 100.5), ("算", 100.5, 101.0), ("先", 101.0, 101.5),
                           ("定", 101.5, 102.0), ("再", 108.0, 108.5), ("談", 108.5, 109.0),
                           ("時", 109.0, 109.5), ("程", 109.5, 114.0)),
        }
        assert lrc_lines(segment) == ["[01:40.00][S0] 預算先定，", "[01:48.00][S0] 再談時程。"]

    def test_punctuation_without_words_joins_the_next_line_or_the_last(self):
        segment = {
            "start": 40.0, "end": 42.1, "speaker": "S0", "text": "本当！？そうなの。…",
            "words": words(("本", 40.08, 40.4), ("当", 40.4, 40.72), ("そうなの", 41.2, 42.0)),
        }
        assert lrc_lines(segment) == [
            "[00:40.08][S0] 本当！",
            "[00:41.20][S0] ？そうなの。…",
        ]

    def test_sentence_of_exactly_12_seconds_stays_one_line(self):
        segment = {
            "start": 1.7, "end": 16.2, "speaker": "S1", "text": "今日はね、ずっと待ってたんだよ。",
            "words": words(("今", 4.1, 4.4), ("日", 4.4, 4.6), ("はね", 4.6, 5.2),
                           ("ずっと", 9.0, 10.0), ("待", 10.0, 10.4),
                           ("ってたんだよ", 10.4, 16.1)),
        }
        assert lrc_lines(segment) == ["[00:04.10][S1] 今日はね、ずっと待ってたんだよ。"]

    @pytest.mark.parametrize("start, first_ms, expected", [
        (3934.3, 151600, ["[68:05.90][S1] 今日はね、ずっと待ってたんだよ。"]),
        (3365.57, 13600, ["[56:19.17][S1] 今日はね、", "[56:24.77][S1] ずっと待ってたんだよ。"]),
    ])
    def test_12_second_limit_is_measured_on_the_aligner_times(self, start, first_ms, expected):
        offsets = [("今", 0, 160), ("日", 160, 320), ("はね", 320, 800),
                   ("ずっと", 5600, 6640), ("待", 6640, 7200), ("ってたんだよ", 7200, 12000)]
        segment = {
            "start": start, "end": start + 200, "speaker": "S1",
            "text": "今日はね、ずっと待ってたんだよ。",
            "words": words(*[(text, start + round((first_ms + begin) / 1000.0, 3),
                              start + round((first_ms + end) / 1000.0, 3))
                             for text, begin, end in offsets]),
        }
        assert lrc_lines(segment) == expected

    def test_words_are_matched_to_the_text_the_way_the_aligner_splits_it(self):
        segment = {
            "start": 70.0, "end": 75.0, "speaker": "S0",
            "text": "ABC-DEFと２０２４年♡。It's　そうね！〆切は明日〜。",
            "words": words(("ABCDEFと２０２４", 70.08, 71.2), ("年", 71.2, 71.44),
                           ("It's", 72.0, 72.4), ("そうね", 72.56, 73.2),
                           ("〆", 74.0, 74.16), ("切", 74.16, 74.32), ("は", 74.32, 74.48),
                           ("明", 74.48, 74.64), ("日", 74.64, 74.8)),
        }
        assert lrc_lines(segment) == [
            "[01:10.08][S0] ABC-DEFと２０２４年♡。",
            "[01:12.00][S0] It's　そうね！",
            "[01:14.00][S0] 〆切は明日〜。",
        ]

    def test_words_that_do_not_match_the_text_leave_the_segment_one_line(self):
        segment = {
            "start": 50.0, "end": 52.0, "speaker": "S0", "text": "おはよう。こんにちは。",
            "words": words(("おはよう", 50.1, 50.6), ("こんばんは", 51.0, 51.8)),
        }
        assert lrc_lines(segment) == ["[00:50.00][S0] おはよう。こんにちは。"]

    def test_word_without_a_time_leaves_the_segment_one_line(self):
        segment = {
            "start": 50.0, "end": 52.0, "speaker": "S0", "text": "おはよう。こんにちは。",
            "words": words(("おはよう", 50.1, 50.6), ("こんにちは", None, 51.8)),
        }
        assert lrc_lines(segment) == ["[00:50.00][S0] おはよう。こんにちは。"]


class TestLocalWordTimingsAreUsed:
    @pytest.mark.skipif(importlib.util.find_spec("transformers") is None,
                        reason="沒裝 transformers（CI 不裝 ML 依賴），裝了的本機才跑")
    def test_with_the_real_aligner_word_split(self):
        result = subprocess.run([sys.executable, str(ALIGNER_PARITY)], capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr


# 期望值是那份程式對下面產生器的 300 組隨機片段算出來、存成 fixture 的 LRC。產生器（字元、時間、亂數種子）一改，
# 期望值就得用 git 歷史裡 #110 之前的 asr.py 整份重算。
LOCAL_LRC_BEFORE_110 = (Path(__file__).resolve().parents[1] / "fixtures" / "output_format"
                        / "local_lrc_before_110.json")

KANJI = "今日本当天気時程預算先定再談人来食待"
LETTERS = ("おはよう", "ございます", "そう", "なの", "ラーメン", "ASMR", "2024", "ー")
BREAK_MARKS = "。．！？!?…、，,"
SYMBOLS = "「」♡～"
GAPS_MS = (0, 0, 80, 160, 400, 1200, 4000, 9600, 37)
LENGTHS_MS = (80, 160, 320, 640, 1600, 6000, 113)


def aligner_words(text: str) -> list[str]:
    with_breaks = re.sub(f"([{BREAK_MARKS}])", r"\1 ", text)
    kept = "".join(c for c in with_breaks if c not in BREAK_MARKS + SYMBOLS)
    return re.findall(f"[{KANJI}]|[^{KANJI}\\s]+", kept)


class Draws:
    """亂數只用 ``random.Random.random()``：Python 只保證它在同一個種子下跨版本不變，``choice``、``choices``、
    ``randint`` 的算法可能改。
    """

    def __init__(self, seed: int):
        self._rng = random.Random(seed)

    def fraction(self) -> float:
        return self._rng.random()

    def below(self, n: int) -> int:
        return int(self._rng.random() * n)

    def between(self, low: int, high: int) -> int:
        return low + self.below(high - low + 1)

    def choice(self, items):
        return items[self.below(len(items))]

    def weighted(self, items, weights):
        point = self._rng.random() * sum(weights)
        for item, weight in zip(items, weights, strict=True):
            if point < weight:
                return item
            point -= weight
        return items[-1]


def random_entry(draws: Draws) -> dict:
    text = ""
    while not text:
        pools = [draws.weighted([KANJI, LETTERS, BREAK_MARKS, SYMBOLS, " "], [7, 6, 4, 1, 1])
                 for _ in range(draws.between(1, 30))]
        text = "".join(draws.choice(pool) for pool in pools).strip()
    ms, timings = 0, []
    for word in aligner_words(text):
        ms += draws.choice(GAPS_MS)
        start_ms = ms
        ms += draws.choice(LENGTHS_MS)
        timings.append({"text": word, "start_time": round(start_ms / 1000.0, 3),
                        "end_time": round(ms / 1000.0, 3)})
    start = round(draws.fraction() * 5000, 2)
    return {"start": start, "end": round(start + ms / 1000 + 0.5, 2),
            "speaker": draws.between(0, 2), "text": text, "text_alt": None,
            "words": timings if draws.fraction() > 0.1 else None}


def random_cases() -> list[list[dict]]:
    draws = Draws(109)
    return [sorted((random_entry(draws) for _ in range(draws.between(1, 4))),
                   key=lambda entry: entry["start"])
            for _ in range(300)]


def stored_segment(entry: dict) -> dict:
    timings = [{"text": w["text"], "start": entry["start"] + w["start_time"],
                "end": entry["start"] + w["end_time"]} for w in entry["words"] or []]
    return {"start": entry["start"], "end": entry["end"], "speaker": f"S{entry['speaker']}",
            "text": entry["text"], "words": timings or None}


class TestSameLrcAsTheLocalProviderBefore110:
    def test_random_segments_break_into_the_same_lines_at_the_same_times(self):
        expected = json.loads(LOCAL_LRC_BEFORE_110.read_text(encoding="utf-8"))
        actual = [formats(*map(stored_segment, entries)).lrc for entries in random_cases()]

        assert len(actual) == len(expected)
        different = [(i, want, got)
                     for i, (want, got) in enumerate(zip(expected, actual, strict=True))
                     if want != got]
        assert not different, f"{len(different)} 組不同，第一組（序號, 期望, 實際）：{different[0]}"


class TestSrtVttAndTxt:
    def test_vtt_has_a_header_and_dot_milliseconds(self):
        assert formats(*GREETINGS).vtt == (
            "WEBVTT\n\n"
            "00:00:01.500 --> 00:00:02.800\n[S0] おはよう。\n\n"
            "00:00:03.250 --> 00:00:04.050\n<c.yellow>[S1] こんにちは。</c>\n\n"
            "01:02:05.500 --> 01:02:07.000\n[S0] またね。\n")

    def test_txt_keeps_the_labelled_text_of_each_line(self):
        assert formats(*SENTENCES).txt == (
            "[S0] おはようございます。\n[S0] 今日は、いい天気ですね！\n"
            "[S1] ラーメン食べた？\n[S1] 人々も来た。")

    def test_starts_are_lrc_timestamps_and_ends_are_rounded_to_milliseconds(self):
        assert formats(*SENTENCES).srt == (
            "1\n00:00:10,080 --> 00:00:11,200\n[S0] おはようございます。\n\n"
            "2\n00:00:11,600 --> 00:00:13,600\n[S0] 今日は、いい天気ですね！\n\n"
            "3\n00:00:14,080 --> 00:00:15,360\n<font color=\"#FFDD55\">[S1] ラーメン食べた？</font>\n\n"
            "4\n00:00:15,840 --> 00:00:16,800\n<font color=\"#FFDD55\">[S1] 人々も来た。</font>\n")

    @pytest.mark.parametrize("stamp, start", [
        ("[00:11.60]", "00:00:11,600"),
        ("[00:04.35]", "00:00:04,350"),
        ("[00:01.001]", "00:00:01,001"),
    ])
    def test_stored_lrc_starts_are_rounded_to_milliseconds(self, stamp, start):
        result = output_format.convert_from_lrc(f"{stamp}[S0] はい")
        assert result.srt.split("\n")[1] == f"{start} --> 00:00:{int(start[6:8]) + 5:02d},{start[9:]}"
        assert result.vtt.split("\n")[2].startswith(start.replace(",", ".") + " --> ")

    def test_every_start_is_on_an_lrc_timestamp(self):
        starts = [int(ms) for entries in random_cases()
                  for ms in re.findall(r"^\d\d:\d\d:\d\d,(\d{3}) --> ",
                                       formats(*map(stored_segment, entries)).srt,
                                       flags=re.MULTILINE)]
        assert starts
        assert [ms for ms in starts if ms % 10] == []


SPECIAL = "A & B <笑> --> x"


class TestSpecialCharacters:
    def test_vtt_escapes_ampersands_angle_brackets_and_the_arrow(self):
        result = formats({"start": 1.0, "end": 2.0, "speaker": "S0", "text": SPECIAL},
                         {"start": 3.0, "end": 4.0, "speaker": "S1", "text": SPECIAL})
        assert result.vtt == (
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:02.000\n[S0] A &amp; B &lt;笑&gt; --&gt; x\n\n"
            "00:00:03.000 --> 00:00:04.000\n<c.yellow>[S1] A &amp; B &lt;笑&gt; --&gt; x</c>\n")

    def test_srt_lrc_and_txt_keep_the_text_as_it_is(self):
        result = formats({"start": 1.0, "end": 2.0, "speaker": "S1", "text": SPECIAL})
        assert result.srt == ("1\n00:00:01,000 --> 00:00:02,000\n"
                              f'<font color="#FFDD55">[S1] {SPECIAL}</font>\n')
        assert result.lrc == f"[00:01.00][S1] {SPECIAL}"
        assert result.txt == f"[S1] {SPECIAL}"

    def test_stored_lrc_is_escaped_the_same_way(self):
        lrc = f"[00:01.00]{SPECIAL}\n[00:03.00]Speaker 1: 1 < 2 && 3 > 2"
        result = output_format.convert_from_lrc(lrc)
        assert result.vtt == (
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:03.000\nA &amp; B &lt;笑&gt; --&gt; x\n\n"
            "00:00:03.000 --> 00:00:08.000\nSpeaker 1: 1 &lt; 2 &amp;&amp; 3 &gt; 2\n")
        assert result.srt == ("1\n00:00:01,000 --> 00:00:03,000\nA & B <笑> --> x\n\n"
                              "2\n00:00:03,000 --> 00:00:08,000\nSpeaker 1: 1 < 2 && 3 > 2\n")
        assert result.lrc == lrc

    def test_long_vtt_line_is_split_on_the_text_and_each_piece_escaped(self):
        segment = {
            "start": 10.0, "end": 17.0, "speaker": "S0",
            "text": "今日はゆっくり休んでくださいね<笑>、ずっと頑張ってきたんだから、"
                    "少しくらい甘えてもいいんですよ&。",
            "words": words(("今", 10.0, 10.25), ("日", 10.25, 10.5), ("はゆっくり", 10.5, 11.0),
                           ("休", 11.0, 11.25), ("んでくださいね", 11.25, 12.0),
                           ("笑", 12.0, 12.25), ("ずっと", 12.5, 12.75), ("頑", 12.75, 13.0),
                           ("張", 13.0, 13.25), ("ってきたんだから", 13.25, 14.0),
                           ("少", 14.5, 14.75), ("しくらい", 14.75, 15.0), ("甘", 15.0, 15.25),
                           ("えてもいいんですよ", 15.25, 16.5)),
        }
        blocks = formats(segment).vtt.strip().split("\n\n")[1:]
        assert [block.split("\n") for block in blocks] == [
            ["00:00:10.000 --> 00:00:12.250", "[S0] 今日はゆっくり休んでくださいね&lt;笑&gt;、"],
            ["00:00:12.500 --> 00:00:14.000", "[S0] ずっと頑張ってきたんだから、"],
            ["00:00:14.500 --> 00:00:16.500", "[S0] 少しくらい甘えてもいいんですよ&amp;。"],
        ]


def srt_times(*segments) -> list[str]:
    return re.findall(r"^.+ --> .+$", formats(*segments).srt, flags=re.MULTILINE)


class TestSubtitleEndTimes:
    def test_sentence_broken_at_reading_marks_ends_each_line_at_its_own_last_word(self):
        segment = {
            "start": 20.0, "end": 37.0, "speaker": "S0",
            "text": "今日はね、ずっと待ってたんだよ、本当に、ありがとう。",
            "words": words(("今", 20.25, 20.5), ("日", 20.5, 20.75), ("はね", 20.75, 21.25),
                           ("ずっと", 22.0, 23.0), ("待", 23.0, 23.5),
                           ("ってたんだよ", 23.5, 33.0), ("本", 33.5, 34.0),
                           ("当", 34.0, 34.25), ("に", 34.25, 34.75),
                           ("ありがとう", 35.0, 36.5)),
        }
        assert srt_times(segment) == ["00:00:20,250 --> 00:00:21,250",
                                      "00:00:22,000 --> 00:00:33,000",
                                      "00:00:33,500 --> 00:00:36,500"]

    def test_punctuation_joined_to_the_last_line_keeps_its_end(self):
        segment = {
            "start": 40.0, "end": 43.0, "speaker": "S0", "text": "本当！？そうなの。…",
            "words": words(("本", 40.25, 40.5), ("当", 40.5, 41.25), ("そうなの", 41.5, 42.5)),
        }
        assert srt_times(segment) == ["00:00:40,250 --> 00:00:41,250",
                                      "00:00:41,500 --> 00:00:42,500"]

    def test_segment_without_word_timings_ends_at_the_segment_end(self):
        segments = [{"start": 1.5, "end": 2.8, "speaker": "S0", "text": "おはよう。"},
                    {"start": 3725.5, "end": 3727.125, "speaker": "S1", "text": "またね。"}]
        assert srt_times(*segments) == ["00:00:01,500 --> 00:00:02,800",
                                        "01:02:05,500 --> 01:02:07,125"]

    def test_segment_whose_word_timings_do_not_match_its_text_ends_at_the_segment_end(self):
        segment = {"start": 50.0, "end": 52.5, "speaker": "S0", "text": "おはよう。こんにちは。",
                   "words": words(("おはよう", 50.25, 50.75), ("こんばんは", 51.0, 51.75))}
        assert srt_times(segment) == ["00:00:50,000 --> 00:00:52,500"]

    def test_segment_without_an_end_ends_at_the_next_line_and_the_last_five_seconds_later(self):
        without_end = [{**segment, "end": None} for segment in GREETINGS]
        assert formats(*without_end).srt == (
            "1\n00:00:01,500 --> 00:00:03,250\n[S0] おはよう。\n\n"
            "2\n00:00:03,250 --> 01:02:05,500\n<font color=\"#FFDD55\">[S1] こんにちは。</font>\n\n"
            "3\n01:02:05,500 --> 01:02:10,500\n[S0] またね。\n")

    def test_interjection_by_another_speaker_does_not_cut_the_line(self):
        talking = {"start": 7.5, "end": 15.5, "speaker": "S1", "text": "你拉不拉货，但是"}
        interjection = {"start": 11.0, "end": 12.0, "speaker": "S0", "text": "对"}
        assert srt_times(talking, interjection) == ["00:00:07,500 --> 00:00:15,500",
                                                    "00:00:11,000 --> 00:00:12,000"]

    def test_line_is_cut_at_the_same_speakers_next_line(self):
        first = {"start": 1.0, "end": 5.0, "speaker": "S0", "text": "おはよう。"}
        other = {"start": 2.0, "end": 3.0, "speaker": "S1", "text": "うん。"}
        again = {"start": 4.0, "end": 6.0, "speaker": "S0", "text": "こんにちは。"}
        assert srt_times(first, other, again) == ["00:00:01,000 --> 00:00:04,000",
                                                  "00:00:02,000 --> 00:00:03,000",
                                                  "00:00:04,000 --> 00:00:06,000"]

    def test_same_speaker_lines_starting_together_both_show(self):
        segment = {"start": 5.0, "end": 9.0, "speaker": "S0", "text": "はい。はい。そうです。",
                   "words": words(("はい", 5.0, 5.0), ("はい", 5.0, 5.0), ("そうです", 5.5, 6.5))}
        assert srt_times(segment) == ["00:00:05,000 --> 00:00:05,500",
                                      "00:00:05,000 --> 00:00:05,500",
                                      "00:00:05,500 --> 00:00:06,500"]

    @pytest.mark.parametrize("shift", [0.0, -0.5], ids=["zero-length", "reversed"])
    def test_zero_length_or_reversed_end_shows_for_the_minimum(self, shift):
        segments = [{"start": 251.0, "end": 251.0 + shift, "speaker": "S0", "text": "对"},
                    {"start": 255.0, "end": 256.0, "speaker": "S1", "text": "好。"},
                    {"start": 259.0, "end": 259.0 + shift, "speaker": "S1", "text": "对"}]
        assert srt_times(*segments) == ["00:04:11,000 --> 00:04:11,800",
                                        "00:04:15,000 --> 00:04:16,000",
                                        "00:04:19,000 --> 00:04:19,800"]

    def test_short_line_shows_for_the_minimum_unless_the_same_speaker_goes_on(self):
        segments = [{"start": 251.0, "end": 251.25, "speaker": "S0", "text": "对。"},
                    {"start": 251.5, "end": 253.0, "speaker": "S1", "text": "好。"},
                    {"start": 260.0, "end": 260.25, "speaker": "S1", "text": "对。"},
                    {"start": 260.5, "end": 262.0, "speaker": "S1", "text": "然后呢。"}]
        assert srt_times(*segments) == ["00:04:11,000 --> 00:04:11,800",
                                        "00:04:11,500 --> 00:04:13,000",
                                        "00:04:20,000 --> 00:04:20,500",
                                        "00:04:20,500 --> 00:04:22,000"]

    def test_subtitles_are_ordered_by_start_time(self):
        talking = {"start": 247.5, "end": 256.0, "speaker": "S1", "text": "你拉不拉货。但是。",
                   "words": words(("你", 247.5, 248.0), ("拉", 248.0, 248.5),
                                  ("不", 248.5, 249.0), ("拉", 249.0, 249.5),
                                  ("货", 249.5, 250.5), ("但", 252.0, 253.0),
                                  ("是", 253.0, 255.5))}
        interjection = {"start": 251.0, "end": 251.0, "speaker": "S0", "text": "对"}
        result = formats(talking, interjection)
        s1 = '<font color="#FFDD55">[S1] {}</font>'
        assert result.srt == (f"1\n00:04:07,500 --> 00:04:10,500\n{s1.format('你拉不拉货。')}\n\n"
                              "2\n00:04:11,000 --> 00:04:11,800\n[S0] 对\n\n"
                              f"3\n00:04:12,000 --> 00:04:15,500\n{s1.format('但是。')}\n")
        assert result.txt == "[S1] 你拉不拉货。\n[S1] 但是。\n[S0] 对"

    @pytest.mark.parametrize("first, second, color", [
        ("[S0] ", "[S1] ", '<font color="#FFDD55">{}</font>'),
        ("Speaker 1: ", "Speaker 2: ", "{}"),
    ], ids=["app-labels", "gemini-labels"])
    def test_stored_lrc_follows_the_same_rules_by_its_speaker_labels(self, first, second, color):
        lrc = f"[00:01.00]{first}はい\n[00:01.30]{second}そうですね\n[00:04.00]{first}じゃあ"
        assert output_format.convert_from_lrc(lrc).srt == (
            f"1\n00:00:01,000 --> 00:00:01,800\n{first}はい\n\n"
            f"2\n00:00:01,300 --> 00:00:04,000\n{color.format(second + 'そうですね')}\n\n"
            f"3\n00:00:04,000 --> 00:00:09,000\n{first}じゃあ\n")

    def test_stored_lrc_with_backward_or_repeated_times_is_sorted_and_visible(self):
        lrc = "[00:05.00]そうですね\n[00:01.00]はい\n[00:01.00]ええ"
        result = output_format.convert_from_lrc(lrc)
        assert result.srt == ("1\n00:00:01,000 --> 00:00:05,000\nはい\n\n"
                              "2\n00:00:01,000 --> 00:00:05,000\nええ\n\n"
                              "3\n00:00:05,000 --> 00:00:10,000\nそうですね\n")
        assert result.lrc == lrc

    def test_lines_without_speaker_labels_or_end_times_are_unchanged(self):
        expected = ("1\n00:00:01,000 --> 00:00:01,300\nはい\n\n"
                    "2\n00:00:01,300 --> 00:00:04,000\nそうですね\n\n"
                    "3\n00:00:04,000 --> 00:00:09,000\nじゃあ\n")
        stored = "[00:01.00]はい\n[00:01.30]そうですね\n[00:04.00]じゃあ"
        assert output_format.convert_from_lrc(stored).srt == expected
        assert formats({"start": 1.0, "end": None, "speaker": None, "text": "はい"},
                       {"start": 1.3, "end": None, "speaker": None, "text": "そうですね"},
                       {"start": 4.0, "end": None, "speaker": None, "text": "じゃあ"}).srt == expected


class TestLrcTimestampCarry:
    @pytest.mark.parametrize("start, stamp", [
        (59.996, "[01:00.00]"),
        (59.999, "[01:00.00]"),
        (119.999, "[02:00.00]"),
        (3599.999, "[60:00.00]"),
        (119.995, "[02:00.00]"),
        (59.995, "[00:59.99]"),
        (61.125, "[01:01.12]"),
        (61.375, "[01:01.38]"),
    ])
    def test_seconds_are_rounded_before_the_minutes_are_split_off(self, start, stamp):
        segment = {"start": start, "end": start + 1, "speaker": "S0", "text": "はい。"}
        assert formats(segment).lrc == f"{stamp}[S0] はい。"

    @pytest.mark.parametrize("start, stamp_before, times", [
        (59.996, "[00:60.00]", "00:01:00,000 --> 00:01:05,000"),
        (119.999, "[01:60.00]", "00:02:00,000 --> 00:02:05,000"),
        (3599.999, "[59:60.00]", "01:00:00,000 --> 01:00:05,000"),
    ])
    def test_subtitles_start_at_the_same_time_as_before(self, start, stamp_before, times):
        segment = {"start": start, "end": None, "speaker": "S0", "text": "はい。"}
        stored_before = output_format.convert_from_lrc(f"{stamp_before}[S0] はい。")
        assert srt_times(segment) == [times]
        assert formats(segment).srt == stored_before.srt
        assert formats(segment).vtt == stored_before.vtt


class TestResultWithoutSegments:
    def test_has_nothing_in_any_format_and_its_text_is_not_read(self):
        result = output_format.for_result(TranscriptionTaskResult(
            success=True, text="[00:00.50]Speaker A: こんにちは"))
        assert result == output_format.OutputFiles(lrc="", srt="", vtt="", txt="")


def one_line_each(*speakers):
    return [{"start": 1.0 + 2 * i, "end": 2.0 + 2 * i, "speaker": speaker, "text": "はい。"}
            for i, speaker in enumerate(speakers)]


class TestSpeakerColors:
    def test_srt_wraps_each_line_in_its_speakers_color(self):
        assert formats(*one_line_each("S0", "S1", "S2", "S3", "S4", "S5")).srt == (
            "1\n00:00:01,000 --> 00:00:02,000\n[S0] はい。\n\n"
            '2\n00:00:03,000 --> 00:00:04,000\n<font color="#FFDD55">[S1] はい。</font>\n\n'
            '3\n00:00:05,000 --> 00:00:06,000\n<font color="#66CCFF">[S2] はい。</font>\n\n'
            '4\n00:00:07,000 --> 00:00:08,000\n<font color="#7FE0A0">[S3] はい。</font>\n\n'
            "5\n00:00:09,000 --> 00:00:10,000\n[S4] はい。\n\n"
            '6\n00:00:11,000 --> 00:00:12,000\n<font color="#FFDD55">[S5] はい。</font>\n')

    def test_srt_colors_follow_the_speaker_number_not_the_order(self):
        assert formats(*one_line_each("S2", "S0")).srt.split("\n")[2] == (
            '<font color="#66CCFF">[S2] はい。</font>')

    def test_vtt_uses_the_default_color_classes_without_a_style_block(self):
        assert formats(*one_line_each("S2", "S0", "S1", "S3", "S4", "S5")).vtt == (
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:02.000\n<c.cyan>[S2] はい。</c>\n\n"
            "00:00:03.000 --> 00:00:04.000\n[S0] はい。\n\n"
            "00:00:05.000 --> 00:00:06.000\n<c.yellow>[S1] はい。</c>\n\n"
            "00:00:07.000 --> 00:00:08.000\n<c.lime>[S3] はい。</c>\n\n"
            "00:00:09.000 --> 00:00:10.000\n[S4] はい。\n\n"
            "00:00:11.000 --> 00:00:12.000\n<c.yellow>[S5] はい。</c>\n")

    def test_lrc_and_txt_have_no_colors(self):
        result = formats(*one_line_each("S0", "S1"))
        assert result.lrc == "[00:01.00][S0] はい。\n[00:03.00][S1] はい。"
        assert result.txt == "[S0] はい。\n[S1] はい。"

    def test_stored_lrc_is_colored_by_the_app_labels_only(self):
        app = output_format.convert_from_lrc("[00:01.00][S0] はい\n[00:03.00][S1] ええ")
        assert '\n<font color="#FFDD55">[S1] ええ</font>\n' in app.srt
        assert "\n<c.yellow>[S1] ええ</c>\n" in app.vtt
        gemini = output_format.convert_from_lrc("[00:01.00]Speaker 1: はい\n[00:03.00]Speaker 2: ええ")
        assert "<font" not in gemini.srt
        assert "<c." not in gemini.vtt


def srt_cues(*segments) -> list[tuple[str, str]]:
    blocks = formats(*segments).srt.strip().split("\n\n")
    return [(lines[1], lines[2]) for lines in (block.split("\n") for block in blocks)]


def han_per_word(text: str, start: float, step: float = 0.25):
    hans = [char for char in text if "一" <= char <= "鿿"]
    return words(*[(han, start + i * step, start + (i + 1) * step) for i, han in enumerate(hans)])


LONG_JAPANESE = {
    "start": 10.0, "end": 17.0, "speaker": "S0",
    "text": "今日はゆっくり休んでくださいね、ずっと頑張ってきたんだから、少しくらい甘えてもいいんですよ。",
    "words": words(("今", 10.0, 10.25), ("日", 10.25, 10.5), ("はゆっくり", 10.5, 11.0),
                   ("休", 11.0, 11.25), ("んでくださいね", 11.25, 12.0), ("ずっと", 12.5, 12.75),
                   ("頑", 12.75, 13.0), ("張", 13.0, 13.25), ("ってきたんだから", 13.25, 14.0),
                   ("少", 14.5, 14.75), ("しくらい", 14.75, 15.0), ("甘", 15.0, 15.25),
                   ("えてもいいんですよ", 15.25, 16.5)),
}


class TestLongSubtitles:
    def test_japanese_line_breaks_at_reading_marks_into_pieces_within_26(self):
        assert srt_cues(LONG_JAPANESE) == [
            ("00:00:10,000 --> 00:00:12,000", "[S0] 今日はゆっくり休んでくださいね、"),
            ("00:00:12,500 --> 00:00:14,000", "[S0] ずっと頑張ってきたんだから、"),
            ("00:00:14,500 --> 00:00:16,500", "[S0] 少しくらい甘えてもいいんですよ。"),
        ]

    def test_lrc_and_txt_keep_the_long_line(self):
        result = formats(LONG_JAPANESE)
        assert result.lrc == f"[00:10.00][S0] {LONG_JAPANESE['text']}"
        assert result.txt == f"[S0] {LONG_JAPANESE['text']}"

    def test_chinese_line_breaks_at_the_reading_mark_nearest_the_middle(self):
        text = "我們先看一下上一季的營收，其實跟預期差不多，但是成本這邊因為原物料漲價。"
        segment = {"start": 100.0, "end": 109.0, "speaker": "S0", "text": text,
                   "words": han_per_word(text, 100.0)}
        assert srt_cues(segment) == [
            ("00:01:40,000 --> 00:01:45,000", "[S0] 我們先看一下上一季的營收，其實跟預期差不多，"),
            ("00:01:45,000 --> 00:01:48,250", "[S0] 但是成本這邊因為原物料漲價。"),
        ]

    @pytest.mark.parametrize("tail, pieces", [
        ("A", ["[S0] あいうえおかきくけこ、さしすせそたちつてとなにA"]),
        ("AB", ["[S0] あいうえおかきくけこ、", "[S0] さしすせそたちつてとなにAB"]),
    ])
    def test_japanese_limit_is_26_wide_with_half_width_counting_half(self, tail, pieces):
        segment = {"start": 1.0, "end": 4.0, "speaker": "S0",
                   "text": f"あいうえおかきくけこ、さしすせそたちつてとなに{tail}",
                   "words": words(("あいうえおかきくけこ", 1.0, 2.0),
                                  (f"さしすせそたちつてとなに{tail}", 2.5, 3.5))}
        assert [text for _, text in srt_cues(segment)] == pieces

    @pytest.mark.parametrize("tail, count", [("A", 1), ("AB", 2)])
    def test_line_without_kana_has_a_limit_of_32(self, tail, count):
        text = f"一二三四五六七八九十一二三四，五六七八九十一二三四五六七八{tail}"
        segment = {"start": 1.0, "end": 12.0, "speaker": "S0", "text": text,
                   "words": han_per_word(text[:-len(tail)], 1.0) + words((tail, 8.0, 8.5))}
        assert len(srt_cues(segment)) == count

    def test_japanese_without_reading_marks_breaks_where_hiragana_meets_kanji(self):
        segment = {
            "start": 1.0, "end": 9.0, "speaker": "S0",
            "text": "ゆっくり休んでくださいねずっと頑張ってきたんだから少しくらい甘えて",
            "words": words(("ゆっくり", 1.0, 1.5), ("休", 1.5, 1.75),
                           ("んでくださいねずっと", 1.75, 3.0), ("頑", 3.0, 3.25),
                           ("張", 3.25, 3.5), ("ってきたんだから", 3.5, 4.5), ("少", 4.5, 4.75),
                           ("しくらい", 4.75, 5.25), ("甘", 5.25, 5.5), ("えて", 5.5, 6.0)),
        }
        assert srt_cues(segment) == [
            ("00:00:01,000 --> 00:00:03,000", "[S0] ゆっくり休んでくださいねずっと"),
            ("00:00:03,000 --> 00:00:06,000", "[S0] 頑張ってきたんだから少しくらい甘えて"),
        ]

    def test_words_separated_by_spaces_break_at_the_space_nearest_the_middle(self):
        text = "So we looked at the revenue for last quarter and it was about what we expected."
        times = [(word, 20.0 + i * 0.25, 20.25 + i * 0.25)
                 for i, word in enumerate(text.rstrip(".").split())]
        segment = {"start": 20.0, "end": 25.0, "speaker": "S0", "text": text,
                   "words": words(*times)}
        assert srt_cues(segment) == [
            ("00:00:20,000 --> 00:00:22,000", "[S0] So we looked at the revenue for last"),
            ("00:00:22,000 --> 00:00:24,000", "[S0] quarter and it was about what we expected."),
        ]

    def test_splits_between_two_quotes(self):
        text = "あ、「一二三四五六七八九十一二」「一二三四五六七八九十一二」"
        segment = {"start": 1.0, "end": 8.0, "speaker": "S0", "text": text,
                   "words": words(("あ", 1.0, 1.25)) + han_per_word(text, 1.25)}
        assert srt_cues(segment) == [
            ("00:00:01,000 --> 00:00:04,250", "[S0] あ、「一二三四五六七八九十一二」"),
            ("00:00:04,250 --> 00:00:07,250", "[S0] 「一二三四五六七八九十一二」"),
        ]

    def test_next_piece_does_not_start_with_a_symbol(self):
        left, right = "一二三四五六七八九十一二三四五六", "七八九十一二三四五六七八九十一"
        text = f"{left}～{right}。"
        segment = {"start": 1.0, "end": 9.0, "speaker": "S0", "text": text,
                   "words": han_per_word(text, 1.0)}
        assert srt_cues(segment) == [
            ("00:00:01,000 --> 00:00:05,000", f"[S0] {left}～"),
            ("00:00:05,000 --> 00:00:08,750", f"[S0] {right}。"),
        ]

    def test_a_single_word_longer_than_the_limit_stays_whole(self):
        segment = {"start": 1.0, "end": 4.0, "speaker": "S0", "text": "あ" * 30 + "。",
                   "words": words(("あ" * 30, 1.0, 3.5))}
        assert srt_cues(segment) == [("00:00:01,000 --> 00:00:03,500", "[S0] " + "あ" * 30 + "。")]

    def test_line_without_word_timings_is_not_split(self):
        segment = {"start": 10.0, "end": 17.0, "speaker": "S0", "text": LONG_JAPANESE["text"]}
        assert srt_cues(segment) == [("00:00:10,000 --> 00:00:17,000",
                                      f"[S0] {LONG_JAPANESE['text']}")]

    def test_pieces_keep_the_speakers_color_and_label(self):
        result = formats({**LONG_JAPANESE, "speaker": "S1"})
        assert result.srt.count('<font color="#FFDD55">[S1] ') == 3
        assert result.vtt.count("<c.yellow>[S1] ") == 3

    def test_line_without_a_speaker_label_is_split_without_one(self):
        assert [text for _, text in srt_cues({**LONG_JAPANESE, "speaker": None})] == [
            "今日はゆっくり休んでくださいね、", "ずっと頑張ってきたんだから、",
            "少しくらい甘えてもいいんですよ。"]


Labels = output_format.SpeakerLabels


def labelled_or_not(*segments, labels: bool) -> output_format.OutputFiles:
    return labelled(*segments, rule=Labels.ALWAYS if labels else Labels.NONE)


def labelled(*segments, rule: output_format.SpeakerLabels) -> output_format.OutputFiles:
    return output_format.for_result(
        TranscriptionTaskResult(success=True, segments=list(segments)), speaker_labels=rule)


GEMINI_LINES = [
    {"start": 0.5, "end": None, "speaker": "S0", "text": "おはよう。"},
    {"start": 3.0, "end": 4.0, "speaker": "S1", "text": "こんにちは。"},
]


class TestLabelledOrNot:
    def test_labelled_local_lines_carry_labels_in_every_format(self):
        result = labelled_or_not(*SENTENCES, labels=True)
        assert result.lrc.split("\n") == [
            "[00:10.08][S0] おはようございます。", "[00:11.60][S0] 今日は、いい天気ですね！",
            "[00:14.08][S1] ラーメン食べた？", "[00:15.84][S1] 人々も来た。"]
        assert result.txt.split("\n") == [
            "[S0] おはようございます。", "[S0] 今日は、いい天気ですね！",
            "[S1] ラーメン食べた？", "[S1] 人々も来た。"]
        assert '<font color="#FFDD55">[S1] ラーメン食べた？</font>' in result.srt
        assert "<c.yellow>[S1] ラーメン食べた？</c>" in result.vtt

    def test_unlabelled_local_lines_have_no_labels_or_colors(self):
        result = labelled_or_not(*SENTENCES, labels=False)
        assert result.lrc.split("\n") == [
            "[00:10.08]おはようございます。", "[00:11.60]今日は、いい天気ですね！",
            "[00:14.08]ラーメン食べた？", "[00:15.84]人々も来た。"]
        assert result.txt.split("\n") == [
            "おはようございます。", "今日は、いい天気ですね！", "ラーメン食べた？", "人々も来た。"]
        assert result.vtt == (
            "WEBVTT\n\n"
            "00:00:10.080 --> 00:00:11.200\nおはようございます。\n\n"
            "00:00:11.600 --> 00:00:13.600\n今日は、いい天気ですね！\n\n"
            "00:00:14.080 --> 00:00:15.360\nラーメン食べた？\n\n"
            "00:00:15.840 --> 00:00:16.800\n人々も来た。\n")
        assert result.srt == (
            "1\n00:00:10,080 --> 00:00:11,200\nおはようございます。\n\n"
            "2\n00:00:11,600 --> 00:00:13,600\n今日は、いい天気ですね！\n\n"
            "3\n00:00:14,080 --> 00:00:15,360\nラーメン食べた？\n\n"
            "4\n00:00:15,840 --> 00:00:16,800\n人々も来た。\n")

    def test_labelled_gemini_lines_carry_labels_in_every_format(self):
        result = labelled_or_not(*GEMINI_LINES, labels=True)
        assert result.lrc == "[00:00.50][S0] おはよう。\n[00:03.00][S1] こんにちは。"
        assert result.txt == "[S0] おはよう。\n[S1] こんにちは。"
        assert result.srt == (
            "1\n00:00:00,500 --> 00:00:03,000\n[S0] おはよう。\n\n"
            '2\n00:00:03,000 --> 00:00:04,000\n<font color="#FFDD55">[S1] こんにちは。</font>\n')
        assert result.vtt == (
            "WEBVTT\n\n"
            "00:00:00.500 --> 00:00:03.000\n[S0] おはよう。\n\n"
            "00:00:03.000 --> 00:00:04.000\n<c.yellow>[S1] こんにちは。</c>\n")

    def test_unlabelled_gemini_lines_have_no_labels_or_colors(self):
        result = labelled_or_not(*GEMINI_LINES, labels=False)
        assert result.lrc == "[00:00.50]おはよう。\n[00:03.00]こんにちは。"
        assert result.txt == "おはよう。\nこんにちは。"
        assert result.srt == (
            "1\n00:00:00,500 --> 00:00:03,000\nおはよう。\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\nこんにちは。\n")
        assert result.vtt == (
            "WEBVTT\n\n00:00:00.500 --> 00:00:03.000\nおはよう。\n\n"
            "00:00:03.000 --> 00:00:04.000\nこんにちは。\n")

    def test_unlabelled_lines_of_different_speakers_do_not_overlap(self):
        segments = [{"start": 0.5, "end": 3.5, "speaker": "S1", "text": "你拉不拉货。"},
                    {"start": 3.0, "end": 3.25, "speaker": "S0", "text": "对"}]
        assert srt_times(*segments) == [
            "00:00:00,500 --> 00:00:03,500", "00:00:03,000 --> 00:00:03,800"]
        assert labelled_or_not(*segments, labels=False).srt == (
            "1\n00:00:00,500 --> 00:00:03,000\n你拉不拉货。\n\n"
            "2\n00:00:03,000 --> 00:00:03,800\n对\n")

    def test_unlabelled_long_subtitles_are_split_like_lines_without_a_speaker(self):
        unlabelled = labelled_or_not({**LONG_JAPANESE, "speaker": "S1"}, labels=False)
        assert unlabelled == formats({**LONG_JAPANESE, "speaker": None})
        assert unlabelled.srt.count("\n\n") == 2
        assert "[S1]" not in unlabelled.srt and "<font" not in unlabelled.srt

    def test_frozen_copy_keeps_the_labels(self):
        result = TranscriptionTaskResult(success=True, segments=list(SENTENCES + GEMINI_LINES))
        assert output_format.frozen_copy(result) == output_format.for_result(result).lrc
        assert "[S1] こんにちは。" in output_format.frozen_copy(result)
        one = TranscriptionTaskResult(success=True, segments=[SENTENCES[0]])
        assert output_format.frozen_copy(one).startswith("[00:10.08][S0] おはようございます。")
        assert output_format.frozen_copy(TranscriptionTaskResult(success=True)) == ""


class TestSpeakerLabelRule:
    @pytest.mark.parametrize("speaker_count, multi_speaker, rule", [
        (1, None, Labels.NONE),
        ("auto", None, Labels.IF_SEVERAL),
        (2, None, Labels.IF_SEVERAL),
        (8, None, Labels.IF_SEVERAL),
        (None, False, Labels.NONE),
        (None, True, Labels.ALWAYS),
        (None, None, Labels.ALWAYS),
    ], ids=["one", "auto", "two", "eight", "old-switch-off", "old-switch-on", "before-the-switch"])
    def test_rule_of_a_task(self, speaker_count, multi_speaker, rule):
        assert output_format.speaker_labels_for(speaker_count, multi_speaker) is rule

    def test_new_tasks_do_not_read_the_old_switch(self):
        assert output_format.speaker_labels_for("auto", False) is Labels.IF_SEVERAL
        assert output_format.speaker_labels_for(1, True) is Labels.NONE

    def test_several_speakers_are_labelled(self):
        assert labelled(*SENTENCES, rule=Labels.IF_SEVERAL) == labelled_or_not(*SENTENCES, labels=True)

    def test_one_speaker_is_not_labelled(self):
        one = [{**s, "speaker": "S1"} for s in SENTENCES]
        assert labelled(*one, rule=Labels.IF_SEVERAL) == labelled_or_not(*one, labels=False)
        assert "[S1]" not in labelled(*one, rule=Labels.IF_SEVERAL).lrc

    def test_lines_without_a_speaker_do_not_count_as_another_speaker(self):
        segments = [GEMINI_LINES[0], {**GEMINI_LINES[1], "speaker": None}]
        assert labelled(*segments, rule=Labels.IF_SEVERAL) == labelled_or_not(*segments, labels=False)

    def test_speakers_are_counted_in_this_output_only(self):
        segments = [SENTENCES[0], {**SENTENCES[1], "text": "", "words": None}]
        assert labelled(*segments, rule=Labels.IF_SEVERAL) == labelled_or_not(*segments, labels=False)

    def test_treated_as_one_speaker_is_never_labelled(self):
        assert labelled(*SENTENCES, rule=Labels.NONE) == labelled_or_not(*SENTENCES, labels=False)

    def test_old_tasks_with_the_switch_on_are_always_labelled(self):
        one = [SENTENCES[0]]
        assert labelled(*one, rule=Labels.ALWAYS).lrc.split("\n") == [
            "[00:10.08][S0] おはようございます。", "[00:11.60][S0] 今日は、いい天気ですね！"]

    def test_for_result_labels_like_the_frozen_copy_by_default(self):
        result = TranscriptionTaskResult(success=True, segments=[SENTENCES[0]])
        assert output_format.for_result(result) == labelled(SENTENCES[0], rule=Labels.ALWAYS)


class TestSpeakerCountShown:
    @pytest.mark.parametrize("rule", list(Labels))
    def test_two_speakers(self, rule):
        expected = 1 if rule is Labels.NONE else 2
        assert output_format.speakers_in_output(SENTENCES, rule) == expected

    @pytest.mark.parametrize("rule", list(Labels))
    def test_lines_without_speaker_ids_count_as_one_speaker(self, rule):
        segments = [{**s, "speaker": None} for s in GEMINI_LINES]
        assert output_format.speakers_in_output(segments, rule) == 1

    def test_segments_without_text_are_not_counted(self):
        segments = [SENTENCES[0], {**SENTENCES[1], "text": " "}]
        assert output_format.speakers_in_output(segments, Labels.IF_SEVERAL) == 1

    @pytest.mark.parametrize("rule", list(Labels))
    def test_nothing_transcribed(self, rule):
        assert output_format.speakers_in_output([], rule) == 0
        assert output_format.speakers_in_output([{**SENTENCES[0], "text": ""}], rule) == 0


def named(fmt: str, *segments, names: dict, rule: Labels = Labels.ALWAYS) -> str:
    return output_format.for_segments(list(segments), output_format.OutputFormat(fmt),
                                      speaker_labels=rule, speaker_names=names)


PROGRESS = [
    {"start": 1.0, "end": 2.0, "speaker": "S0", "text": "今天先看進度。"},
    {"start": 3.0, "end": 4.0, "speaker": "S1", "text": "好。"},
]


class TestSpeakerNames:
    def test_only_the_id_in_brackets_becomes_the_name_in_every_format(self):
        names = {"S0": "王小明"}
        assert named("lrc", *PROGRESS, names=names) == "[00:01.00][王小明] 今天先看進度。\n[00:03.00][S1] 好。"
        assert named("txt", *PROGRESS, names=names) == "[王小明] 今天先看進度。\n[S1] 好。"
        assert named("srt", *PROGRESS, names=names) == (
            "1\n00:00:01,000 --> 00:00:02,000\n[王小明] 今天先看進度。\n\n"
            '2\n00:00:03,000 --> 00:00:04,000\n<font color="#FFDD55">[S1] 好。</font>\n')
        assert named("vtt", *PROGRESS, names=names) == (
            "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n[王小明] 今天先看進度。\n\n"
            "00:00:03.000 --> 00:00:04.000\n<c.yellow>[S1] 好。</c>\n")

    def test_without_names_it_is_the_same_as_before(self):
        assert {fmt: named(fmt, *SENTENCES, names={}) for fmt in ("lrc", "srt", "vtt", "txt")} == (
            formats(*SENTENCES).model_dump())

    def test_overlap_and_colors_follow_the_speaker_id_not_the_name(self):
        segments = [{"start": 7.5, "end": 15.5, "speaker": "S1", "text": "你拉不拉货，但是"},
                    {"start": 11.0, "end": 12.0, "speaker": "S0", "text": "对"},
                    {"start": 14.0, "end": 16.0, "speaker": "S1", "text": "你说呢"}]
        names = {"S0": "李大華", "S1": "王小明"}
        assert named("srt", *segments, names=names) == (
            '1\n00:00:07,500 --> 00:00:14,000\n<font color="#FFDD55">[王小明] 你拉不拉货，但是</font>\n\n'
            "2\n00:00:11,000 --> 00:00:12,000\n[李大華] 对\n\n"
            '3\n00:00:14,000 --> 00:00:16,000\n<font color="#FFDD55">[王小明] 你说呢</font>\n')
        assert named("vtt", *segments, names=names) == (
            "WEBVTT\n\n"
            "00:00:07.500 --> 00:00:14.000\n<c.yellow>[王小明] 你拉不拉货，但是</c>\n\n"
            "00:00:11.000 --> 00:00:12.000\n[李大華] 对\n\n"
            "00:00:14.000 --> 00:00:16.000\n<c.yellow>[王小明] 你说呢</c>\n")

    def test_vtt_escapes_the_name_like_the_text(self):
        names = {"S0": "A&B <主持>"}
        assert named("vtt", *PROGRESS, names=names).split("\n")[3] == "[A&amp;B &lt;主持&gt;] 今天先看進度。"
        assert named("srt", *PROGRESS, names=names).split("\n")[2] == "[A&B <主持>] 今天先看進度。"
        assert named("lrc", *PROGRESS, names=names).split("\n")[0] == "[00:01.00][A&B <主持>] 今天先看進度。"

    def test_long_line_pieces_each_carry_the_name_and_count_its_width(self):
        text = "我們先看一下上一季的營收，其實跟預期差不多但是成本這邊"
        segment = {"start": 100.0, "end": 109.0, "speaker": "S1", "text": text, "words": han_per_word(text, 100.0)}
        assert srt_cues(segment) == [("00:01:40,000 --> 00:01:46,500", f'<font color="#FFDD55">[S1] {text}</font>')]
        assert named("srt", segment, names={"S1": "財務部的王小明經理"}).strip().split("\n\n") == [
            '1\n00:01:40,000 --> 00:01:43,000\n<font color="#FFDD55">[財務部的王小明經理] 我們先看一下上一季的營收，</font>',
            '2\n00:01:43,000 --> 00:01:46,500\n<font color="#FFDD55">[財務部的王小明經理] 其實跟預期差不多但是成本這邊</font>',
        ]

    def test_kana_in_a_name_does_not_make_a_chinese_line_japanese(self):
        text = "我們先看一下上一季的營收其實跟預期差不多但是成本"
        segment = {"start": 100.0, "end": 109.0, "speaker": "S0", "text": text, "words": han_per_word(text, 100.0)}
        assert named("srt", segment, names={"S0": "さくら"}).split("\n")[1:3] == [
            "00:01:40,000 --> 00:01:46,000", f"[さくら] {text}"]

    def test_a_long_name_leaves_at_least_half_the_width_for_the_speech(self):
        text = "我們先看一下上一季的營收其實跟預期差不多"
        segment = {"start": 100.0, "end": 109.0, "speaker": "S0", "text": text, "words": han_per_word(text, 100.0)}
        cues = named("srt", segment, names={"S0": "名" * 30}).strip().split("\n\n")
        assert [cue.split("\n")[2] for cue in cues] == [
            f"[{'名' * 30}] 我們先看一下上一季的", f"[{'名' * 30}] 營收其實跟預期差不多"]

    def test_without_speaker_labels_names_are_not_written_either(self):
        assert named("txt", *PROGRESS, names={"S0": "王小明"}, rule=Labels.NONE) == "今天先看進度。\n好。"
        assert "<font" not in named("srt", *PROGRESS, names={"S0": "王小明"}, rule=Labels.NONE)

    def test_names_follow_the_rule_for_the_speakers_left(self):
        assert named("txt", *PROGRESS, names={"S0": "王小明"}, rule=Labels.IF_SEVERAL) == (
            "[王小明] 今天先看進度。\n[S1] 好。")
        assert named("txt", PROGRESS[0], names={"S0": "王小明"}, rule=Labels.IF_SEVERAL) == "今天先看進度。"
