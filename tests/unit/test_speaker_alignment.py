from pathlib import Path

import numpy as np
import pytest

from app.transcription import speaker_alignment
from app.transcription.speaker_alignment import Piece, align, converge, needs_alignment, separate

FIRST, SECOND = Path("first.wav"), Path("second.wav")


def segment(start: float, end: float | None, speaker: str | None, key: str = "") -> dict:
    return {"start": start, "end": end, "speaker": speaker, "text": "x", "seg_key": key or f"{start:g}"}


def voice(*weights: float) -> np.ndarray:
    vector = np.asarray(weights, dtype=np.float64)
    return vector / np.linalg.norm(vector)


A, B, C, D = voice(1, 0, 0, 0), voice(0, 1, 0, 0), voice(0, 0, 1, 0), voice(0, 0, 0, 1)


class Embedder:
    def __init__(self, voices: dict):
        self.voices = voices
        self.spans: list[tuple[Path, tuple]] = []
        self.opened = 0

    def __call__(self, report=None):
        self.opened += 1
        return self

    def embed(self, audio, spans):
        self.spans.append((audio, tuple(spans)))
        return [next((v for lo, hi, v in self.voices.get(audio, ()) if lo <= (s + e) / 2 < hi), None)
                for s, e in spans]


class TestWhoCanBeMerged:
    def test_two_numbers_of_one_pass_stay_apart_even_with_the_same_voice(self):
        pieces = [Piece(FIRST, 0.0, [segment(0, 3, "S0")]),
                  Piece(SECOND, 10.0, [segment(0, 3, "S0"), segment(4, 7, "S1")])]
        embedder = Embedder({FIRST: [(0, 3, A)], SECOND: [(0, 7, A)]})

        assert align(pieces, embedder) == [{"S0": "S0"}, {"S0": "S0", "S1": "S1"}]

    def test_continuation_number_seen_with_someone_in_the_same_pass_stays_apart(self):
        pieces = [Piece(FIRST, 0.0, [
            segment(0, 3, "S0", "0000"), segment(4, 7, "S1", "0001"),
            segment(8, 11, "S1", "c1.0001"), segment(12, 15, "S2", "c1.0002")])]
        embedder = Embedder({FIRST: [(0, 3, B), (4, 11, A), (12, 15, B)]})

        assert align(pieces, embedder) == [{"S0": "S0", "S1": "S1", "S2": "S0"}]

    def test_one_piece_without_new_numbers_needs_no_embedding(self):
        pieces = [Piece(FIRST, 0.0, [segment(0, 3, "S1"), segment(4, 7, "S0")]),
                  Piece(SECOND, 10.0, [segment(0, 3, None)])]
        embedder = Embedder({})

        assert not needs_alignment(pieces)
        assert align(pieces, embedder) == [{"S1": "S1", "S0": "S0"}, {}]
        assert embedder.opened == 0

    def test_below_the_threshold_is_someone_else(self):
        pieces = [Piece(FIRST, 0.0, [segment(0, 3, "S0")]),
                  Piece(SECOND, 10.0, [segment(0, 3, "S0")])]
        embedder = Embedder({FIRST: [(0, 3, voice(1, 0))], SECOND: [(0, 3, voice(0.6, 0.8))]})

        assert align(pieces, embedder, threshold=0.5)[1] == {"S0": "S0"}
        assert align(pieces, embedder, threshold=0.7)[1] == {"S0": "S1"}

    def test_someone_with_only_short_turns_is_not_merged(self):
        pieces = [Piece(FIRST, 0.0, [segment(0, 3, "S0"), segment(4, 7, "S1")]),
                  Piece(SECOND, 10.0, [segment(0, 3, "S0"), segment(4, 4.8, "S1")])]
        embedder = Embedder({FIRST: [(0, 3, A), (4, 7, B)], SECOND: [(0, 3, A), (4, 5, B)]})

        assert align(pieces, embedder)[1] == {"S0": "S0", "S1": "S2"}

    def test_average_linkage_needs_the_whole_group_to_agree(self):
        third = Path("third.wav")
        pieces = [Piece(FIRST, 0.0, [segment(0, 3, "S0")]),
                  Piece(SECOND, 10.0, [segment(0, 3, "S0")]),
                  Piece(third, 20.0, [segment(0, 3, "S0")])]
        embedder = Embedder({FIRST: [(0, 3, voice(1, 0))], SECOND: [(0, 3, voice(0.8, 0.6))],
                             third: [(0, 3, voice(0.7, -(0.51 ** 0.5)))]})

        assert align(pieces, embedder) == [{"S0": "S0"}, {"S0": "S0"}, {"S0": "S1"}]


