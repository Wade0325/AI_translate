"""把轉好的檔案整理成會議紀錄（#443）：透過 API 跑完整條，供應商與語言模型都是假的。

會議、人名與內容都是編的。不測提示詞的字，也不測語言模型寫得好不好。
"""
import threading
import uuid
from datetime import datetime

import pytest
from sqlalchemy import select, text

import main
from app.core.config import get_settings
from app.core.error_codes import ErrorCode
from app.core.task_status import TaskStatus
from app.database.models import Base, MeetingMinutes, MinutesOutput, TranscriptionLog
from app.repositories.correction_repository import CorrectionRepository
from app.repositories.meeting_repository import MeetingRepository
from app.repositories.transcript_segment_repository import TranscriptSegmentRepository
from app.runtime import run_mode
from tests.support.db_faults import rejected_row, writes_fail
from tests.support.fake_language_model import BREAKS, FAKE_LANGUAGE_MODEL
from tests.support.meeting_api import (
    add_meeting, extraction, item, meeting, organized, quotes, summary, transcribe)
from tests.support.task_api import stored_segments
from tests.support.waiting import TIMEOUT, wait_until

LINES = [
    (0.5, 2.0, 0, "那预算就八十万，不要再往上加了。"),
    (2.2, 3.0, 1, "好，八十万我这边可以。"),
    (3.2, 5.0, 0, "怡君你下周三以前，再请三家供应商报一次价。"),
    (5.2, 6.0, 1, "好，我来问。"),
    (6.2, 8.0, 0, "要不要换掉现在的供应商，等报价出来再说。"),
]


