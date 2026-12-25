"""錄音時間：換成這台電腦的當地時間，不合理或看不懂的當成沒有（#441）。

時區在測試裡固定，不看跑測試的電腦在哪個時區。從各種檔案讀出來的時間在 tests/integration/test_recorded_at.py。
"""
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.utils.recorded_at import local_time

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"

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

    @pytest.mark.parametrize("computer, local", [("TST-8", "2025-03-14 10:00:00"), ("EST5", "2025-03-13 21:00:00")])
    def test_without_a_given_timezone_it_is_the_one_of_this_computer(self, computer, local):
        """設好電腦的時區（TZ）再另開一個行程：CI 的電腦都是 UTC，在那裡直接比，沒有換也看不出來。"""
        probe = "from app.utils.recorded_at import local_time; print(local_time('2025-03-14T02:00:00Z'))"
        result = subprocess.run(
            [sys.executable, "-c", probe], cwd=BACKEND_DIR, env={**os.environ, "TZ": computer},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)

        assert result.stdout.strip() == local, result.stderr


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

    def test_an_old_recording_is_kept(self):
        """數位化的舊錄音帶：檔案裡寫的是當年錄音的時間。"""
        assert local_time("1985-06-01T10:00:00", zone=TAIPEI) == datetime(1985, 6, 1, 10, 0)

    def test_a_day_that_has_not_come_yet(self):
        """只看日期：時鐘快了幾分鐘的錄音機、從夏令時間調回來時重複的那一小時，都不算還沒到。"""
        midday = timezone(timedelta(hours=12 - datetime.now(timezone.utc).hour))  # 現在是中午的時區：測到一半不會換日
        tonight = datetime.now(midday).replace(tzinfo=None, hour=23, minute=59, second=0, microsecond=0)

        assert local_time(tonight.isoformat(), zone=midday) == tonight
        assert local_time((tonight + timedelta(minutes=1)).isoformat(), zone=midday) is None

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
