from app.transcription import tail_loss

END = 1842.35
COVERED = 1815.60
SEGMENTS = [{"start": 1812.98, "end": COVERED}]


def test_truncated_output_with_less_than_a_minute_left_is_tail_loss():
    assert tail_loss.tail_loss_from(SEGMENTS, start=0.0, end=END, silences=(),
                                    covered_until=COVERED, truncated=True) == COVERED


def test_output_that_ended_by_itself_keeps_the_one_minute_margin():
    assert tail_loss.tail_loss_from(SEGMENTS, start=0.0, end=END, silences=()) is None


def test_covered_point_without_truncation_keeps_the_one_minute_margin():
    assert tail_loss.tail_loss_from(SEGMENTS, start=0.0, end=END, silences=(),
                                    covered_until=COVERED) is None


def test_truncated_output_followed_only_by_silence_is_not_tail_loss():
    silences = [(COVERED + 0.5, END)]
    assert tail_loss.tail_loss_from(SEGMENTS, start=0.0, end=END, silences=silences,
                                    covered_until=COVERED, truncated=True) is None
