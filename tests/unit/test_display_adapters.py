"""Windows 的顯示卡清單（#407）：裝置選單要列出 Intel、AMD 顯卡（停用），以及 PyTorch 看不到的 NVIDIA 顯卡。

:func:`displays.adapters_from` 把 Windows（SetupAPI）回報的每個顯示卡類別的裝置整理成使用者的顯卡；真的讀
（:func:`displays.detect`）只在 Windows 上跑。欄位的值照 2026-12-22 在維護者的電腦上讀到的（研究區
runs/407-display-probe/）。
"""
import sys

import pytest

from app.transcription.local import displays
from app.transcription.local.displays import DisplayAdapter, PciLocation, Reported

REAL_DETECT = displays.detect
"""真的讀：tests/conftest.py 的 ``no_display_adapters`` 在每個測試把 ``displays.detect`` 換成空的，這裡在換之前先留著。"""

RTX_4080 = Reported("NVIDIA GeForce RTX 4080 SUPER", ("PCI\\VEN_10DE&DEV_2702&SUBSYS_41401458&REV_A1",
                                                      "PCI\\VEN_10DE&DEV_2702&SUBSYS_41401458"),
                    service="nvlddmkm", bus=1, address=0)
UHD_770 = Reported("Intel(R) UHD Graphics 770", ("PCI\\VEN_8086&DEV_4680&SUBSYS_D0001458&REV_0C",),
                   service="igfxn", bus=0, address=0x20000)
"""PCI 位址的高 16 位元是裝置編號、低 16 位元是功能編號：0x20000 是裝置 2、功能 0。"""


class TestTheUsersCards:
    def test_nvidia_intel_and_amd_cards_on_pci(self):
        radeon = Reported("AMD Radeon(TM) Graphics", ("PCI\\VEN_1002&DEV_1638&SUBSYS_88ED103C&REV_C5",),
                          service="amdkmdag", bus=4, address=0)

        assert displays.adapters_from([RTX_4080, UHD_770, radeon]) == (
            DisplayAdapter("NVIDIA GeForce RTX 4080 SUPER", "nvidia", pci=PciLocation(1, 0)),
            DisplayAdapter("Intel UHD Graphics 770", "intel", pci=PciLocation(0, 2)),
            DisplayAdapter("AMD Radeon Graphics", "amd", pci=PciLocation(4, 0)))

    def test_virtual_display_adapters_are_not_the_users_cards(self):
        virtual = [
            # 維護者的電腦上停用的虛擬顯示器
            Reported("Virtual Display Driver", ("Root\\MttVDD",), service="WUDFRd"),
            Reported("Microsoft Remote Display Adapter", ("SWD\\RemoteDisplayEnum\\RdpIdd_IndirectDisplay",),
                     service="RdpIdd_IndirectDisplay"),
            Reported("Microsoft Basic Display Adapter", ("ROOT\\BasicDisplay",), service="BasicDisplay"),
            Reported("Microsoft Hyper-V Video", ("VMBUS\\{da0a7802-e377-4aac-8e77-0558eb1073f8}",),
                     service="HyperVideo"),
            Reported("VMware SVGA 3D", ("PCI\\VEN_15AD&DEV_0405&SUBSYS_040515AD&REV_00",), service="vm3dmp",
                     bus=0, address=0xF0000),
        ]

        assert displays.adapters_from([*virtual, UHD_770]) == (
            DisplayAdapter("Intel UHD Graphics 770", "intel", pci=PciLocation(0, 2)),)

    def test_a_card_without_its_driver_is_named_by_its_maker(self):
        # 沒裝 NVIDIA 驅動時，Windows 用 Microsoft 基本顯示卡驅動顯示這張卡，型號讀不到
        no_driver = Reported("Microsoft Basic Display Adapter", ("PCI\\VEN_10DE&DEV_1C03&SUBSYS_85AE1043&REV_A1",),
                             service="BasicDisplay", bus=1, address=0)

        assert displays.adapters_from([no_driver]) == (DisplayAdapter("NVIDIA 顯卡", "nvidia", pci=PciLocation(1, 0)),)


class TestReading:
    def test_unreadable_means_no_cards(self, monkeypatch):
        # 讀不到清單時照樣能用本機，只是選單上少了停用的那幾列
        def fails():
            raise OSError("SetupAPI 失敗")

        monkeypatch.setattr(displays, "_reported", fails)

        assert REAL_DETECT() == ()

    def test_outside_windows_there_is_no_list(self, monkeypatch):
        # Docker 模式的 API 容器與 CI 的 Linux
        monkeypatch.setattr(sys, "platform", "linux")

        assert REAL_DETECT() == ()

    @pytest.mark.skipif(sys.platform != "win32", reason="讀 Windows 的顯示卡清單")
    def test_this_windows_computer(self):
        found = REAL_DETECT()

        assert isinstance(found, tuple)
        assert all(isinstance(card, DisplayAdapter) and card.vendor in ("nvidia", "intel", "amd") for card in found)
