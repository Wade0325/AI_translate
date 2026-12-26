import pytest

from tools.eval import selftest
from tools.eval.phon import homophone


@pytest.mark.parametrize(("heard", "meant"), selftest.HOMOPHONES)
def test_accent_merged_syllables_count_as_homophones(heard, meant):
    assert homophone(heard, meant)


@pytest.mark.parametrize(("a", "b"), selftest.NOT_HOMOPHONES)
def test_near_misses_outside_the_merge_rules_are_not_homophones(a, b):
    assert not homophone(a, b)
