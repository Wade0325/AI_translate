"""語言模型的契約測試：同一組測試跑 Strata 轉接器（假的傳輸）與假的語言模型（#442）。

會議的測試都用假的語言模型；它在每種情形的結果要和真的轉接器相同，那些測試才算數。
"""
import itertools

import httpx
import pytest
from pydantic import BaseModel, field_validator

from app.core.error_codes import ErrorCode, TaskFailedError
from app.language_model import (
    LanguageModelCancelled, LanguageModelNotOpen, LanguageModelNotReleased, Message)
from tests.support.fake_language_model import BREAKS, FakeLanguageModel
from tests.support.fake_strata import (
    RELEASED, FakeStrata, SilentStrata, chat_reply, error_reply)


class Minutes(BaseModel):
    summary: str


class KnownMinutes(BaseModel):
    """自己寫的檢查碰到沒看過的內容時拋 KeyError，原文就是那段內容。"""
    summary: str

    @field_validator("summary")
    @classmethod
    def known(cls, summary: str) -> str:
        return {"預算下週再談": "預算下週再談"}[summary]


GOOD = '{"summary": "預算下週再談"}'
BAD = '{"title": "欄位不對"}'
MESSAGES = [Message("user", "整理")]


class Strata:
    """接上假傳輸的 Strata 轉接器。"""

    def replying(self, *steps):
        return FakeStrata(*(httpx.ReadError("") if step is BREAKS else chat_reply(step)
                            for step in steps)).model()

    def not_open(self):
        return FakeStrata(httpx.ConnectError("")).model()

    def not_responding(self):
        return SilentStrata().model()

    def closed_while_replying(self):
        """語言模型，以及問它時給的 ``cancelled``：假的靠它在回覆到一半時關掉。"""
        return FakeStrata(httpx.ReadError("")).model(), never

    def letting_go(self):
        return FakeStrata(RELEASED).model()

    def not_letting_go(self):
        return FakeStrata(error_reply(503, "")).model()


class Fake:
    """假的語言模型。"""

    def replying(self, *steps):
        return FakeLanguageModel(steps)

    def not_open(self):
        model = FakeLanguageModel()
        model.opened = False
        return model

    def not_responding(self):
        model = FakeLanguageModel()
        model.hang()
        return model

    def closed_while_replying(self):
        model = FakeLanguageModel([GOOD])
        model.hang()
        looks = itertools.count()

        def close_at_the_second_look() -> bool:
            if next(looks):
                model.opened = False
            return False

        return model, close_at_the_second_look

    def letting_go(self):
        return FakeLanguageModel()

    def not_letting_go(self):
        model = FakeLanguageModel()
        model.release_error = LanguageModelNotReleased("HTTP 503")
        return model


@pytest.fixture(params=[Strata, Fake])
def language_model(request):
    return request.param()


def never() -> bool:
    return False


def soon():
    """第一次問時還沒取消，之後就取消了。"""
    asked = itertools.count()
    return lambda: next(asked) > 0


# ── 問一次 ──────────────────────────────────────────────────────────────


def test_a_reply_in_the_asked_format(language_model):
    reply = language_model.replying(GOOD).ask(MESSAGES, Minutes, cancelled=never)

    assert reply.value == Minutes(summary="預算下週再談")
    assert reply.raw == GOOD
    assert reply.model


def test_a_wrong_format_is_asked_for_once_more(language_model):
    model = language_model.replying(BAD, GOOD, GOOD)
    assert model.ask(MESSAGES, Minutes, cancelled=never).raw == GOOD


@pytest.mark.parametrize("steps, code", [
    ([BAD, BAD], ErrorCode.LANGUAGE_MODEL_BAD_ANSWER),
    ([BREAKS], ErrorCode.LANGUAGE_MODEL_FAILED),
    ([BAD, BREAKS], ErrorCode.LANGUAGE_MODEL_FAILED),
])
def test_failures_carry_the_language_models_own_codes(language_model, steps, code):
    with pytest.raises(TaskFailedError) as failed:
        language_model.replying(*steps).ask(MESSAGES, Minutes, cancelled=never)
    assert failed.value.failure.code == code


def test_a_check_that_breaks_on_the_reply_counts_as_a_wrong_format(language_model):
    unknown = '{"summary": "王小明說預算改成八十萬"}'

    assert language_model.replying(unknown, GOOD).ask(
        MESSAGES, KnownMinutes, cancelled=never).raw == GOOD
    with pytest.raises(TaskFailedError) as failed:
        language_model.replying(unknown, unknown).ask(MESSAGES, KnownMinutes, cancelled=never)
    assert failed.value.failure.code == ErrorCode.LANGUAGE_MODEL_BAD_ANSWER


def test_asking_while_it_is_not_open(language_model):
    with pytest.raises(LanguageModelNotOpen):
        language_model.not_open().ask(MESSAGES, Minutes, cancelled=never)


def test_closing_it_while_it_replies_is_a_failure(language_model):
    model, cancelled = language_model.closed_while_replying()
    with pytest.raises(TaskFailedError) as failed:
        model.ask(MESSAGES, Minutes, cancelled=cancelled)
    assert failed.value.failure.code == ErrorCode.LANGUAGE_MODEL_FAILED


def test_cancelling_a_request(language_model):
    with pytest.raises(LanguageModelCancelled):
        language_model.replying(GOOD).ask(MESSAGES, Minutes, cancelled=lambda: True)
    with pytest.raises(LanguageModelCancelled):
        language_model.not_responding().ask(MESSAGES, Minutes, cancelled=soon())


# ── 有沒有開、讓出 ──────────────────────────────────────────────────────


def test_whether_it_is_open(language_model):
    assert language_model.letting_go().is_open()
    assert not language_model.not_open().is_open()


def test_releasing_returns_once_the_card_is_free_or_the_user_cancels(language_model):
    language_model.letting_go().release(cancelled=never)
    language_model.not_open().release(cancelled=never)
    language_model.not_responding().release(cancelled=soon())


def test_not_letting_go_is_an_error(language_model):
    with pytest.raises(LanguageModelNotReleased):
        language_model.not_letting_go().release(cancelled=never)
