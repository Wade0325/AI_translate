"""只用標準函式庫（ctypes）：不開 PowerShell（每次多 1 秒多）、不用 wmic（Windows 11 24H2 起沒有）、
不讀登錄檔的顯示卡類別（拔掉的卡會留在那裡）。PCI 的位置用數字的欄位：位置的文字
（``SPDRP_LOCATION_INFORMATION``）是本地化的。
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple

from app.transcription.local.cpu import without_trademarks
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

VENDORS = {"10DE": "nvidia", "8086": "intel", "1002": "amd", "1022": "amd"}

VENDOR_NAMES = {"nvidia": "NVIDIA", "intel": "Intel", "amd": "AMD"}

BASIC_DISPLAY_SERVICE = "BasicDisplay"
"""卡沒裝自己的驅動時 Windows 用它顯示，說明只寫「Microsoft Basic Display Adapter」，看不出型號。"""


@dataclass(frozen=True)
class PciLocation:
    bus: int
    device: int


@dataclass(frozen=True)
class DisplayAdapter:
    name: str
    vendor: str
    pci: PciLocation | None = None


class Reported(NamedTuple):
    description: str
    hardware_ids: tuple[str, ...]
    service: str | None = None
    bus: int | None = None
    address: int | None = None
    """高 16 位元是裝置編號、低 16 位元是功能編號。"""


_PCI_VENDOR = re.compile(r"^PCI\\VEN_([0-9A-F]{4})", re.IGNORECASE)


def adapters_from(reported: Iterable[Reported]) -> tuple[DisplayAdapter, ...]:
    found = []
    for device in reported:
        vendor = _vendor(device.hardware_ids)
        if vendor is None:
            continue
        model = " ".join(without_trademarks(device.description).split())
        name = f"{VENDOR_NAMES[vendor]} 顯卡" if device.service == BASIC_DISPLAY_SERVICE or not model else model
        pci = None if device.bus is None or device.address is None else PciLocation(device.bus, device.address >> 16)
        found.append(DisplayAdapter(name, vendor, pci))
    return tuple(found)


def _vendor(hardware_ids: Iterable[str]) -> str | None:
    for hardware_id in hardware_ids:
        match = _PCI_VENDOR.match(hardware_id)
        if match:
            return VENDORS.get(match.group(1).upper())
    return None


_failure_logged = False


def detect() -> tuple[DisplayAdapter, ...]:
    global _failure_logged
    if sys.platform != "win32":
        return ()
    try:
        return adapters_from(_reported())
    except Exception as e:
        if not _failure_logged:
            _failure_logged = True
            logger.info(f"讀不到 Windows 的顯示卡清單，裝置選單不列 Intel、AMD 顯卡：{type(e).__name__}: {e}")
        return ()


_DIGCF_PRESENT = 0x2
_SPDRP_DEVICEDESC = 0x0
_SPDRP_HARDWAREID = 0x1
_SPDRP_SERVICE = 0x4
_SPDRP_BUSNUMBER = 0x15
_SPDRP_ADDRESS = 0x1C
_REG_DWORD = 4
_REG_MULTI_SZ = 7


def _reported() -> list[Reported]:
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    class Guid(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    class DevInfoData(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", Guid), ("DevInst", wintypes.DWORD),
                    ("Reserved", ctypes.c_size_t)]

    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    get_class_devices = setupapi.SetupDiGetClassDevsW
    get_class_devices.restype = wintypes.HANDLE
    get_class_devices.argtypes = [ctypes.POINTER(Guid), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
    enumerate_device = setupapi.SetupDiEnumDeviceInfo
    enumerate_device.restype = wintypes.BOOL
    enumerate_device.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(DevInfoData)]
    get_property = setupapi.SetupDiGetDeviceRegistryPropertyW
    get_property.restype = wintypes.BOOL
    get_property.argtypes = [wintypes.HANDLE, ctypes.POINTER(DevInfoData), wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, wintypes.DWORD,
                             ctypes.POINTER(wintypes.DWORD)]
    destroy = setupapi.SetupDiDestroyDeviceInfoList
    destroy.restype = wintypes.BOOL
    destroy.argtypes = [wintypes.HANDLE]

    display_class = Guid(0x4D36E968, 0xE325, 0x11CE, (ctypes.c_ubyte * 8)(0xBF, 0xC1, 0x08, 0x00, 0x2B, 0xE1, 0x03, 0x18))
    handle = get_class_devices(ctypes.byref(display_class), None, None, _DIGCF_PRESENT)
    if not handle or handle == ctypes.c_void_p(-1).value:  # INVALID_HANDLE_VALUE
        raise OSError(ctypes.get_last_error(), "SetupDiGetClassDevsW 失敗")

    def read(info: DevInfoData, code: int) -> int | str | tuple[str, ...] | None:
        kind, size = wintypes.DWORD(), wintypes.DWORD()
        get_property(handle, ctypes.byref(info), code, ctypes.byref(kind), None, 0, ctypes.byref(size))
        if not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if not get_property(handle, ctypes.byref(info), code, ctypes.byref(kind), buffer, size, None):
            return None
        raw = buffer.raw[:size.value]
        if kind.value == _REG_DWORD:
            return int.from_bytes(raw[:4], "little")
        text = raw.decode("utf-16-le")
        if kind.value == _REG_MULTI_SZ:
            return tuple(part for part in text.split("\0") if part)
        return text.split("\0")[0]

    def text(value: object) -> str | None:
        return value if isinstance(value, str) else None

    def number(value: object) -> int | None:
        return value if isinstance(value, int) else None

    found = []
    try:
        index = 0
        while True:
            info = DevInfoData()
            info.cbSize = ctypes.sizeof(DevInfoData)
            if not enumerate_device(handle, index, ctypes.byref(info)):
                break  # ERROR_NO_MORE_ITEMS
            hardware_ids = read(info, _SPDRP_HARDWAREID)
            found.append(Reported(
                text(read(info, _SPDRP_DEVICEDESC)) or "",
                hardware_ids if isinstance(hardware_ids, tuple) else (),
                service=text(read(info, _SPDRP_SERVICE)),
                bus=number(read(info, _SPDRP_BUSNUMBER)),
                address=number(read(info, _SPDRP_ADDRESS))))
            index += 1
    finally:
        destroy(handle)
    return found
