"""語言模型的 Strata 轉接器（#442）：送出什麼請求、怎麼看待回應，以及等多久。

用 httpx 內建的假傳輸，不開埠、不連線。會議的內容都是編的。
"""
import asyncio
import gc
import json
import ssl
import threading
import time
import traceback

import httpx
import pytest
from pydantic import BaseModel

from app.core.error_codes import ErrorCode, Failure, TaskFailedError, describe
from app.exceptions import AppError
from app.language_model import (
    LanguageModelCancelled, LanguageModelNotOpen, LanguageModelNotReleased, Message, strata)
from app.language_model.strata import StrataLanguageModel
from app.runtime.run_mode import RunModeClosedError
from tests.support.fake_strata import (
    ADDRESS, BUSY, PATIENCE, RELEASED, FakeStrata, SilentStrata, chat_reply, error_reply, refused_format)

SECRET = "王小明說預算改成八十萬"
"""認得出來的一段會議內容：送出去的、回來的、例外裡的都用它，日誌與例外裡都不能有。"""


class Minutes(BaseModel):
    """測試要的回覆格式。"""
    summary: str
    count: int


def never() -> bool:
    """使用者沒有取消。"""
    return False


# ── 問一次 ──────────────────────────────────────────────────────────────


def test_asking_returns_the_checked_reply():
    raw = json.dumps({"summary": SECRET, "count": 2}, ensure_ascii=False)
    server = FakeStrata(chat_reply(raw))

    reply = server.model().ask(
        [Message("system", "整理會議"), Message("user", SECRET)], Minutes, cancelled=never)

    assert reply.value == Minutes(summary=SECRET, count=2)
    assert reply.raw == raw
    assert reply.model == "qwen4-35b-a3b"
    [request] = server.requests
    assert (request.method, str(request.url)) == ("POST", f"{ADDRESS}/v1/chat/completions")
    assert server.bodies[0]["messages"] == [{"role": "system", "content": "整理會議"},
                                            {"role": "user", "content": SECRET}]


