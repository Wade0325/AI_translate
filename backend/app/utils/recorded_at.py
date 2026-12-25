"""錄音時間（recorded at）：檔案裡記的錄音時間，換成這台電腦的當地時間（#441）。

每種格式記在不同的地方，ffprobe 統一成三個標籤。照這個順序，用第一個看得懂又合理的：

1. ``com.apple.quicktime.creationdate``：iPhone 錄影的時間，寫著時區。
   https://developer.apple.com/documentation/quicktime-file-format/quicktime_metadata_keys
2. ``date``：錄下內容的時間。只有年份或日期的當成沒有，音樂檔寫的多半是發行日期。寫了時間的有：

   - MP3 的 ID3v2.3 把年、日月、時分各記一欄（TYER、TDAT、TIME），沒有時區，是錄音機自己的時鐘；ffprobe 接成
     一個。https://mutagen-specs.readthedocs.io/en/latest/id3/id3v2.3.0.html
   - MP3 的 ID3v2.4 的 TDRC 不寫時區，規格說都是 UTC。
     https://mutagen-specs.readthedocs.io/en/latest/id3/id3v2.4.0-structure.html
   - MP4、MOV、M4A 的 ©day 與 FLAC 的 DATE：寫了時區就換算，沒寫的當成當地時間。
     https://developer.apple.com/documentation/quicktime-file-format/user_data_atoms
3. ``creation_time``：寫出檔案的時間。剪過或匯出過的檔案會比錄音晚，所以排最後：

   - MP4、MOV、M4V、3GP、M4A 的 mvhd（ISO/IEC 14496-12 的 8.2.2）、MKV 與 WebM 的 DateUTC（RFC 9559 的
     5.1.2.11），以及 WMV 的 Creation Date：都是 UTC，ffprobe 會寫明。
   - AVI 的 IDIT：相機自己的時鐘，沒有時區。

WAV 的 bext 分成日期與時間兩欄（OriginationDate、OriginationTime），中間可以是任何符號，沒有時區，是錄音機自己的
時鐘。ffprobe 把日期放在 ``date``、時間放在 ``creation_time``，要先接起來才看得懂。
https://tech.ebu.ch/docs/tech/tech3285.pdf

只取時間：標籤常有人名、地點，其他標籤不讀進來，看不懂的原文也不寫進 log（ADR 0005）。
"""

import re
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Optional

from app.utils.audio import read_tags

_TAGS = ("com.apple.quicktime.creationdate", "date", "creation_time")

_BEXT = re.compile(r"(\d{4})\D(\d\d)\D(\d\d) (\d\d)\D(\d\d)\D(\d\d)")
"""WAV 的 bext：``date`` 與 ``creation_time`` 接起來的樣子。"""

_ID3V24 = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?")
"""MP3 的 ID3v2.4 寫的時間：中間是 T、不寫時區，規格說都是 UTC。ffprobe 從 ID3v2.3 接起來的，中間是空白。"""

_DATE_WITH_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d")

_EARLIEST = datetime(1981, 1, 1)
"""更早的時間當成沒有：沒設定過的時鐘停在各系統計時的起點，是 1601（Windows）、1904（QuickTime）、1970（Unix）與
1980 年（FAT）的第一天。1981 年以後的照收：數位化的舊錄音帶會寫當年的時間。"""


def read_recorded_at(path: Path) -> Optional[datetime]:
    """這個檔案的錄音時間；沒有記、讀不出來或不合理時是 None。"""
    tags = read_tags(path, _TAGS)
    bext = {"{}-{}-{} {}:{}:{}".format(*match.groups())
            for date in tags["date"] for time in tags["creation_time"]
            if (match := _BEXT.fullmatch(f"{date} {time}"))}
    if bext:
        # 兩個不同的日期：一個是 bext 的，另一個是 INFO 的 ICRD（多半是發行日期），分不出來就當成沒有
        return local_time(bext.pop()) if len(bext) == 1 else None
    is_mp3 = path.suffix.lower() == ".mp3"
    for name in _TAGS:
        for value in tags[name]:
            recorded_at = local_time(f"{value}Z" if is_mp3 and _ID3V24.fullmatch(value) else value)
            if recorded_at is not None:
                return recorded_at
    return None


def local_time(value: object, *, zone: Optional[tzinfo] = None) -> Optional[datetime]:
    """把寫成文字的時間換成這台電腦的當地時間，不帶時區（和資料庫裡其他時間一樣）。

    合不合理只看這裡：上傳時讀到的標籤與瀏覽器送來的時間都經過它。看不懂、只有日期沒有時間、早於
    :data:`_EARLIEST` 或日期還沒到的，回傳 None。沒寫時區的當成已經是當地時間。

    還沒到只看日期：時鐘快了幾分鐘的錄音機、從夏令時間調回來時重複的那一小時，時間會比現在晚一點。

    ``zone`` 是要換成的時區，不給就是這台電腦的（測試才給）。
    """
    if not isinstance(value, str) or not _DATE_WITH_TIME.match(value):
        return None
    try:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is not None:
            moment = moment.astimezone(zone).replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        # OSError：Windows 換不了 1970 年以前與太遠的年份。例外的文字帶著原文，不寫進 log
        return None
    return moment if _EARLIEST <= moment and moment.date() <= datetime.now(zone).date() else None
