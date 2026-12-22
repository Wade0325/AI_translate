"""這台電腦現在是不是在用電池（#410）：轉錄頁選 CPU 時，正在用電池就建議接上電源（#402 Q11）。

從後端讀 Windows 的電源狀態，不靠瀏覽器：使用者的瀏覽器可能是 Firefox，沒有電池的 API。只用標準函式庫。
"""

from __future__ import annotations

import sys

AC_OFFLINE = 0
"""``ACLineStatus``：沒接電源。另外兩個值是 1（接著電源）與 255（不知道）。"""

NO_SYSTEM_BATTERY = 128
"""``BatteryFlag`` 的「沒有電池」位元。"""

BATTERY_FLAG_UNKNOWN = 255
"""``BatteryFlag``：讀不到電池的狀態（每個位元都是 1，所以不能只看 :data:`NO_SYSTEM_BATTERY`）。"""


def runs_on_battery(ac_line_status: int, battery_flag: int) -> bool:
    """Windows 的 ``SYSTEM_POWER_STATUS`` 這兩個值是不是「正在用電池」：沒接電源，而且有電池。

    接著電源、不知道有沒有接、沒有電池（桌機）、讀不到電池的狀態都不算：不知道的不提示。
    https://learn.microsoft.com/windows/win32/api/winbase/ns-winbase-system_power_status
    """
    return (ac_line_status == AC_OFFLINE and battery_flag != BATTERY_FLAG_UNKNOWN
            and not battery_flag & NO_SYSTEM_BATTERY)


def on_battery() -> bool:
    """這台電腦現在正在用電池（:func:`runs_on_battery`）；讀不到、不是 Windows 時是 False。每次都重新讀：一次系統呼叫，
    很快，轉錄頁選 CPU 時每隔幾秒問一次（``GET /setting/local-models/power``）。"""
    status = read_windows_power_status()
    return status is not None and runs_on_battery(*status)


def read_windows_power_status() -> tuple[int, int] | None:
    """Windows 的 ``GetSystemPowerStatus`` 回報的 ``(ACLineStatus, BatteryFlag)``；呼叫失敗、不是 Windows（例如 Docker
    模式的 API 容器）時是 None。"""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class SystemPowerStatus(ctypes.Structure):  # SYSTEM_POWER_STATUS
        # Windows 的 BYTE 是無號的；ctypes 的 wintypes.BYTE 卻是有號的 c_byte（128「沒有電池」會讀成 -128），所以用 c_ubyte
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]

    try:
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetSystemPowerStatus.argtypes = [ctypes.POINTER(SystemPowerStatus)]
        kernel32.GetSystemPowerStatus.restype = wintypes.BOOL
        status = SystemPowerStatus()
        if not kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return None
    except (OSError, AttributeError):
        return None
    return status.ACLineStatus, status.BatteryFlag