def test_the_request_asks_for_the_format_without_thinking_and_names_every_sampling_setting():
    server = FakeStrata(chat_reply('{"summary": "好", "count": 1}'))

    server.model().ask([Message("user", "整理")], Minutes, cancelled=never)

    [body] = server.bodies
    assert body["model"] == "qwen4-35b-a3b"
    assert body["response_format"]["type"] == "json_schema"
    schema = body["response_format"]["json_schema"]
    assert schema["name"]
    assert schema["schema"]["type"] == "object"
    assert schema["schema"]["properties"].keys() == {"summary", "count"}
    # 思考關掉
    assert body["reasoning_effort"] == "none"
    # 沒寫的設定，Strata 會用它自己的（使用者在 Strata 的聊天頁改的也算），所以每一項都寫明
    assert {key: body[key] for key in ("temperature", "top_p", "top_k", "min_p")} == {
        "temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0}
    # 不扣重複：JSON 的欄位名與片段編號本來就會重複
    assert {key: body[key] for key in ("presence_penalty", "frequency_penalty",
                                       "repetition_penalty")} == {
        "presence_penalty": 0, "frequency_penalty": 0, "repetition_penalty": 1}
    assert body["max_tokens"] == 8192
    # 一次收完：Strata 在串流途中出錯時，HTTP 狀態碼照樣是 200
    assert body["stream"] is False
    # 會議的內容不留給下一次用，也就不會寫到 Strata 的硬碟資料夾
    assert body["strata_checkpoint"] is False


def test_without_a_model_name_the_program_uses_the_model_it_has():
    server = FakeStrata(chat_reply('{"summary": "好", "count": 1}'))

    server.model(name="").ask([Message("user", "整理")], Minutes, cancelled=never)

    assert "model" not in server.bodies[0]


GOOD = '{"summary": "好", "count": 1}'
BAD_FORMAT = [
    pytest.param(chat_reply('{"summary": "少了一個欄位"}'), id="missing-field"),
    pytest.param(chat_reply("好的，以下是整理："), id="not-json"),
    pytest.param(chat_reply(""), id="empty"),
    pytest.param(refused_format(f"model output failed the JSON Schema at /summary: '{SECRET}' is not"),
                 id="refused-by-strata"),
]
"""格式不合格的樣子：回來的內容檢查不過，或 Strata 自己檢查不過（502，structured.py 的 validated_json）。"""


@pytest.mark.parametrize("bad", BAD_FORMAT)
def test_a_reply_in_the_wrong_format_is_asked_for_once_more(bad):
    server = FakeStrata(bad, chat_reply(GOOD))

    reply = server.model().ask([Message("user", "整理")], Minutes, cancelled=never)

    assert reply.value == Minutes(summary="好", count=1)
    first, second = server.bodies
    # 種子要換：沒給種子時 Strata 固定用 0，照原樣重問幾乎會拿到同一份回覆
    assert (first.pop("seed"), second.pop("seed")) == (1, 2)
    assert first == second


@pytest.mark.parametrize("bad", BAD_FORMAT)
def test_a_second_reply_in_the_wrong_format_is_a_failure_with_its_own_code(bad):
    server = FakeStrata(bad)

    with pytest.raises(TaskFailedError) as failed:
        server.model().ask([Message("user", "整理")], Minutes, cancelled=never)

    assert describe(failed.value).code == ErrorCode.LANGUAGE_MODEL_BAD_ANSWER
    assert len(server.requests) == 2


@pytest.mark.parametrize("refused", [httpx.ConnectError(SECRET), httpx.ConnectTimeout(SECRET)])
def test_asking_while_the_language_model_is_not_open_is_a_state_to_wait_in(refused):
    server = FakeStrata(refused)

    with pytest.raises(LanguageModelNotOpen):
        server.model().ask([Message("user", "整理")], Minutes, cancelled=never)

    assert len(server.requests) == 1


@pytest.mark.parametrize("reply, code, detail", [
    # 位址或名稱不對，或對方要金鑰
    (error_reply(401, SECRET), ErrorCode.LANGUAGE_MODEL_SETTINGS, "HTTP 401"),
    (error_reply(403, SECRET), ErrorCode.LANGUAGE_MODEL_SETTINGS, "HTTP 403"),
    (error_reply(404, SECRET), ErrorCode.LANGUAGE_MODEL_SETTINGS, "HTTP 404"),
    # 其他：對方回報錯誤
    (error_reply(400, SECRET), ErrorCode.LANGUAGE_MODEL_FAILED, "HTTP 400"),
    (error_reply(429, SECRET), ErrorCode.LANGUAGE_MODEL_FAILED, "HTTP 429"),
    (error_reply(500, SECRET), ErrorCode.LANGUAGE_MODEL_FAILED, "HTTP 500"),
    (error_reply(503, SECRET), ErrorCode.LANGUAGE_MODEL_FAILED, "HTTP 503"),
    # 太久沒有回應、回覆到一半斷線
    (httpx.ReadTimeout(SECRET), ErrorCode.LANGUAGE_MODEL_FAILED, "600 秒沒有回應"),
    (httpx.ReadError(SECRET), ErrorCode.LANGUAGE_MODEL_FAILED, "連線中斷"),
    (httpx.RemoteProtocolError(SECRET), ErrorCode.LANGUAGE_MODEL_FAILED, "連線中斷"),
    # 位址上的不是 OpenAI 相容的程式
    ((200, f"<html>{SECRET}</html>"), ErrorCode.LANGUAGE_MODEL_FAILED, "看不懂它的回應"),
    ((200, {"answer": SECRET}), ErrorCode.LANGUAGE_MODEL_FAILED, "看不懂它的回應"),
    ((200, [SECRET]), ErrorCode.LANGUAGE_MODEL_FAILED, "看不懂它的回應"),
])
def test_other_failures_have_their_own_code_and_are_not_retried_here(reply, code, detail):
    server = FakeStrata(reply)

    with pytest.raises(TaskFailedError) as failed:
        server.model().ask([Message("user", "整理")], Minutes, cancelled=never)

    assert describe(failed.value) == Failure(code, detail)
    assert len(server.requests) == 1


# ── 內容不外流 ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("reply", [
    chat_reply(json.dumps({"summary": SECRET, "count": 1})),
    chat_reply(f"好的，{SECRET}"),
    chat_reply(json.dumps({"summary": "好", "count": SECRET})),
    error_reply(502, SECRET), error_reply(404, SECRET), error_reply(500, SECRET),
    (200, {"answer": SECRET}), (200, SECRET),
    httpx.ConnectError(SECRET), httpx.ReadTimeout(SECRET), httpx.ReadError(SECRET),
])
def test_what_is_sent_and_replied_never_reaches_the_log_or_an_exception(reply, app_log):
    seen = ""
    try:
        FakeStrata(reply).model().ask([Message("user", SECRET)], Minutes, cancelled=never)
    except AppError as error:
        # 任務失敗時整個例外（連同它接著的例外）都寫進日誌，細節還會存進資料庫、顯示在畫面上
        seen = "".join(traceback.format_exception(error)) + repr(error) + str(error)
        assert error.__cause__ is None and error.__context__ is None
    assert SECRET not in seen
    assert SECRET not in "\n".join(app_log)