def test_a_transcribed_file_becomes_minutes_with_the_words_they_rest_on(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [
        extraction(
            decisions=[item("預算定為 80 萬。", 1, 2, matter="预算")],
            action_items=[item("請三家供應商重新報價", 3, 4, assignee="P2", due_text="下周三以前")],
            open_items=[item("要不要換掉現在的供應商。", 5)]),
        summary(("預算定為 80 萬，供應商要重新報價。", [1, 2])),
    ]

    done = organized(api, add_meeting(api, task))

    assert done["status"] == "completed"
    minutes = done["minutes"]
    assert [entry["text"] for entry in minutes["summary"]] == ["預算定為 80 萬，供應商要重新報價。"]
    [decision] = minutes["decisions"]
    assert decision["text"] == "預算定為 80 萬。"
    assert quotes(decision) == [("S0", "那预算就八十万，不要再往上加了。"), ("S1", "好，八十万我这边可以。")]
    assert [(c["start"], c["end"]) for c in decision["citations"]] == [(0.5, 2.0), (2.2, 3.0)]
    assert {c["task_uuid"] for c in decision["citations"]} == {task}
    [action] = minutes["action_items"]
    assert (action["assignee"], action["text"], action["due"]) == ("S1", "請三家供應商重新報價", "下周三以前")
    assert [entry["text"] for entry in minutes["open_items"]] == ["要不要換掉現在的供應商。"]
    assert minutes["discussion_points"] == []


NOTHING = extraction()
"""什麼都沒有抽到。"""


def correct(api, task: str, index: int, **change) -> None:
    """在校正頁改第 ``index`` 個片段。"""
    seg_key = stored_segments(api, task)[index]["seg_key"]
    assert api.patch(f"/api/v1/transcripts/{task}/segments/{seg_key}", json=change).status_code == 200


def name(api, task: str, speaker: str, new_name: str) -> None:
    response = api.put(f"/api/v1/transcripts/{task}/speakers/{speaker}/name", json={"name": new_name})
    assert response.status_code == 200, response.text


def prompted(fake_language_model) -> str:
    """語言模型收到的全部內容。"""
    return "\n".join(message.content for messages in fake_language_model.asked for message in messages)


def rows_of(db_session) -> dict[str, int]:
    """每一張會議的表還有幾列（整個測試資料庫；其他測試的會議也算）。"""
    db_session.expire_all()
    return {table: db_session.execute(text(f"SELECT count(*) FROM {table}")).scalar()
            for table in Base.metadata.tables if table.startswith(("meeting", "minutes"))}


# ── 出處 ──────────────────────────────────────────────────────────────────

def test_segments_the_language_model_made_up_are_never_cited(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [
        extraction(decisions=[item("預算定為 80 萬。", 1, 99), item("改用新的供應商。", 0, 77)]),
        summary(("預算定為 80 萬。", [1, 5]), ("供應商換了。", [9])),
    ]

    minutes = organized(api, add_meeting(api, task))["minutes"]

    [decision] = minutes["decisions"]
    assert quotes(decision) == [("S0", "那预算就八十万，不要再往上加了。")]
    assert [quotes(sentence) for sentence in minutes["summary"]] == [quotes(decision)]


def test_the_corrected_version_is_read_and_deleted_segments_are_left_out(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    correct(api, task, 0, text="那預算就七十萬。", speaker="S1")
    correct(api, task, 1, text="")
    name(api, task, "S1", "陳怡君")
    # 第二句刪掉了：編號 2 是原本的第三句
    fake_language_model.script = [extraction(decisions=[item("預算定為 70 萬。", 1, 2)]), summary()]

    minutes = organized(api, add_meeting(api, task))["minutes"]

    [decision] = minutes["decisions"]
    assert quotes(decision) == [("陳怡君", "那預算就七十萬。"), ("S0", LINES[2][3])]
    assert LINES[0][3] not in prompted(fake_language_model)
    assert LINES[1][3] not in prompted(fake_language_model)


def test_a_quote_without_an_end_plays_until_the_next_segment_begins(api, fake, fake_language_model):
    task = transcribe(api, fake, [(0.5, None, 0, "先看报价。"), (3.0, None, 1, "好。")])
    fake_language_model.script = [extraction(decisions=[item("先看報價。", 1, 2)]), summary()]

    [decision] = organized(api, add_meeting(api, task))["minutes"]["decisions"]

    assert [(c["start"], c["end"]) for c in decision["citations"]] == [(0.5, 3.0), (3.0, None)]


def test_a_line_supporting_two_points_is_quoted_once(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    action = {"text": "請供應商重新報價", "assignee": "P2", "citations": [
        {"segment": 3, "supports": "matter"}, {"segment": 3, "supports": "assignee"},
        {"segment": 4, "supports": "沒有這一種"}]}
    fake_language_model.script = [extraction(action_items=[action]), summary()]

    [shown] = organized(api, add_meeting(api, task))["minutes"]["action_items"]

    assert quotes(shown) == [("S0", LINES[2][3]), ("S1", LINES[3][3])]


# ── 參加的人 ──────────────────────────────────────────────────────────────

def test_the_minutes_follow_a_new_name_without_asking_again(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    name(api, task, "S0", "王小明")
    fake_language_model.script = [
        extraction(
            # 代號加了方括號、沒加、直接寫名字、不存在的代號
            decisions=[item("[P1]和P2同意預算。", 1, 2), item("王小明決定不加預算。", 1), item("[P9]不同意。", 1)],
            action_items=[item("請供應商報價", 3, assignee="P2"), item("看合約", 4, assignee="王小明"),
                          item("訂會議室", 4, assignee="林志偉"), item("寫報告", 5), item("問法務", 5, assignee="P9")]),
        summary(("[P2]負責報價。", [4])),
    ]
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)
    asked = len(fake_language_model.asked)

    name(api, task, "S0", "王大明")
    name(api, task, "S1", "陳怡君")

    done = meeting(api, meeting_id)
    minutes = done["minutes"]
    assert done["participants"] == ["王大明", "陳怡君"]
    assert [entry["text"] for entry in minutes["decisions"]] == [
        "王大明和陳怡君同意預算。", "王大明決定不加預算。", "？不同意。"]
    assert [entry["assignee"] for entry in minutes["action_items"]] == ["陳怡君", "王大明", "林志偉", None, None]
    assert [entry["text"] for entry in minutes["summary"]] == ["陳怡君負責報價。"]
    assert len(fake_language_model.asked) == asked


def test_a_file_taken_as_one_speaker_shows_no_speakers(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES, speaker_count=1)
    fake_language_model.script = [extraction(decisions=[item("預算定為 80 萬。", 1)]), summary()]

    done = organized(api, add_meeting(api, task))

    assert done["participants"] == []
    assert quotes(done["minutes"]["decisions"][0]) == [(None, LINES[0][3])]


def test_every_text_on_the_page_follows_a_new_name(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    name(api, task, "S0", "Ann")
    fake_language_model.script = [
        extraction(
            action_items=[item("[Ann]寫 Annual report 給 Ann。", 3, assignee="[Ann]", due_text="Ann回來以前",
                               matter="P1的報告")],
            discussion_points=[item("報告太長。", 1, matter="Ann的報告")]),
        summary()]
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)

    name(api, task, "S0", "陳怡君")

    minutes = meeting(api, meeting_id)["minutes"]
    [action] = minutes["action_items"]
    assert (action["assignee"], action["text"], action["due"], action["matter"]) == (
        "陳怡君", "陳怡君寫 Annual report 給 陳怡君。", "陳怡君回來以前", "陳怡君的報告")
    assert minutes["discussion_points"][0]["matter"] == "陳怡君的報告"


@pytest.mark.parametrize("written, shown", [
    ("P1、P2", "王大明、S1"),
    ("[P1]、[P2]", "王大明、S1"),
    ("[P1、P2]", "王大明、S1"),
    ("王小明和林志偉", "王大明和林志偉"),
    ("P1 王小明", "王大明"),
    ("P8、P9", None),
])
def test_however_the_people_to_do_it_are_written_they_are_shown_by_name(
        api, fake, fake_language_model, written, shown):
    # 會議裡有人說過 P1：文字裡沒加方括號的 P1 分不出是不是人，負責人那一欄的一定是
    task = transcribe(api, fake, [(0.5, 2.0, 0, "P1 的问题先修。"), (2.2, 3.0, 1, "好。")])
    name(api, task, "S0", "王小明")
    fake_language_model.script = [extraction(action_items=[item("修問題", 1, assignee=written)]), summary()]
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)

    name(api, task, "S0", "王大明")

    [action] = meeting(api, meeting_id)["minutes"]["action_items"]
    assert action["assignee"] == shown


def test_a_one_character_name_is_still_the_person_in_the_meeting(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    name(api, task, "S0", "王")
    fake_language_model.script = [
        extraction(action_items=[item("問國王飯店", 3, assignee="王")]), summary()]
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)

    name(api, task, "S0", "王小明")

    [action] = meeting(api, meeting_id)["minutes"]["action_items"]
    # 一個字的名字在文字裡容易是別的詞，不動
    assert (action["assignee"], action["text"]) == ("王小明", "問國王飯店")


# ── 用什麼語言寫 ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("words, language", [
    ("来週の会議で予算を決めましょう。", "日文"),
    ("下周开会再决定预算。API 的 deployment 先不要动。", "臺灣的繁體中文"),
    ("Let's decide the budget next week.", "逐字稿的語言"),
], ids=["japanese", "chinese", "english"])
def test_the_minutes_are_written_in_the_language_that_was_spoken(api, fake, fake_language_model, words, language):
    # 選的語言是中文，看的是逐字稿實際的文字
    task = transcribe(api, fake, [(0.5, 2.0, 0, words)], source_lang="zh")
    fake_language_model.script = [extraction(decisions=[item("OK", 1)]), summary()]

    organized(api, add_meeting(api, task))

    assert [f"用{language}寫" in messages[0].content for messages in fake_language_model.asked] == [True, True]


# ── 很長的會議 ────────────────────────────────────────────────────────────

def test_a_long_meeting_is_read_in_overlapping_parts_and_the_same_thing_is_listed_once(
        api, fake, fake_language_model):
    # 每句 900 字，一塊 12,000 字放得下 13 句，前後重疊 1 句
    lines = [(n * 0.5, n * 0.5 + 0.4, n % 2, f"第{n + 1}句" + "嗯" * 896) for n in range(20)]
    task = transcribe(api, fake, lines)
    fake_language_model.script = [
        extraction(decisions=[item("預算八十萬。", 12, 13), item("不換供應商。", 13)],
                   action_items=[item("問報價", 13, assignee="P1"), item("訂會議室", 13, assignee="P2")]),
        extraction(decisions=[item("預算定為 80 萬。", 13, 14), item("換供應商。", 13)],
                   action_items=[item("去訂會議室", 13, assignee="P2", due_text="明天"), item("問報價", 13),
                                 item("寄資料給客戶", 13, assignee="P2")]),
        summary(),
    ]

    minutes = organized(api, add_meeting(api, task))["minutes"]

    first, second, _ = [messages[-1].content for messages in fake_language_model.asked]
    assert [f"第{n}句" in first for n in (1, 13, 14)] == [True, True, False]
    assert [f"第{n}句" in second for n in (12, 13, 20)] == [False, True, True]
    # 「80 萬」和「八十萬」是同一件事；肯定和否定不是
    assert [(entry["text"], len(entry["citations"])) for entry in minutes["decisions"]] == [
        ("預算定為 80 萬。", 3), ("不換供應商。", 1), ("換供應商。", 1)]
    assert [(entry["assignee"], entry["text"], entry["due"]) for entry in minutes["action_items"]] == [
        ("S0", "問報價", None), ("S1", "訂會議室", "明天"),
        # 同一塊裡另外列的一件，不會因為出處相同就併掉
        ("S1", "寄資料給客戶", None)]


LONG = [(n * 0.5, n * 0.5 + 0.4, n % 2, f"第{n + 1}句" + "嗯" * 896) for n in range(20)]
"""切成兩塊：第 1 到 13 句、第 13 到 20 句。"""


def test_two_things_said_in_the_same_sentence_stay_two(api, fake, fake_language_model):
    task = transcribe(api, fake, LONG)
    fake_language_model.script = [
        extraction(action_items=[item("訂會議室", 13, assignee="P1")]),
        extraction(action_items=[item("寄資料給客戶", 13, assignee="P1", due_text="明天")]), summary()]

    minutes = organized(api, add_meeting(api, task))["minutes"]

    assert [(entry["text"], entry["due"]) for entry in minutes["action_items"]] == [
        ("訂會議室", None), ("寄資料給客戶", "明天")]


def test_what_was_said_last_is_kept_when_they_changed_their_minds(api, fake, fake_language_model):
    task = transcribe(api, fake, LONG)
    fake_language_model.script = [
        extraction(decisions=[item("採用 A 方案。", 13)],
                   action_items=[item("交報告", 13, assignee="P1", due_text="明天"),
                                 item("整理測試機清單", 13, due_text="後天")]),
        extraction(decisions=[item("採用 B 方案。", 13, 15)],
                   action_items=[item("交報告", 13, 15, due_text="下週三"), item("整理測試機的清單", 13, 16)]),
        summary()]

    minutes = organized(api, add_meeting(api, task))["minutes"]

    assert [(entry["text"], len(entry["citations"])) for entry in minutes["decisions"]] == [("採用 B 方案。", 2)]
    # 後來沒有再說的，留著先前說的
    assert [(entry["assignee"], entry["text"], entry["due"]) for entry in minutes["action_items"]] == [
        ("S0", "交報告", "下週三"), (None, "整理測試機的清單", "後天")]


def test_only_segments_the_language_model_was_shown_are_cited(api, fake, fake_language_model):
    task = transcribe(api, fake, LONG)
    fake_language_model.script = [
        extraction(decisions=[item("預算八十萬。", 3, 20)]),
        extraction(decisions=[item("換供應商。", 2, 14), item("延後上線。", 3)]), summary()]

    minutes = organized(api, add_meeting(api, task))["minutes"]

    assert [(entry["text"], [quote[1][:4].rstrip("嗯") for quote in quotes(entry)]) for entry in minutes["decisions"]] == [
        ("預算八十萬。", ["第3句"]), ("換供應商。", ["第14句"])]


# ── 存下來的 ──────────────────────────────────────────────────────────────

def test_how_it_was_organized_is_kept(api, fake, fake_language_model, db_session):
    # 畫面不顯示，只能從資料庫看
    task = transcribe(api, fake, LINES)
    written = [extraction(decisions=[item("預算定為 80 萬。", 1)]), summary(("預算定為 80 萬。", [1]))]
    fake_language_model.script = list(written)

    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)

    minutes = db_session.scalar(select(MeetingMinutes).where(MeetingMinutes.meeting_id == uuid.UUID(meeting_id)))
    assert minutes.language_model == FAKE_LANGUAGE_MODEL
    assert minutes.prompt_version
    assert "12000" in minutes.chunking
    outputs = db_session.scalars(select(MinutesOutput).where(MinutesOutput.minutes_id == minutes.id)
                                 .order_by(MinutesOutput.id)).all()
    assert [output.raw for output in outputs] == written


