"""錄音時間（recorded at）：檔案裡記的錄音時間，換成這台電腦的當地時間（#441）。

每種格式記在不同的地方，ffprobe 統一成三個標籤。照這個順序，用第一個看得懂又合理的：

1. ``com.apple.quicktime.creationdate``：iPhone 拍的影片，寫著時區。同一個檔案的 ``creation_time`` 可能是
   匯出的時間，所以先看它。
   https://developer.apple.com/documentation/quicktime-file-format/quicktime_metadata_keys
2. ``creation_time``：

   - MP4、MOV、M4V、3GP、M4A 的 mvhd（ISO/IEC 14496-12 的 8.2.2）、MKV 與 WebM 的 DateUTC（RFC 9559 的
     5.1.2.11），以及 WMV 的建立時間：都是 UTC，ffprobe 會寫明。
   - WAV 的 bext：錄音機自己的時鐘，沒有時區。日期與時間分兩欄，中間可以是任何符號；ffprobe 把時間放在這裡，
     日期放在 ``date``。https://tech.ebu.ch/docs/tech/tech3285.pdf（OriginationDate、OriginationTime）
   - AVI 的 IDIT：相機自己的時鐘，沒有時區。

3. ``date``：只有年份或日期的當成沒有，音樂檔寫的多半是發行日期。寫了時間的是 MP3 的錄音時間：

   - ID3v2.3 把年、日月、時分各記一欄（TYER、TDAT、TIME），沒有時區，是錄音機自己的時鐘；ffprobe 接成一個。
     https://mutagen-specs.readthedocs.io/en/latest/id3/id3v2.3.0.html
   - ID3v2.4 的 TDRC 不寫時區，規格說都是 UTC。
     https://mutagen-specs.readthedocs.io/en/latest/id3/id3v2.4.0-structure.html

只取時間：標籤常有人名、地點，其他標籤不讀進來，看不懂的原文也不寫進 log（ADR 0005）。
"""

import re
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Optional

from app.utils.audio import read_tags

_TAGS = ("com.apple.quicktime.creationdate", "creation_time", "date")

_BEXT = re.compile(r"(\d{4})\D(\d\d)\D(\d\d) (\d\d)\D(\d\d)\D(\d\d)")
"""WAV 的 bext：``date`` 與 ``creation_time`` 接起來的樣子。"""

_ID3_UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?")
"""ID3v2.4 的寫法：中間是 T、沒有時區。ffprobe 從 AVI 與 ID3v2.3 接起來的，中間是空白。"""

_DATE_WITH_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d")

_EARLIEST = datetime(1991, 1, 1)
"""更早的時間當成沒有：WAV 與 QuickTime 都是 1991 年才有的格式，再早的多半是沒設定過的時鐘，或格式自己的起點
（1601、1904、1970、1980 年）。"""


def read_recorded_at(path: Path) -> Optional[datetime]:
    """這個檔案的錄音時間；沒有記、讀不出來或不合理時是 None。"""
    tags = read_tags(path, _TAGS)
    bext = _BEXT.fullmatch(f"{tags.get('date')} {tags.get('creation_time')}")
    if bext:
        return local_time("{}-{}-{} {}:{}:{}".format(*bext.groups()))
    for name in _TAGS:
        # 檔案裡有好幾份時，ffprobe 用「;」接起來
        value = tags.get(name, "").split(";")[0]
        if _ID3_UTC.fullmatch(value):
            value += "Z"
        recorded_at = local_time(value)
        if recorded_at is not None:
            return recorded_at
    return None


def local_time(value: object, *, zone: Optional[tzinfo] = None) -> Optional[datetime]:
    """把寫成文字的時間換成這台電腦的當地時間，不帶時區（和資料庫裡其他時間一樣）。

    合不合理只看這裡：上傳時讀到的標籤與瀏覽器送來的時間都經過它。看不懂、只有日期沒有時間、早於
    :data:`_EARLIEST` 或還沒到的，回傳 None。沒寫時區的當成已經是當地時間。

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
    now = datetime.now(zone).replace(tzinfo=None)
    return moment if _EARLIEST <= moment <= now else None