def test_an_exception_about_a_message_that_cannot_be_sent_does_not_carry_it():
    # 不成對的代理字元寫不成 UTF-8，Python 的例外帶著整份請求
    with pytest.raises(TaskFailedError) as failed:
        FakeStrata(chat_reply(GOOD)).model().ask(
            [Message("user", SECRET + "\ud83d")], Minutes, cancelled=never)

    assert describe(failed.value).code == ErrorCode.LANGUAGE_MODEL_FAILED
    assert failed.value.__cause__ is None and failed.value.__context__ is None
    assert SECRET not in repr(failed.value)


def test_a_reply_or_a_message_written_to_the_log_does_not_show_its_content():
    message = Message("user", SECRET)
    raw = json.dumps({"summary": SECRET, "count": 1}, ensure_ascii=False)
    reply = FakeStrata(chat_reply(raw)).model().ask([message], Minutes, cancelled=never)

    assert SECRET not in f"{message} {message!r} {reply} {reply!r} {[message, reply]}"
    assert "qwen4-35b-a3b" in repr(reply)


def test_asking_once_more_is_written_to_the_log(app_log):
    FakeStrata(chat_reply(SECRET), chat_reply(GOOD)).model().ask(
        [Message("user", SECRET)], Minutes, cancelled=never)

    [line] = app_log
    assert "格式" in line and "重問一次" in line


# ── 取消 ────────────────────────────────────────────────────────────────


def test_cancelling_while_waiting_for_the_reply_drops_the_request_at_once():
    server = SilentStrata()
    started = time.monotonic()

    with pytest.raises(LanguageModelCancelled):
        # 請求一送到就取消
        server.model().ask([Message("user", "整理")], Minutes, cancelled=lambda: server.received > 0)

    assert server.dropped == 1
    assert time.monotonic() - started < PATIENCE


def test_an_error_while_the_request_is_dropped_is_not_written_to_the_log(caplog):
    # 沒有人收走的例外，asyncio 在回收它時會連原文一起寫進日誌
    received = threading.Event()

    async def breaks_when_dropped(request):
        received.set()
        try:
            await asyncio.sleep(PATIENCE)
        except asyncio.CancelledError:
            raise RuntimeError(SECRET) from None

    model = StrataLanguageModel(ADDRESS, "", transport=httpx.MockTransport(breaks_when_dropped))
    with pytest.raises(LanguageModelCancelled):
        model.ask([Message("user", "整理")], Minutes, cancelled=received.is_set)

    gc.collect()
    assert caplog.text == ""


def test_a_request_cancelled_beforehand_is_never_sent():
    server = FakeStrata(chat_reply(GOOD))

    with pytest.raises(LanguageModelCancelled):
        server.model().ask([Message("user", "整理")], Minutes, cancelled=lambda: True)

    assert server.requests == []


def test_cancelling_after_a_bad_reply_does_not_ask_again():
    server = FakeStrata(chat_reply("不是 JSON"))

    with pytest.raises(LanguageModelCancelled):
        server.model().ask([Message("user", "整理")], Minutes,
                           cancelled=lambda: len(server.requests) > 0)

    assert len(server.requests) == 1


def test_when_the_cancel_check_itself_fails_the_request_is_dropped_too():
    # 應用程式關閉時，查取消旗標會拋例外（RunModeClosedError）
    server = SilentStrata()

    def closing() -> bool:
        if server.received:
            raise RunModeClosedError("執行模式已經關閉")
        return False

    with pytest.raises(RunModeClosedError):
        server.model().ask([Message("user", "整理")], Minutes, cancelled=closing)

    assert server.dropped == 1