# ── 沒有整理好 ────────────────────────────────────────────────────────────

SECRET = "王小明說預算改成八十萬"
"""認得出來的一段會議內容。"""


@pytest.mark.parametrize("script, code", [
    ([BREAKS], ErrorCode.LANGUAGE_MODEL_FAILED),
    ([SECRET, f'{{"decisions": "{SECRET}"}}'], ErrorCode.LANGUAGE_MODEL_BAD_ANSWER),
    # 少寫一種的不算數，不當成「沒有」
    (['{"decisions": []}'] * 2, ErrorCode.LANGUAGE_MODEL_BAD_ANSWER),
    ([extraction(decisions=[item(SECRET, 1)]), BREAKS], ErrorCode.LANGUAGE_MODEL_FAILED),
], ids=["breaks", "bad-format", "missing-section", "summary-breaks"])
def test_a_failure_says_so_without_what_was_said(api, fake, fake_language_model, app_log, script, code):
    task = transcribe(api, fake, [(0.5, 2.0, 0, SECRET)], name=f"{SECRET}.wav")
    app_log.clear()
    fake_language_model.script = list(script)

    meeting_id = add_meeting(api, task)
    done = organized(api, meeting_id)

    assert (done["status"], done["error_code"], done["minutes"]) == ("failed", code, None)
    assert any(meeting_id not in line and code in line for line in app_log)
    assert not any(SECRET in line for line in app_log)


