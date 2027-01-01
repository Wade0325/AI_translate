import re
import struct
import subprocess
import threading
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from app.core.task_status import TaskStatus
from app.utils.binaries import ffprobe_bin
from tests.support.fake_provider import FAKE_MODEL
from tests.support.synthetic_video import synthetic_video, tagged_audio
from tests.support.task_api import file_results, receive_until, run_task, send_task, task_record, until_ended
from tests.support.waiting import TIMEOUT

LINES = [(0.2, 1.5, 0, "おはよう。")]


def moment(local: datetime) -> datetime:
    assert local.tzinfo is None
    return local.astimezone(timezone.utc)


def upload_file(api, path) -> dict:
    response = api.post("/api/v1/upload", files={"file": (path.name, path.read_bytes())})
    assert response.status_code == 200, response.text
    return response.json()


def transcribe(api, db_session, path, **fields):
    end = run_task(api, "recorded-at", path.name, **{**upload_file(api, path), **fields})[-1]
    assert end["status_code"] == TaskStatus.COMPLETED, end
    return task_record(db_session, end["task_uuid"])


def voice_memo(folder):
    return tagged_audio(folder / "voice.m4a", {"creation_time": "2025-03-14T02:00:00Z"})


def iphone_video(folder):
    return synthetic_video(folder / "clip.mov", tags={
        "com.apple.quicktime.creationdate": "2025-01-05T10:00:00+0900",
        "creation_time": "2025-03-01T00:00:00Z"})


@pytest.mark.parametrize("make, recorded", [
    (voice_memo, datetime(2025, 3, 14, 2, 0, tzinfo=timezone.utc)),
    (iphone_video, datetime(2025, 1, 5, 1, 0, tzinfo=timezone.utc)),
])
def test_a_single_file_records_both_times(api, fake, db_session, tmp_path, make, recorded):
    fake.script = [LINES]

    record = transcribe(api, db_session, make(tmp_path), file_modified_at="2025-03-20T08:15:30.250Z")

    assert moment(record.recorded_at) == recorded
    assert moment(record.file_modified_at) == datetime(2025, 3, 20, 8, 15, 30, 250000, tzinfo=timezone.utc)


def test_a_waiting_task_has_both_times_and_keeps_them_when_its_turn_comes(
        api, fake, db_session, tmp_path):
    fake.script, fake.hold = [LINES, LINES], threading.Event()

    def times(status: TaskStatus) -> tuple:
        record = task_record(db_session, waiting)
        assert record.status == status
        return moment(record.recorded_at), moment(record.file_modified_at)

    send_task(api, "uid-ahead", "ahead.wav")
    assert fake.started.wait(TIMEOUT)
    waiting = send_task(api, "uid-waiting", "voice.m4a", **upload_file(api, voice_memo(tmp_path)),
                        file_modified_at="2025-03-20T08:15:30.250Z")
    recorded = (datetime(2025, 3, 14, 2, 0, tzinfo=timezone.utc),
                datetime(2025, 3, 20, 8, 15, 30, 250000, tzinfo=timezone.utc))
    assert times(TaskStatus.QUEUED) == recorded
    fake.hold.set()
    until_ended(waiting)

    assert times(TaskStatus.COMPLETED) == recorded


