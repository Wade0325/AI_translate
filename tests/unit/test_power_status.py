import sys

import pytest

from app.utils import power_status


@pytest.mark.parametrize("battery_flag", [0, 1, 2, 4, 1 | 8])
def test_unplugged_with_a_battery_is_on_battery(battery_flag):
    assert power_status.runs_on_battery(0, battery_flag)


@pytest.mark.parametrize(("ac_line_status", "battery_flag", "why"), [
    (1, 1 | 8, "接著電源、充電中"),
    (1, 128, "桌機：接著電源、沒有電池（維護者的電腦實測就是這組）"),
    (255, 1, "Windows 不知道有沒有接電源"),
    (0, 128, "說沒接電源、卻沒有電池"),
    (0, 255, "讀不到電池的狀態"),
])
def test_otherwise_it_is_not_on_battery(ac_line_status, battery_flag, why):
    assert not power_status.runs_on_battery(ac_line_status, battery_flag), why


def test_says_what_windows_reports(monkeypatch):
    monkeypatch.setattr(power_status, "read_windows_power_status", lambda: (0, 1))
    assert power_status.on_battery()
    monkeypatch.setattr(power_status, "read_windows_power_status", lambda: (1, 128))
    assert not power_status.on_battery()


def test_when_the_power_status_cannot_be_read_it_is_not_on_battery(monkeypatch):
    monkeypatch.setattr(power_status, "read_windows_power_status", lambda: None)
    assert not power_status.on_battery()


@pytest.mark.skipif(sys.platform != "win32", reason="GetSystemPowerStatus 只有 Windows 有")
def test_reads_the_power_status_of_this_windows_machine():
    status = power_status.read_windows_power_status()

    assert status is not None
    ac_line_status, battery_flag = status
    assert ac_line_status in (0, 1, 255)
    assert 0 <= battery_flag <= 255


@pytest.mark.skipif(sys.platform == "win32", reason="測的是 Windows 以外，例如 Docker 模式的 API 容器")
def test_other_systems_never_run_on_battery():
    assert power_status.read_windows_power_status() is None
    assert not power_status.on_battery()


@pytest.mark.parametrize(("aoac", "expected"), [(True, True), (False, False), (None, False)],
                         ids=["新式待命", "傳統的睡眠（S3）", "讀不到"])
def test_says_whether_windows_reports_modern_standby(monkeypatch, aoac, expected):
    monkeypatch.setattr(power_status, "read_windows_aoac", lambda: aoac)
    assert power_status.modern_standby() is expected


@pytest.mark.skipif(sys.platform != "win32", reason="CallNtPowerInformation 只有 Windows 有")
def test_reads_whether_this_windows_machine_uses_modern_standby():
    assert isinstance(power_status.read_windows_aoac(), bool)


def test_other_systems_never_use_modern_standby(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert power_status.read_windows_aoac() is None
    assert not power_status.modern_standby()