def test_a_database_failure_is_a_failure_without_what_was_said(api, fake, fake_language_model, app_log, test_engine):
    task = transcribe(api, fake, [(0.5, 2.0, 0, SECRET)])
    app_log.clear()
    fake_language_model.script = [extraction(decisions=[item(SECRET, 1)]), summary()]

    with writes_fail(test_engine, "minutes_items", "INSERT", rejected_row("minutes_items", SECRET)):
        done = organized(api, add_meeting(api, task))

    assert (done["status"], done["error_code"]) == ("failed", ErrorCode.DATABASE)
    assert not any(SECRET in line for line in app_log)


def test_nothing_said_reaches_the_log(api, fake, fake_language_model, app_log):
    task = transcribe(api, fake, [(0.5, 2.0, 0, SECRET)], name=f"{SECRET}.wav")
    name(api, task, "S0", "王小明")
    app_log.clear()
    fake_language_model.script = [extraction(decisions=[item(SECRET, 1)]), summary((SECRET, [1]))]

    assert organized(api, add_meeting(api, task))["status"] == "completed"

    assert app_log
    assert not any("王小明" in line for line in app_log)


def test_a_failed_meeting_can_be_organized_again(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [BREAKS]
    meeting_id = add_meeting(api, task)
    assert organized(api, meeting_id)["status"] == "failed"

    fake_language_model.script = [extraction(decisions=[item("預算定為 80 萬。", 1)]), summary()]
    assert api.post(f"/api/v1/meetings/{meeting_id}/organize").status_code == 200

    done = organized(api, meeting_id)
    assert (done["status"], done["error_code"], len(done["minutes"]["decisions"])) == ("completed", None, 1)


def test_a_closed_language_model_is_not_a_failure(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.opened = False

    done = organized(api, add_meeting(api, task))
    assert (done["status"], done["error_code"]) == ("language_model_not_open", None)

    fake_language_model.opened = True
    fake_language_model.script = [NOTHING]
    api.post(f"/api/v1/meetings/{done['id']}/organize")
    assert organized(api, done["id"])["status"] == "completed"


def test_a_meeting_where_nothing_was_said_needs_no_language_model(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES[:1])
    correct(api, task, 0, text="")

    done = organized(api, add_meeting(api, task))

    assert done["status"] == "completed"
    assert all(section == [] for section in done["minutes"].values())
    assert fake_language_model.asked == []


# ── 和轉錄排同一條隊伍 ────────────────────────────────────────────────────

def test_a_file_waits_until_the_meeting_is_organized(api, fake, fake_language_model):
    first = transcribe(api, fake, LINES, "uid-line-1")
    fake_language_model.script = [NOTHING]
    fake_language_model.hold = threading.Event()
    meeting_id = add_meeting(api, first)
    assert fake_language_model.waiting.wait(TIMEOUT)
    assert meeting(api, meeting_id)["status"] == "organizing"
    # 正在整理時再按一次，不會多整理一次
    api.post(f"/api/v1/meetings/{meeting_id}/organize")
    release = threading.Timer(0.3, fake_language_model.hold.set)
    release.start()

    fake.examine = lambda _audio: meeting(api, meeting_id)["status"]
    transcribe(api, fake, LINES, "uid-line-2")

    assert fake.examined[-1:] == ["completed"]
    assert len(fake_language_model.asked) == 1


def test_closing_the_app_while_organizing_leaves_a_failure_to_retry(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.hang()
    meeting_id = add_meeting(api, task)
    assert fake_language_model.waiting.wait(TIMEOUT)

    mode = run_mode.get()
    run_mode.close()
    try:
        wait_until(lambda: meeting(api, meeting_id)["status"] == "failed")
        assert meeting(api, meeting_id)["error_code"] == ErrorCode.INTERRUPTED
    finally:
        run_mode.use(mode)


def test_a_meeting_cut_off_last_time_is_a_failure_after_restarting(api, fake, fake_language_model, db_session):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING]
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)
    # 行程直接被結束時，狀態停在整理中
    db_session.execute(text("UPDATE meeting_minutes SET status = 'organizing' WHERE meeting_id = :id"),
                       {"id": uuid.UUID(meeting_id).hex})
    db_session.commit()
    assert meeting(api, meeting_id)["status"] == "organizing"

    main.end_interrupted_minutes()

    done = meeting(api, meeting_id)
    assert (done["status"], done["error_code"]) == ("failed", ErrorCode.INTERRUPTED)


# ── 加成會議 ──────────────────────────────────────────────────────────────

def test_the_title_and_the_date_come_from_the_file(api, fake, fake_language_model, db_session):
    task = transcribe(api, fake, LINES, name="A 案週會 v1.2.m4a")
    log = db_session.get(TranscriptionLog, uuid.UUID(task))
    log.recorded_at = datetime(2026, 12, 18, 14, 0)
    db_session.commit()
    fake_language_model.script = [NOTHING]

    done = organized(api, add_meeting(api, task))

    assert (done["title"], done["held_at"], done["participants"]) == (
        "A 案週會 v1.2", "2026-12-18T14:00:00", ["S0", "S1"])
    assert "2026-12-18" in prompted(fake_language_model)


def test_adding_the_same_file_again_opens_the_same_meeting(api, fake, fake_language_model):
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING]
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)

    assert add_meeting(api, task) == meeting_id
    assert len(fake_language_model.asked) == 1