def test_each_file_of_a_batch_records_its_own_times(api, fake, db_session, tmp_path):
    fake.model_capabilities = replace(fake.model_capabilities, supports_batch=True)
    fake.script = [LINES, LINES, LINES]
    memo, video = voice_memo(tmp_path), iphone_video(tmp_path)
    plain = tagged_audio(tmp_path / "plain.wav", {})
    files = [
        {**upload_file(api, memo), "file_modified_at": "2025-03-20T08:15:30.250Z"},
        {**upload_file(api, video), "file_modified_at": "2025-03-21T09:00:00.000Z"},
        upload_file(api, plain),
    ]
    for file, path in zip(files, (memo, video, plain), strict=True):
        file.update(original_filename=path.name, file_uid=path.stem)

    with api.websocket_connect("/api/v1/batch/ws/recorded-batch") as ws:
        ws.send_json({"files": files, "provider": "fake", "model": FAKE_MODEL, "source_lang": "ja"})
        done = file_results(receive_until(ws, TaskStatus.BATCH_COMPLETED))

    records = {uid: task_record(db_session, message["task_uuid"]) for uid, message in done.items()}
    times = {uid: (r.recorded_at and moment(r.recorded_at), r.file_modified_at and moment(r.file_modified_at))
             for uid, r in records.items()}
    assert times == {
        "voice": (datetime(2025, 3, 14, 2, 0, tzinfo=timezone.utc),
                  datetime(2025, 3, 20, 8, 15, 30, 250000, tzinfo=timezone.utc)),
        "clip": (datetime(2025, 1, 5, 1, 0, tzinfo=timezone.utc),
                 datetime(2025, 3, 21, 9, 0, tzinfo=timezone.utc)),
        "plain": (None, None),
    }


UTC_2AM = datetime(2025, 3, 14, 2, 0, tzinfo=timezone.utc)
LOCAL_10AM = datetime(2025, 3, 14, 10, 0)


def uploaded_time(api, path):
    recorded_at = upload_file(api, path)["recorded_at"]
    return recorded_at and datetime.fromisoformat(recorded_at)


@pytest.fixture
def ffprobe_9():
    """WMV 的時間 9 才讀，WAV 的兩個日期 8 才都給。"""
    printed = subprocess.run([ffprobe_bin(), "-version"], capture_output=True, text=True, timeout=30).stdout
    version = re.match(r"ffprobe version n?(\d+)\.", printed)
    if version and int(version[1]) < 9:
        pytest.skip(f"這台電腦的 ffprobe 是第 {version[1]} 版")


@pytest.mark.parametrize("suffix", [".mp4", ".mov", ".m4v", ".3gp", ".3gpp", ".mkv", ".webm"])
def test_videos_record_the_time_in_utc(api, tmp_path, suffix):
    video = synthetic_video(tmp_path / f"clip{suffix}", tags={"creation_time": "2025-03-14T02:00:00Z"})

    assert moment(uploaded_time(api, video)) == UTC_2AM


@pytest.mark.parametrize("suffix", [".aac", ".3ga", ".ogg", ".oga", ".opus", ".qta"])
def test_phone_recordings_record_the_time_in_utc(api, tmp_path, suffix):
    recording = tagged_audio(tmp_path / f"voice{suffix}", {"creation_time": "2025-03-14T02:00:00Z"})

    assert moment(uploaded_time(api, recording)) == UTC_2AM


@pytest.mark.usefixtures("ffprobe_9")
def test_wmv_records_the_time_in_utc(api, tmp_path):
    video = synthetic_video(tmp_path / "clip.wmv", tags={"creation_time": "2025-03-14T02:00:00Z"})

    assert moment(uploaded_time(api, video)) == UTC_2AM


@pytest.mark.parametrize("tags", [
    {"com.apple.quicktime.creationdate": "2025-03-14T11:00:00+0900", "date": "2025-03-15T00:00:00Z",
     "creation_time": "2025-03-16T00:00:00Z"},
    {"date": "2025-03-14T11:00:00+0900", "creation_time": "2025-03-16T00:00:00Z"},
], ids=["creationdate", "date"])
def test_when_it_was_recorded_comes_before_when_the_file_was_written(api, tmp_path, tags):
    video = synthetic_video(tmp_path / "clip.mov", tags=tags)

    assert moment(uploaded_time(api, video)) == UTC_2AM


@pytest.mark.parametrize("date, time", [
    ("2025-03-14", "10:00:00"), ("2025:03:14", "10-00-00"), ("2025_03_14", "10_00_00"),
    ("2025.03.14", "10.00.00"), ("2025 03 14", "10 00 00"),
])
def test_wav_recorders_write_their_own_clock(api, tmp_path, date, time):
    """WAV 的 bext：日期與時間分兩欄、沒有時區，中間的符號規格列了五種。"""
    audio = tagged_audio(tmp_path / "voice.wav", {"origination_date": date, "origination_time": time})

    assert uploaded_time(api, audio) == LOCAL_10AM


