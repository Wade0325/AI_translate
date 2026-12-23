"""這台電腦的電源狀態：從後端讀 Windows 的，只用標準函式庫。

- 現在是不是在用電池（#410）：轉錄頁選 CPU 時，正在用電池就建議接上電源（#402 Q11）。不靠瀏覽器：使用者的瀏覽器
  可能是 Firefox，沒有電池的 API。
- 是不是新式待命（#411）：新式待命的筆電用電池時，本機有任務在跑就連螢幕也要求亮著（#402 Q29，
  :mod:`app.runtime.keep_awake`）。
"""

from __future__ import annotations

import sys

AC_OFFLINE = 0
"""``ACLineStatus``：沒接電源。另外兩個值是 1（接著電源）與 255（不知道）。"""

NO_SYSTEM_BATTERY = 128
"""``BatteryFlag`` 的「沒有電池」位元。"""

BATTERY_FLAG_UNKNOWN = 255
"""``BatteryFlag``：讀不到電池的狀態（每個位元都是 1，所以不能只看 :data:`NO_SYSTEM_BATTERY`）。"""

SYSTEM_POWER_CAPABILITIES = 4
"""``CallNtPowerInformation`` 的 ``SystemPowerCapabilities``：讀 ``SYSTEM_POWER_CAPABILITIES``。"""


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


def modern_standby() -> bool:
    """這台電腦用新式待命（Modern Standby）；讀不到、不是 Windows 時是 False。

    用新式待命還是傳統的睡眠（S3）由硬體與韌體決定，換一種要重灌 Windows，app 執行途中不會變。
    """
    return read_windows_aoac() is True


def read_windows_aoac() -> bool | None:
    """Windows 的 ``CallNtPowerInformation(SystemPowerCapabilities)`` 回報的 ``AoAc``：系統支援 S0 低電源閒置，也就是
    新式待命。呼叫失敗、不是 Windows 時是 None。不需要系統管理員。
    https://learn.microsoft.com/windows/win32/api/winnt/ns-winnt-system_power_capabilities
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class BatteryReportingScale(ctypes.Structure):  # BATTERY_REPORTING_SCALE
        _fields_ = [("Granularity", wintypes.DWORD), ("Capacity", wintypes.DWORD)]

    class SystemPowerCapabilities(ctypes.Structure):  # SYSTEM_POWER_CAPABILITIES，照 winnt.h，共 76 位元組
        # BOOLEAN 與 BYTE 都是無號的一個位元組，用 c_ubyte（見上面的 SystemPowerStatus）；SYSTEM_POWER_STATE 是 enum
        _fields_ = [(name, ctypes.c_ubyte) for name in (
            "PowerButtonPresent", "SleepButtonPresent", "LidPresent", "SystemS1", "SystemS2", "SystemS3",
            "SystemS4", "SystemS5", "HiberFilePresent", "FullWake", "VideoDimPresent", "ApmPresent",
            "UpsPresent", "ThermalControl", "ProcessorThrottle", "ProcessorMinThrottle",
            "ProcessorMaxThrottle", "FastSystemS4", "Hiberboot", "WakeAlarmPresent", "AoAc",
            "DiskSpinDown", "HiberFileType", "AoAcConnectivitySupported")] + [
            ("spare3", ctypes.c_ubyte * 6), ("SystemBatteriesPresent", ctypes.c_ubyte),
            ("BatteriesAreShortTerm", ctypes.c_ubyte), ("BatteryScale", BatteryReportingScale * 3)] + [
            (name, ctypes.c_int) for name in (
                "AcOnLineWake", "SoftLidWake", "RtcWake", "MinDeviceWakeState", "DefaultLowLatencyWake")]

    try:
        powrprof = ctypes.WinDLL("powrprof")
        powrprof.CallNtPowerInformation.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
                                                    ctypes.c_void_p, wintypes.ULONG]
        powrprof.CallNtPowerInformation.restype = ctypes.c_long  # NTSTATUS，0 是成功
        capabilities = SystemPowerCapabilities()
        if powrprof.CallNtPowerInformation(SYSTEM_POWER_CAPABILITIES, None, 0, ctypes.byref(capabilities),
                                           ctypes.sizeof(capabilities)) != 0:
            return None
    except (OSError, AttributeError):
        return None
    return bool(capabilities.AoAc)