class TestWindows:
    def test_overlapping_speech_and_short_leftovers_are_left_out(self):
        segments = [segment(0, 6, "S0"), segment(2, 4.5, "S1"), segment(6.0, 6.5, "S0")]

        assert speaker_alignment._spans(segments, "S0") == [(0.0, 2.0), (4.5, 6.0)]
        assert speaker_alignment._spans(segments, "S1") == []

    def test_long_turns_are_cut_into_windows(self):
        spans = speaker_alignment._spans([segment(0, 25, "S0")], "S0")

        assert spans == pytest.approx([(0, 25 / 3), (25 / 3, 50 / 3), (50 / 3, 25)])

    def test_the_longest_turns_are_used_up_to_the_cap(self, monkeypatch):
        monkeypatch.setattr(speaker_alignment, "MAX_SECONDS_PER_UNIT", 5.0)
        segments = [segment(0, 2, "S0"), segment(3, 7, "S0"), segment(8, 11, "S0")]

        assert speaker_alignment._spans(segments, "S0") == [(3.0, 7.0), (8.0, 11.0)]


class TestSegmentsWithoutAnEnd:
    def test_a_segment_ends_where_the_next_one_starts(self):
        segments = [segment(0, None, "S0"), segment(3, None, "S1"), segment(5, None, "S0"),
                    segment(8, 9.5, "S1")]

        assert speaker_alignment._spans(segments, "S0") == [(0.0, 3.0), (5.0, 8.0)]
        assert speaker_alignment._spans(segments, "S1") == [(3.0, 5.0), (8.0, 9.5)]

    def test_only_the_first_window_of_a_long_gap_is_used(self):
        segments = [segment(0, None, "S0"), segment(25, 27, "S1")]

        assert speaker_alignment._spans(segments, "S0") == [(0.0, speaker_alignment.WINDOW_SECONDS)]

    def test_the_last_segment_ends_with_the_audio(self):
        segments = [segment(0, None, "S0"), segment(3, None, "S1")]

        assert speaker_alignment._spans(segments, "S1", duration=7.0) == [(3.0, 7.0)]
        assert speaker_alignment._spans(segments, "S1") == []

    def test_nothing_past_the_end_of_the_audio_is_used(self):
        segments = [segment(0, None, "S0"), segment(5, None, "S1"), segment(9, None, "S0"),
                    segment(12, None, "S1")]

        assert speaker_alignment._spans(segments, "S1", duration=7.0) == [(5.0, 7.0)]
        assert speaker_alignment._spans(segments, "S0", duration=7.0) == [(0.0, 5.0)]

    def test_a_segment_starting_at_the_same_time_does_not_end_it(self):
        segments = [segment(0, None, "S0"), segment(0, 1, "S1"), segment(4, 6, "S0")]

        assert speaker_alignment._spans(segments, "S0") == [(1.0, 4.0), (4.0, 6.0)]

    def test_numbers_are_matched_by_voice(self):
        pieces = [Piece(FIRST, 0.0, [segment(0, None, "S0"), segment(3, None, "S1")], duration=6.0),
                  Piece(SECOND, 10.0, [segment(0, None, "S0"), segment(3, None, "S1")], duration=6.0)]
        embedder = Embedder({FIRST: [(0, 3, A), (3, 6, B)], SECOND: [(0, 3, B), (3, 6, A)]})

        assert align(pieces, embedder) == [{"S0": "S0", "S1": "S1"}, {"S0": "S1", "S1": "S0"}]
        assert embedder.spans == [(FIRST, ((0.0, 3.0),)), (FIRST, ((3.0, 6.0),)),
                                  (SECOND, ((0.0, 3.0),)), (SECOND, ((3.0, 6.0),))]


