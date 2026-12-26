import pytest

from app.core.config import get_settings
from app.transcription import continuation


def segment(start: float, end: float, speaker: str | None = "S0", text: str = "x") -> dict:
    return {"start": start, "end": end, "speaker": speaker, "text": text}


@pytest.fixture
def overlap(monkeypatch):
    monkeypatch.setattr(get_settings(), "continuation_overlap_seconds", 4.0)


class TestSplice:
    def test_without_a_common_pause_segments_go_to_the_side_of_their_middle(self):
        earlier = [segment(5.0, 8.0, text="前1"), segment(7.5, 10.5, "S1", "前2"),
                   segment(10.0, 12.0, text="前3")]
        later = [segment(6.0, 9.0, text="後1"), segment(8.5, 11.5, "S1", "後2"),
                 segment(11.0, 14.0, text="後3"), segment(14.5, 16.0, text="後4")]

        spliced = continuation.splice(earlier, later, overlap=(6.0, 12.0))

        assert [s["text"] for s in spliced] == ["前1", "前2", "前3", "後3", "後4"]

    def test_segments_are_kept_whole_at_the_latest_common_pause(self):
        earlier = [segment(6.5, 9.0, text="前1"), segment(9.5, 12.0, text="前2")]
        later = [segment(6.0, 8.9, text="後1"), segment(9.2, 12.3, text="後2")]

        spliced = continuation.splice(earlier, later, overlap=(6.0, 12.0))

        assert [s["text"] for s in spliced] == ["前1", "後2"]


class TestMatchSpeakers:
    def test_speaker_heard_only_after_the_overlap_gets_a_new_number(self):
        earlier = [segment(0.0, 5.0, "S1"), segment(6.0, 9.0, "S0"), segment(9.5, 11.0, "S1")]
        later = [segment(6.0, 9.0, "S0"), segment(9.5, 11.0, "S0"), segment(13.0, 15.0, "S1")]

        assert continuation.match_speakers(earlier, later, overlap=(6.0, 12.0)) == {
            "S0": "S0", "S1": "S2"}

    def test_without_anyone_speaking_in_the_overlap_numbers_are_kept(self):
        earlier = [segment(0.0, 5.0, "S0")]
        later = [segment(13.0, 15.0, "S0"), segment(15.0, 16.0, "S1")]

        assert continuation.match_speakers(earlier, later, overlap=(6.0, 12.0)) == {
            "S0": "S0", "S1": "S1"}

    def test_segments_without_a_speaker_are_left_alone(self):
        earlier = [segment(6.0, 9.0, None), segment(9.0, 11.0, "S0")]
        later = [segment(6.0, 9.0, None), segment(9.0, 11.0, "S1"), segment(12.0, 13.0, None)]

        assert continuation.match_speakers(earlier, later, overlap=(6.0, 12.0)) == {"S1": "S0"}
        spliced = continuation.splice(earlier, later, overlap=(6.0, 11.0))
        assert [s["speaker"] for s in spliced] == [None, "S0", None]

    def test_speaker_probabilities_follow_the_matched_numbers(self):
        earlier = [segment(6.0, 8.0, "S0"), segment(8.5, 10.5, "S1")]
        later = [{**segment(6.0, 8.0, "S1"), "speaker_probs": {"S1": 0.9, "S0": 0.1}},
                 {**segment(8.5, 10.5, "S0"), "speaker_probs": {"S0": 0.8, "S1": 0.2}},
                 {**segment(13.0, 15.0, "S0"), "speaker_probs": {"S0": 0.6, "S1": 0.3, "S7": 0.1}}]

        spliced = continuation.splice(earlier, later, overlap=(6.0, 12.0))

        assert [(s["speaker"], s.get("speaker_probs")) for s in spliced] == [
            ("S0", None), ("S1", None), ("S1", {"S1": 0.6, "S0": 0.3})]