# ── 怎麼連 ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("address", [ADDRESS, f"{ADDRESS}/", f"{ADDRESS}/v1", f"{ADDRESS}/v1/"])
def test_the_address_may_end_in_the_openai_path(address):
    # 別的程式要填的位址通常帶著 /v1；讓出顯示卡的請求不在它底下
    server = FakeStrata(RELEASED, chat_reply(GOOD))
    model = server.model(address=address)

    model.release(cancelled=never)
    model.ask([Message("user", "整理")], Minutes, cancelled=never)

    assert [str(request.url) for request in server.requests] == [
        f"{ADDRESS}/unload", f"{ADDRESS}/v1/chat/completions"]


def test_the_reply_may_take_minutes_but_connecting_may_not():
    server = FakeStrata(chat_reply(GOOD))
    server.model().ask([Message("user", "整理")], Minutes, cancelled=never)

    limits = server.requests[0].extensions["timeout"]
    # 載入語言模型要 81～86 秒，之後才開始讀請求、寫回覆，中間沒有任何回應
    assert limits["read"] >= 5 * 60
    # Windows 連一個沒有人聽的埠，約兩秒才被拒絕
    assert limits["connect"] <= 0.5


def test_a_request_does_not_load_the_certificates_it_has_no_use_for(
        monkeypatch, no_real_language_model):
    # 只連 http。載入整份 CA 憑證在 Windows 上要 0.2 秒，語言模型沒有開時，每個本機的任務都會多等這麼久
    monkeypatch.setattr(ssl, "create_default_context",
                        lambda *_, **__: pytest.fail("載入了 CA 憑證"))

    # 假的傳輸不經過這一步：用真的去連，由 no_real_language_model 擋下
    StrataLanguageModel(ADDRESS, "").release(cancelled=never)

    assert no_real_language_model
    no_real_language_model.clear()


def test_the_system_proxy_is_not_used(monkeypatch, no_real_language_model):
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://proxy.example:3128")
    monkeypatch.delenv("no_proxy", raising=False)

    with pytest.raises(LanguageModelNotOpen):
        StrataLanguageModel(ADDRESS, "").ask([Message("user", SECRET)], Minutes, cancelled=never)

    # 只試著連語言模型的位址，沒有連代理
    assert no_real_language_model == [("127.0.0.1", 8080)]
    no_real_language_model.clear()


def test_a_redirect_is_not_followed():
    # 跟著轉址的話，會議的內容會送到別的地方
    server = FakeStrata((307, "", {"location": "http://elsewhere.example/v1/chat/completions"}))

    with pytest.raises(TaskFailedError) as failed:
        server.model().ask([Message("user", SECRET)], Minutes, cancelled=never)

    assert describe(failed.value) == Failure(ErrorCode.LANGUAGE_MODEL_FAILED, "HTTP 307")
    assert [str(request.url) for request in server.requests] == [f"{ADDRESS}/v1/chat/completions"]


# ── 有沒有開 ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("reply", [
    (200, {"object": "list", "data": [{"id": "qwen4-35b-a3b", "status": {"value": "unloaded"}}]}),
    error_reply(401, SECRET),
])
def test_any_response_from_the_program_means_it_is_open(reply):
    server = FakeStrata(reply)

    assert server.model().is_open()

    # 只問這一個：Strata 的文件寫明它不會載入語言模型（docs/DETAILS.md 的 Metadata）
    [request] = server.requests
    assert (request.method, str(request.url)) == ("GET", f"{ADDRESS}/v1/models")


@pytest.mark.parametrize("silent", [
    httpx.ConnectError(SECRET), httpx.ConnectTimeout(SECRET), httpx.ReadTimeout(SECRET),
    httpx.RemoteProtocolError(SECRET),
])
def test_no_response_from_the_program_means_it_is_not_open(silent):
    assert not FakeStrata(silent).model().is_open()


def test_asking_whether_it_is_open_is_quick():
    server = FakeStrata((200, {}))
    server.model().is_open()

    limits = server.requests[0].extensions["timeout"]
    assert limits["connect"] <= 0.5
    assert limits["read"] <= 5


# ── 請它讓出顯示卡 ──────────────────────────────────────────────────────