class TestNumbering:
    def test_first_piece_keeps_its_numbers_and_the_rest_follow_in_order_of_speaking(self):
        pieces = [Piece(FIRST, 0.0, [segment(0, 3, "S1"), segment(4, 7, "S0")]),
                  Piece(SECOND, 10.0, [segment(0, 3, "S1"), segment(4, 7, "S0")])]
        embedder = Embedder({FIRST: [(0, 3, A), (4, 7, B)], SECOND: [(0, 3, C), (4, 7, D)]})

        assert align(pieces, embedder) == [{"S1": "S1", "S0": "S0"}, {"S1": "S2", "S0": "S3"}]

    def test_without_the_embedder_later_pieces_get_new_numbers(self):
        pieces = [Piece(FIRST, 0.0, [segment(0, 3, "S0"), segment(4, 7, "S1")]),
                  Piece(SECOND, 10.0, []),
                  Piece(Path("third.wav"), 20.0, [segment(0, 3, "S1"), segment(4, 7, "S0")])]

        assert separate(pieces) == [{"S0": "S0", "S1": "S1"}, {}, {"S1": "S2", "S0": "S3"}]

    def test_pieces_before_anyone_speaks_do_not_count_as_the_first(self):
        pieces = [Piece(FIRST, 0.0, [segment(0, 3, None)]),
                  Piece(SECOND, 10.0, [segment(0, 3, "S1")]),
                  Piece(Path("third.wav"), 20.0, [segment(0, 3, "S0")])]

        assert separate(pieces) == [{}, {"S1": "S1"}, {"S0": "S2"}]

    def test_failing_embedder_is_left_to_the_caller(self):
        def broken(report):
            raise OSError("讀不到權重")

        pieces = [Piece(FIRST, 0.0, [segment(0, 3, "S0")]),
                  Piece(SECOND, 10.0, [segment(0, 3, "S0")])]
        with pytest.raises(OSError):
            align(pieces, broken)

    def test_the_embedder_tells_the_user_what_it_is_doing(self):
        reports: list[str] = []
        embedder = Embedder({FIRST: [(0, 3, A)], SECOND: [(0, 3, A)]})

        def downloading(report):
            report("下載權重...")
            return embedder(report)

        pieces = [Piece(FIRST, 0.0, [segment(0, 3, "S0")]),
                  Piece(SECOND, 10.0, [segment(0, 3, "S0")])]
        assert align(pieces, downloading, report=reports.append) == [{"S0": "S0"}, {"S0": "S0"}]
        assert reports == ["下載權重..."]