@pytest.mark.parametrize("change, reason", [
    ({"status": TaskStatus.FAILED}, "還沒轉錄好"),
    ({"target_language": "en"}, "翻譯"),
    ({}, "沒有可以引用的片段"),
], ids=["not-completed", "translated", "no-segments"])
def test_files_that_cannot_be_a_meeting_are_told_why(api, fake, fake_language_model, db_session, change, reason):
    task = transcribe(api, fake, LINES)
    log = db_session.get(TranscriptionLog, uuid.UUID(task))
    for column, value in change.items():
        setattr(log, column, value)
    db_session.commit()
    if not change:
        TranscriptSegmentRepository.delete_for_task(db_session, task)

    response = api.post("/api/v1/meetings", json={"task_uuid": task})

    assert response.status_code == 409
    assert reason in response.json()["detail"]


def test_an_unknown_file_or_meeting_is_404(api, fake_language_model):
    unknown = str(uuid.uuid4())
    assert api.post("/api/v1/meetings", json={"task_uuid": unknown}).status_code == 404
    assert api.get(f"/api/v1/meetings/{unknown}").status_code == 404
    assert api.post(f"/api/v1/meetings/{unknown}/organize").status_code == 404


# ── 刪掉檔案 ──────────────────────────────────────────────────────────────

