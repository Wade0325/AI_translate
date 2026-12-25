"""錄音時間：換成這台電腦的當地時間，不合理或看不懂的當成沒有（#441）。

時區在測試裡固定，不看跑測試的電腦。從各種檔案讀出來的時間在 tests/integration/test_recorded_at.py。
"""
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.utils.recorded_at import local_time, read_recorded_at

TAIPEI = timezone(timedelta(hours=8))
NEW_YORK_WINTER = timezone(timedelta(hours=-5))


class TestConvertsToLocalTime:
    @pytest.mark.parametrize("value, zone, local", [
        ("2025-03-14T02:00:00.000000Z", TAIPEI, datetime(2025, 3, 14, 10, 0)),
        ("2025-03-14T02:00:00Z", NEW_YORK_WINTER, datetime(2025, 3, 13, 21, 0)),
        ("2025-03-14T10:00:00+0900", TAIPEI, datetime(2025, 3, 14, 9, 0)),
        ("2025-03-14T10:00:00-07:00", TAIPEI, datetime(2025, 3, 15, 1, 0)),
    ])
    def test_a_time_with_a_timezone_becomes_local(self, value, zone, local):
        assert local_time(value, zone=zone) == local

    @pytest.mark.parametrize("zone", [TAIPEI, NEW_YORK_WINTER])
    def test_a_time_without_a_timezone_is_already_local(self, zone):
        """WAV 的 bext 沒有時區，寫的是錄音機自己的時鐘；上傳時換好的時間經瀏覽器帶回來也是這樣寫。"""
        assert local_time("2025-03-14T10:00:00", zone=zone) == datetime(2025, 3, 14, 10, 0)

    def test_without_a_given_timezone_it_is_the_one_of_this_computer(self):
        assert local_time("2025-03-14T02:00:00Z") == datetime.fromtimestamp(1741917600)


class TestUnreasonableTimesAreLeftOut:
    @pytest.mark.parametrize("value", [
        "1601-01-01T00:00:00Z",  # Windows 的起點（WMV）
        "1904-01-01T00:00:00Z",  # QuickTime 與 MP4 的起點
        "1970-01-01T00:00:00Z",  # Unix 的起點；換成當地時間之後可能是 1969 年，也可能還是 1970 年
        "1980-01-01T00:00:00",  # FAT 與 ZIP 的起點
    ])
    def test_a_clock_that_was_never_set(self, value):
        assert local_time(value, zone=TAIPEI) is None
        assert local_time(value, zone=NEW_YORK_WINTER) is None
        assert local_time(value) is None

    @pytest.mark.parametrize("zone", [TAIPEI, NEW_YORK_WINTER])
    def test_a_time_that_has_not_come_yet(self, zone):
        now = datetime.now(timezone.utc)
        assert local_time((now + timedelta(hours=1)).isoformat(), zone=zone) is None
        assert local_time((now - timedelta(minutes=1)).isoformat(), zone=zone) is not None

    @pytest.mark.parametrize("value", [
        "9999-12-31T23:59:59Z", "9999-12-31T23:59:59-10:00", "0001-01-01T00:00:00+10:00"])
    def test_a_year_the_computer_cannot_convert(self, value):
        assert local_time(value) is None


class TestAnythingElseIsLeftOut:
    @pytest.mark.parametrize("value", [
        None, "", "昨天", "2025", "2025-03", "2025-03-14", "20250314", "10:00:00", "0000-00-00 00:00:00",
        "2025-02-30T10:00:00Z", "2025-03-14T25:00:00Z", "2025-03-14T10:00:00+99:00", "2025-03-14T10:00:00 台北",
        1741917600, 1741917600000, 1.5, True, [], {"at": "2025-03-14T10:00:00Z"},
    ])
    def test_what_is_not_a_date_with_a_time(self, value):
        """只有年份或只有日期的也算：音樂檔的 date 多半是發行日期。"""
        assert local_time(value) is None


def test_a_recorder_time_is_not_mixed_with_the_release_year(monkeypatch):
    """WAV 的 bext 與 RIFF INFO 的年份（ICRD）在 ffprobe 都叫 date，要用前面的 bext。

    釘版的 ffprobe 兩個都輸出，舊版只剩後面那個：這裡放釘版的輸出，不靠電腦上裝的是哪一版。
    """
    output = '{"format": {"tags": {"date": "2025-03-14", "creation_time": "10:00:00", "date": "2025"}}}'
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, output, ""))

    assert read_recorded_at(Path("voice.wav")) == datetime(2025, 3, 14, 10, 0)