class TestConvergingToTheSpeakerCount:
    @staticmethod
    def voices(segments, vectors) -> dict:
        return {FIRST: [(s["start"], s["end"], vectors[s["speaker"]]) for s in segments]}

    def test_short_speakers_go_to_whoever_speaks_most_whatever_their_voice(self):
        segments = [segment(0, 20, "S0"), segment(21, 33, "S1"), segment(34, 40, "S2")]
        embedder = Embedder(self.voices(segments, {"S0": A, "S1": B, "S2": B}))

        assert converge([Piece(FIRST, 0.0, segments)], 2, embedder) == {
            "S0": "S0", "S1": "S1", "S2": "S0"}

    def test_short_speakers_go_from_the_least_talk_until_the_count_is_reached(self):
        segments = [segment(0, 30, "S0"), segment(31, 51, "S1"), segment(52, 57, "S2"),
                    segment(58, 61, "S3")]
        embedder = Embedder(self.voices(segments, {"S0": A, "S1": B, "S2": C, "S3": D}))

        assert converge([Piece(FIRST, 0.0, segments)], 3, embedder) == {
            "S0": "S0", "S1": "S1", "S2": "S2", "S3": "S0"}

    def test_speaker_without_an_embedding_goes_to_whoever_speaks_most(self):
        segments = [segment(0, 30, "S0"), segment(5, 17, "S2"), segment(31, 50, "S1")]
        embedder = Embedder(self.voices(segments, {"S0": A, "S1": B, "S2": C}))

        assert converge([Piece(FIRST, 0.0, segments)], 2, embedder) == {
            "S0": "S0", "S2": "S0", "S1": "S1"}

    @pytest.mark.parametrize("s2_starts, expected", [
        (39.0, "S0"),
        (39.1, "S1"),
    ])
    def test_two_speaking_at_the_same_time_for_a_second_are_not_merged(self, s2_starts, expected):
        segments = [segment(0, 20, "S0"), segment(20, 40, "S1"), segment(s2_starts, 55, "S2")]
        embedder = Embedder({FIRST: [(0, 20, voice(1, 0)), (20, 39, voice(0, 1)),
                                     (39, 55, voice(0.55, 0.835))]})

        assert converge([Piece(FIRST, 0.0, segments)], 2, embedder)["S2"] == expected

    @pytest.mark.parametrize("similarity, expected", [
        (0.45, {"S0": "S0", "S1": "S1", "S2": "S2"}),
        (0.55, {"S0": "S0", "S1": "S1", "S2": "S0"}),
    ])
    def test_stops_when_no_two_are_alike_enough(self, similarity, expected):
        segments = [segment(0, 15, "S0"), segment(16, 31, "S1"), segment(32, 47, "S2")]
        other = voice(similarity, 0, (1 - similarity ** 2) ** 0.5)
        embedder = Embedder(self.voices(segments, {"S0": voice(1, 0, 0), "S1": voice(0, 1, 0),
                                                   "S2": other}))

        assert converge([Piece(FIRST, 0.0, segments)], 2, embedder) == expected

    @pytest.mark.parametrize("speakers, expected", [
        (2, {"S0": "S0", "S1": "S1", "S2": "S0", "S3": "S1"}),
        (3, {"S0": "S0", "S1": "S1", "S2": "S0", "S3": "S3"}),
    ])
    def test_merges_the_most_alike_until_the_count_is_reached(self, speakers, expected):
        segments = [segment(0, 15, "S0"), segment(16, 31, "S1"), segment(32, 47, "S2"),
                    segment(48, 63, "S3")]
        embedder = Embedder(self.voices(segments, {
            "S0": voice(1, 0, 0, 0), "S1": voice(0, 1, 0, 0),
            "S2": voice(0.9, 0, 0.19 ** 0.5, 0), "S3": voice(0, 0.8, 0, 0.6)}))

        assert converge([Piece(FIRST, 0.0, segments)], speakers, embedder) == expected

    def test_merged_speakers_take_the_number_of_whoever_spoke_first(self):
        segments = [segment(0, 2, "S3"), segment(5, 35, "S1"), segment(36, 56, "S2")]
        embedder = Embedder(self.voices(segments, {"S1": A, "S2": B, "S3": C}))

        assert converge([Piece(FIRST, 0.0, segments)], 2, embedder) == {
            "S3": "S3", "S1": "S3", "S2": "S2"}

    def test_no_more_speakers_than_chosen_needs_no_embedding(self):
        segments = [segment(0, 3, "S0"), segment(4, 7, "S1"), segment(8, 9, None)]
        embedder = Embedder({})

        assert converge([Piece(FIRST, 0.0, segments)], 2, embedder) == {"S0": "S0", "S1": "S1"}
        assert embedder.opened == 0

    def test_failing_embedder_is_left_to_the_caller(self):
        def broken(report):
            raise OSError("讀不到權重")

        segments = [segment(0, 15, "S0"), segment(16, 31, "S1"), segment(32, 47, "S2")]
        with pytest.raises(OSError):
            converge([Piece(FIRST, 0.0, segments)], 2, broken)

    def test_speakers_are_counted_across_pieces(self, monkeypatch):
        monkeypatch.setattr(speaker_alignment, "MAX_SECONDS_PER_UNIT", 10.0)
        pieces = [Piece(FIRST, 0.0, [segment(0, 6, "S0"), segment(7, 30, "S1")]),
                  Piece(SECOND, 30.0, [segment(0, 6, "S0"), segment(7, 20, "S1"),
                                       segment(21, 32, "S2")])]
        embedder = Embedder({FIRST: [(0, 6, A), (7, 30, B)],
                             SECOND: [(0, 6, A), (7, 20, B), (21, 32, A)]})

        assert converge(pieces, 2, embedder) == {"S0": "S0", "S1": "S1", "S2": "S0"}
        assert [(audio, spans) for audio, spans in embedder.spans if (0.0, 6.0) in spans] == [
            (FIRST, ((0.0, 6.0),)), (SECOND, ((0.0, 6.0),))]

    def test_fragments_alike_each_other_do_not_force_two_people_together(self):
        basis = np.linalg.qr(np.random.default_rng(353).standard_normal((20, 20)))[0]
        common, fragment = basis[0], basis[1]
        vectors = {f"S{i}": 0.365 ** 0.5 * common + 0.635 ** 0.5 * basis[2 + i] for i in range(7)}
        vectors["S13"] = 0.97 * vectors["S3"] + (1 - 0.97 ** 2) ** 0.5 * basis[9]
        for k in range(6):
            vectors[f"S{7 + k}"] = 0.6125 * common + 0.525 ** 0.5 * fragment + 0.1 ** 0.5 * basis[10 + k]
        talk = {**{f"S{i}": 40.0 + 10 * i for i in range(7)},
                "S7": 1.5, "S8": 2.4, "S9": 3.1, "S10": 5.0, "S11": 8.2, "S12": 8.4, "S13": 30.0}
        segments, clock = [], 0.0
        for label, seconds in talk.items():
            segments.append(segment(clock, clock + seconds, label))
            clock += seconds + 1.0
        embedder = Embedder(self.voices(segments, vectors))

        merged = converge([Piece(FIRST, 0.0, segments)], 7, embedder)

        assert merged == {**{f"S{i}": f"S{i}" for i in range(7)},
                          **{f"S{7 + k}": "S6" for k in range(6)}, "S13": "S3"}