def test_deleting_the_file_deletes_everything_about_the_meeting(
        api, fake, fake_language_model, db_session, monkeypatch):
    before = rows_of(db_session)
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [extraction(decisions=[item("預算定為 80 萬。", 1)]), summary(("預算。", [1]))]
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)
    assert all(count > before[table] for table, count in rows_of(db_session).items())
    # 會議的功能後來關掉了也一樣
    monkeypatch.setattr(get_settings(), "language_model_url", "")

    assert api.delete(f"/api/v1/history/{task}").status_code == 200

    assert rows_of(db_session) == before


def test_deleting_the_file_while_it_is_organized_stops_and_leaves_nothing(
        api, fake, fake_language_model, db_session, in_process_run_mode):
    before = rows_of(db_session)
    task = transcribe(api, fake, LINES)
    fake_language_model.hang()
    meeting_id = add_meeting(api, task)
    assert fake_language_model.waiting.wait(TIMEOUT)
    minutes_id = db_session.scalar(
        select(MeetingMinutes.id).where(MeetingMinutes.meeting_id == uuid.UUID(meeting_id)))
    db_session.commit()

    assert api.delete(f"/api/v1/history/{task}").status_code == 200

    # 正在問語言模型的那一次停了，隊伍空出來
    wait_until(lambda: not in_process_run_mode.is_alive(str(minutes_id)))
    assert rows_of(db_session) == before