class TestOnePersonSplitInTwo:
    EARLIER = [segment(0.0, 8.0, "S0"), segment(10.0, 16.0, "S1"), segment(17.0, 24.0, "S1"),
               segment(25.0, 31.0, "S1"), segment(32.0, 36.0, "S1"), segment(37.0, 40.0, "S1")]
    OVERLAP = (10.0, 40.0)

    def test_both_halves_keep_the_earlier_number(self):
        later = [segment(10.0, 16.0, "S0", "後1"), segment(17.0, 24.0, "S0", "後2"),
                 segment(25.0, 31.0, "S0", "後3"), segment(32.0, 36.0, "S0", "後4"),
                 segment(37.0, 40.0, "S1", "後5"), segment(41.0, 46.0, "S1", "後6")]

        assert continuation.match_speakers(self.EARLIER, later, overlap=self.OVERLAP) == {
            "S0": "S1", "S1": "S1"}
        spliced = continuation.splice(self.EARLIER, later, overlap=self.OVERLAP)
        assert [s["speaker"] for s in spliced] == ["S0", "S1", "S1", "S1", "S1", "S1", "S1"]

    @pytest.mark.parametrize("earlier, later", [
        (EARLIER, [segment(10.0, 31.0, "S0"), segment(32.0, 36.0, "S0"), segment(39.0, 42.0, "S1")]),
        (EARLIER[:3] + [segment(25.0, 29.0, "S1")],
         [segment(10.0, 16.0, "S0"), segment(17.0, 24.0, "S0"), segment(26.0, 36.0, "S1")]),
        (EARLIER, [segment(10.0, 36.0, "S0"), segment(17.0, 24.0, "S1"), segment(37.0, 40.0, "S0")]),
    ], ids=["brief", "mostly_unheard", "talking_over"])
    def test_two_different_people_are_not_merged(self, earlier, later):
        assert continuation.match_speakers(earlier, later, overlap=self.OVERLAP) == {
            "S0": "S1", "S1": "S2"}

    def test_without_enough_evidence_the_next_pair_is_matched_one_to_one(self):
        earlier = [*self.EARLIER[:2], segment(17.0, 24.0, "S1"), segment(20.0, 21.0, "S2"),
                   *self.EARLIER[3:]]
        later = [segment(10.0, 36.0, "S0"), segment(17.0, 24.0, "S1"), segment(37.0, 40.0, "S0")]

        assert continuation.match_speakers(earlier, later, overlap=self.OVERLAP) == {
            "S0": "S1", "S1": "S2"}

    def test_the_log_says_why_without_what_was_said(self, app_log):
        later = [segment(10.0, 36.0, "S0", "後1"), segment(37.0, 40.0, "S1", "後2"),
                 segment(41.0, 46.0, "S2", "後3")]

        continuation.match_speakers(self.EARLIER, later, overlap=self.OVERLAP)

        assert app_log[-1].endswith(
            "接續的說話者配對（接續段→前段）：S0→S1（同時說話 23.0 秒）；"
            "S1→S1（同時說話 3.0 秒，佔重疊區的 100%，和 S0 是同一個人）；S2→S2（新編號）")
        assert not any("後" in entry for entry in app_log)


class TestResumePoint:
    def test_overlaps_back_to_the_latest_pause_before_it(self, overlap):
        assert continuation.resume_point(20.0, (13.0, 15.5, 16.5, 19.0)) == 15.5

    def test_without_a_pause_nearby_overlaps_by_the_setting(self, overlap):
        assert continuation.resume_point(20.0, (10.0,)) == 16.0
        assert continuation.resume_point(20.0, None) == 16.0

    def test_stopping_near_the_start_overlaps_at_most_half_of_it(self, overlap):
        assert continuation.resume_point(6.0, (2.5,)) == 3.0

    def test_is_rounded_to_milliseconds_like_the_cut(self, overlap):
        assert continuation.resume_point(20.00049, None) == 16.0