@pytest.mark.usefixtures("ffprobe_9")
@pytest.mark.parametrize("info_first", [False, True])
@pytest.mark.parametrize("released, recorded", [
    ("2025", LOCAL_10AM),
    ("2025-03-14", LOCAL_10AM),
    ("2025-06-01", None),
])
def test_a_wav_can_also_carry_a_release_date(api, tmp_path, released, recorded, info_first):
    """WAV 的 INFO 也能寫日期（ICRD，多半是發行日期），在 ffprobe 和 bext 的日期同名。"""
    audio = tagged_audio(tmp_path / "voice.wav", {
        "origination_date": "2025-03-14", "origination_time": "10:00:00", "date": released})
    if info_first:
        put_info_first(audio)

    assert uploaded_time(api, audio) == recorded


def put_info_first(wav) -> None:
    """ffmpeg 寫在 bext 後面，有的程式寫在前面。"""
    content = wav.read_bytes()
    start = content.index(b"LIST")
    size, = struct.unpack_from("<I", content, start + 4)
    info = content[start:start + 8 + size]
    wav.write_bytes(content[:12] + info + content[12:start] + content[start + len(info):])


def test_mp3_recorders_write_their_own_clock(api, tmp_path):
    """ID3v2.3 把錄音的年、日月、時分各寫一欄（TYER、TDAT、TIME），沒有時區。"""
    audio = tagged_audio(tmp_path / "voice.mp3", {"date": "2025-03-14", "TIME": "1000"})

    assert uploaded_time(api, audio) == LOCAL_10AM


@pytest.mark.parametrize("suffix", [".mp3", ".aac"])
def test_newer_mp3_and_aac_tags_are_in_utc(api, tmp_path, suffix):
    """ID3v2.4 的時間不寫時區，規格說都是 UTC。"""
    audio = tagged_audio(tmp_path / f"voice{suffix}", {"date": "2025-03-14T02:00:00"})

    assert moment(uploaded_time(api, audio)) == UTC_2AM


def test_aac_that_is_really_an_m4a_writes_the_recorder_s_own_clock(api, tmp_path):
    audio = tagged_audio(tmp_path / "voice.m4a", {"date": "2025-03-14T10:00:00"}).rename(tmp_path / "voice.aac")

    assert uploaded_time(api, audio) == LOCAL_10AM


@pytest.mark.parametrize("date", ["2025-03-14T11:00:00+09:00", "2019;2025-03-14T11:00:00+09:00"])
def test_flac_can_have_several_dates_in_capitals(api, tmp_path, date):
    """FLAC 的標籤名稱不分大小寫，同一個標籤可以寫好幾次：ffprobe 用「;」接成一個"""
    audio = tagged_audio(tmp_path / "voice.flac", {"DATE": date})

    assert moment(uploaded_time(api, audio)) == UTC_2AM


@pytest.mark.parametrize("suffix", [".flac", ".ogg", ".opus"])
def test_flac_and_ogg_without_a_timezone_are_the_recorder_s_own_clock(api, tmp_path, suffix):
    audio = tagged_audio(tmp_path / f"voice{suffix}", {"DATE": "2025-03-14T10:00:00"})

    assert uploaded_time(api, audio) == LOCAL_10AM


def test_avi_cameras_write_their_own_clock(api, tmp_path):
    """AVI 的 IDIT 沒有時區；ffmpeg 不寫這一欄"""
    video = synthetic_video(tmp_path / "clip.avi")
    add_idit(video, b"FRI MAR 14 10:00:00 2025\n\0")

    assert uploaded_time(api, video) == LOCAL_10AM