@pytest.fixture
def quick_release(monkeypatch):
    """每 0.01 秒再問一次、最多等 0.1 秒：測試不必真的等。"""
    monkeypatch.setattr(strata, "RELEASE_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(strata, "RELEASE_WAIT_SECONDS", 0.1)


@pytest.mark.parametrize("reply", [
    RELEASED,
    (200, {"status": "not loaded"}),
    httpx.ConnectError(SECRET), httpx.ConnectTimeout(SECRET),  # 沒有開
])
def test_the_card_is_free_once_the_model_is_out_or_was_never_there(reply):
    server = FakeStrata(reply)

    server.model().release(cancelled=never)

    assert len(server.requests) == 1


def test_the_release_request_is_one_strata_accepts():
    server = FakeStrata(RELEASED)

    server.model().release(cancelled=never)

    [request] = server.requests
    # 不帶 ?wait=：wait=1 是等 300 秒，而且我們斷線之後它還會繼續等，再把語言模型卸掉
    assert (request.method, str(request.url)) == ("POST", f"{ADDRESS}/unload")
    # 不是 JSON 時 Strata 回 415（server.py 的 _own_page）
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {}
    # Strata 結束引擎最久要 45 秒，圖片的部分另外要 20 秒：等不到就放棄的話，會在顯示卡還沒放開時開始轉錄
    assert request.extensions["timeout"]["read"] >= 60


def test_while_it_is_busy_it_is_asked_again_until_it_lets_go(quick_release):
    server = FakeStrata(BUSY, BUSY, RELEASED)

    server.model().release(cancelled=never)

    assert len(server.requests) == 3


def test_a_language_model_closed_while_waiting_has_let_go(quick_release):
    server = FakeStrata(BUSY, httpx.ConnectError(SECRET))

    server.model().release(cancelled=never)

    assert len(server.requests) == 2


def test_waiting_for_a_busy_language_model_has_a_limit(quick_release):
    server = FakeStrata(BUSY)

    with pytest.raises(LanguageModelNotReleased, match="正在使用中"):
        server.model().release(cancelled=never)

    assert len(server.requests) > 1
    # 上限只管「回 409、再問一次」：最後一次的請求照樣等得到它結束引擎
    assert server.requests[-1].extensions["timeout"]["read"] >= 60


def test_the_log_says_when_the_wait_begins_and_how_long_it_may_take(app_log):
    server = FakeStrata(BUSY)

    # 收到第一個 409 就取消，不真的等
    server.model().release(cancelled=lambda: len(server.requests) > 0)

    [line] = app_log
    assert "正在使用中" in line and "300 秒" in line


def test_waiting_is_written_to_the_log_once(quick_release, app_log):
    FakeStrata(BUSY, BUSY, BUSY, RELEASED).model().release(cancelled=never)

    assert len([line for line in app_log if "正在使用中" in line]) == 1


@pytest.mark.parametrize("reply, reason", [
    ((200, {"status": "unsupported"}), "不支援"),
    ((200, {"status": SECRET}), "看不懂它的回應"),
    ((200, SECRET), "看不懂它的回應"),
    (error_reply(404, SECRET), "HTTP 404"),
    (error_reply(503, SECRET), "HTTP 503"),
    (httpx.ReadTimeout(SECRET), "90 秒沒有回應"),
    (httpx.ReadError(SECRET), "連線中斷"),
])
def test_not_letting_go_is_an_error_whose_reason_can_be_logged(reply, reason):
    server = FakeStrata(reply)

    with pytest.raises(LanguageModelNotReleased) as kept:
        server.model().release(cancelled=never)

    assert reason in str(kept.value)
    assert SECRET not in "".join(traceback.format_exception(kept.value))
    assert len(server.requests) == 1


def test_cancelling_while_it_is_letting_go_returns_at_once():
    server = SilentStrata()
    started = time.monotonic()

    server.model().release(cancelled=lambda: server.received > 0)

    assert server.dropped == 1
    assert time.monotonic() - started < PATIENCE


def test_cancelling_between_two_requests_returns_at_once():
    server = FakeStrata(BUSY)
    started = time.monotonic()

    server.model().release(cancelled=lambda: len(server.requests) > 0)

    assert len(server.requests) == 1
    assert time.monotonic() - started < PATIENCE


def test_a_task_cancelled_beforehand_does_not_unload_the_model():
    server = FakeStrata(RELEASED)

    server.model().release(cancelled=lambda: True)

    assert server.requests == []
