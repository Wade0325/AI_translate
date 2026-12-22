"""這台電腦現在是不是在用電池（#410）：轉錄頁選 CPU 時，正在用電池就建議接上電源（#402 Q11）。

Windows 的 ``GetSystemPowerStatus`` 回報兩個值：``ACLineStatus``（0 沒接電源、1 接著電源、255 不知道）與 ``BatteryFlag``
（位元旗標：1 電量高、2 低、4 極低、8 充電中、128 沒有電池；255 讀不到電池的狀態）。
https://learn.microsoft.com/windows/win32/api/winbase/ns-winbase-system_power_status

這台電腦是不是新式待命（#411）：新式待命的筆電用電池時，本機有任務在跑就連螢幕也要求亮著（#402 Q29）。看 Windows 的
``CallNtPowerInformation(SystemPowerCapabilities)`` 回報的 ``AoAc``（支援 S0 低電源閒置）。
https://learn.microsoft.com/windows/win32/api/winnt/ns-winnt-system_power_capabilities
"""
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
    # 讀不到時當成不是：螢幕照樣會關
    monkeypatch.setattr(power_status, "read_windows_aoac", lambda: aoac)
    assert power_status.modern_standby() is expected


@pytest.mark.skipif(sys.platform != "win32", reason="CallNtPowerInformation 只有 Windows 有")
def test_reads_whether_this_windows_machine_uses_modern_standby():
    # 不需要系統管理員。維護者的桌機讀到 False，和 powercfg /a 的「待命 (S0 低電源閒置)：系統韌體不支援」一致
    assert isinstance(power_status.read_windows_aoac(), bool)


def test_other_systems_never_use_modern_standby(monkeypatch):
    # 例如 Docker 模式的容器（Linux）：不碰 Windows 的 API
    monkeypatch.setattr(sys, "platform", "linux")
    assert power_status.read_windows_aoac() is None
    assert not power_status.modern_standby()
