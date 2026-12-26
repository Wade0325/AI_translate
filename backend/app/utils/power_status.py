"""不靠瀏覽器：使用者的瀏覽器可能是 Firefox，沒有電池的 API。"""

from __future__ import annotations

import sys

AC_OFFLINE = 0

NO_SYSTEM_BATTERY = 128

BATTERY_FLAG_UNKNOWN = 255
"""讀不到電池的狀態（每個位元都是 1，所以不能只看 :data:`NO_SYSTEM_BATTERY`）。"""

SYSTEM_POWER_CAPABILITIES = 4


def runs_on_battery(ac_line_status: int, battery_flag: int) -> bool:
    """https://learn.microsoft.com/windows/win32/api/winbase/ns-winbase-system_power_status"""
    return (ac_line_status == AC_OFFLINE and battery_flag != BATTERY_FLAG_UNKNOWN
            and not battery_flag & NO_SYSTEM_BATTERY)


def on_battery() -> bool:
    status = read_windows_power_status()
    return status is not None and runs_on_battery(*status)


def read_windows_power_status() -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class SystemPowerStatus(ctypes.Structure):
        # ctypes 的 wintypes.BYTE 卻是有號的 c_byte（128「沒有電池」會讀成 -128），所以用 c_ubyte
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
    return read_windows_aoac() is True


def read_windows_aoac() -> bool | None:
    """``AoAc``：系統支援 S0 低電源閒置，也就是新式待命。
    https://learn.microsoft.com/windows/win32/api/winnt/ns-winnt-system_power_capabilities
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class BatteryReportingScale(ctypes.Structure):
        _fields_ = [("Granularity", wintypes.DWORD), ("Capacity", wintypes.DWORD)]

    class SystemPowerCapabilities(ctypes.Structure):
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