@pytest.mark.parametrize("step", ["問語言模型", "存下整理好的"])
def test_deleting_the_file_just_after_an_answer_leaves_nothing(
        api, fake, fake_language_model, db_session, monkeypatch, in_process_run_mode, step):
    before = rows_of(db_session)
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [extraction(decisions=[item("預算定為 80 萬。", 1)]), summary(("預算。", [1]))]
    done = threading.Event()

    def deleted() -> None:
        assert api.delete(f"/api/v1/history/{task}").status_code == 200
        done.set()

    if step == "問語言模型":
        ask = fake_language_model.ask

        def answered_then_deleted(*args, **kwargs):
            reply = ask(*args, **kwargs)
            deleted()
            return reply

        monkeypatch.setattr(fake_language_model, "ask", answered_then_deleted)
    else:
        complete = MeetingRepository.complete

        def deleted_then_completed(*args, **kwargs):
            deleted()
            complete(*args, **kwargs)

        monkeypatch.setattr(MeetingRepository, "complete", deleted_then_completed)
    response = api.post("/api/v1/meetings", json={"task_uuid": task})

    assert response.status_code in (200, 404)
    assert done.wait(TIMEOUT)
    # 隊伍裡的下一件做完時，被刪掉的那一次一定停了
    transcribe(api, fake, LINES, "uid-after")
    assert rows_of(db_session) == before


def test_a_file_deleted_while_it_is_being_added_leaves_no_meeting(
        api, fake, fake_language_model, db_session, monkeypatch):
    before = rows_of(db_session)
    task = transcribe(api, fake, LINES)
    create = MeetingRepository.create

    def deleted_then_created(*args, **kwargs):
        assert api.delete(f"/api/v1/history/{task}").status_code == 200
        return create(*args, **kwargs)

    monkeypatch.setattr(MeetingRepository, "create", deleted_then_created)

    assert api.post("/api/v1/meetings", json={"task_uuid": task}).status_code == 404
    assert rows_of(db_session) == before


def test_a_meeting_added_while_its_file_is_being_deleted_is_deleted_too(
        api, fake, fake_language_model, db_session, monkeypatch):
    before = rows_of(db_session)
    task = transcribe(api, fake, LINES)
    fake_language_model.hang()
    delete_corrections = CorrectionRepository.delete_for_task

    def added_then_deleted(*args, **kwargs):
        add_meeting(api, task)
        return delete_corrections(*args, **kwargs)

    monkeypatch.setattr(CorrectionRepository, "delete_for_task", added_then_deleted)

    assert api.delete(f"/api/v1/history/{task}").status_code == 200
    assert rows_of(db_session) == before


def test_organizing_again_while_the_file_is_deleted_leaves_no_version(
        api, fake, fake_language_model, db_session, monkeypatch):
    before = rows_of(db_session)
    task = transcribe(api, fake, LINES)
    fake_language_model.script = [NOTHING]
    meeting_id = add_meeting(api, task)
    organized(api, meeting_id)
    add_version = MeetingRepository.add_version

    def deleted_then_added(*args, **kwargs):
        assert api.delete(f"/api/v1/history/{task}").status_code == 200
        return add_version(*args, **kwargs)

    monkeypatch.setattr(MeetingRepository, "add_version", deleted_then_added)

    assert api.post(f"/api/v1/meetings/{meeting_id}/organize").status_code == 404
    assert rows_of(db_session) == before