def add_idit(video, text: bytes) -> None:
    """``text`` 的長度要是偶數。"""
    content = bytearray(video.read_bytes())
    chunk = b"IDIT" + struct.pack("<I", len(text)) + text
    start = content.index(b"hdrl") + len(b"hdrl")
    content[start:start] = chunk
    for size_at in (4, start - 8):  # 整個檔案與 hdrl 清單的長度
        size, = struct.unpack_from("<I", content, size_at)
        struct.pack_into("<I", content, size_at, size + len(chunk))
    video.write_bytes(content)


def test_an_unusable_time_gives_way_to_the_next_one(api, tmp_path):
    """ffmpeg 這樣寫的 MOV 有兩份 creation_time，ffprobe 9 用「;」接成一個。"""
    video = synthetic_video(tmp_path / "clip.mov", tags={
        "com.apple.quicktime.creationdate": "1904-01-01T00:00:00Z",
        "creation_time": "2025-03-14T02:00:00Z"})

    assert moment(uploaded_time(api, video)) == UTC_2AM


@pytest.mark.parametrize("name, tags", [
    ("voice.m4a", {}),
    ("voice.m4a", {"creation_time": "1904-01-01T00:00:00Z"}),
    ("voice.m4a", {"creation_time": "1970-01-01T00:00:00Z"}),
    ("voice.m4a", {"creation_time": "2999-01-01T00:00:00Z"}),
    ("voice.wav", {"origination_date": "0000-00-00", "origination_time": "00:00:00"}),
    ("song.mp3", {"date": "2019"}),
    ("song.mp3", {"date": "2019-05-03"}),
    ("song.flac", {"date": "去年夏天"}),
])
def test_audio_without_a_usable_time_is_still_accepted(api, tmp_path, name, tags):
    assert upload_file(api, tagged_audio(tmp_path / name, tags))["recorded_at"] is None


def test_a_video_without_a_time_is_still_accepted(api, tmp_path):
    """MPEG 沒有地方記時間。"""
    video = synthetic_video(tmp_path / "clip.mpg", tags={"creation_time": "2025-03-14T02:00:00Z"})

    assert upload_file(api, video)["recorded_at"] is None


def test_a_file_ffprobe_cannot_read_is_still_accepted(api, tmp_path):
    broken = tmp_path / "broken.mp3"
    broken.write_bytes(b"\x00" * 512)

    assert upload_file(api, broken)["recorded_at"] is None


@pytest.mark.parametrize("value", [
    None, "", "昨天", "1970-01-01T00:00:00.000Z", "2999-01-01T00:00:00.000Z", 1741917600000, {"at": "2025"}])
def test_unusable_times_from_the_browser_do_not_reject_the_task(api, fake, db_session, tmp_path, value):
    fake.script = [LINES]
    audio = tagged_audio(tmp_path / "voice.wav", {})

    record = transcribe(api, db_session, audio, recorded_at=value, file_modified_at=value)

    assert (record.recorded_at, record.file_modified_at) == (None, None)


PRIVATE = ("王小明", "台北市", "信義路")


@pytest.mark.parametrize("name", ["voice.m4a", "voice.mp3", "voice.flac"])
@pytest.mark.parametrize("time, recorded", [
    ({"creation_time": "2025-03-14T02:00:00Z"}, UTC_2AM),
    ({"date": "2025-03-14 10:00 王小明生日"}, None),
])
def test_names_and_places_in_the_tags_are_neither_stored_nor_logged(
        api, fake, db_session, log_file, tmp_path, name, time, recorded):
    fake.script = [LINES]
    audio = tagged_audio(tmp_path / name, {
        "title": "王小明的訪談", "artist": "王小明", "comment": "台北市信義路", "location": "台北市", **time})

    response, record = upload_file(api, audio), transcribe(api, db_session, audio)

    assert (record.recorded_at and moment(record.recorded_at)) == recorded
    stored = {column.name: getattr(record, column.name) for column in record.__table__.columns}
    for where in (response, stored, log_file()):
        assert not [word for word in PRIVATE if word in str(where)], where
