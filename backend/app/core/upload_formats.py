"""格式只看副檔名，不看瀏覽器給的 MIME 類型：Windows 上的瀏覽器照登錄檔給 MIME，常常是空的或對不上"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import PurePath
from typing import Literal, Tuple, Union

MAX_UPLOAD_BYTES = 2 * 1024 ** 3

Kind = Literal["audio", "video"]


@dataclass(frozen=True)
class UploadFormat:
    extension: str
    label: str
    kind: Kind
    kept_as_is: bool
    """瀏覽器播得了、Gemini 收、長度也讀得準的才照原檔留著，其他的上傳時轉成 FLAC（#416）。"""


_MORE_EXTENSIONS = {"AMR": (".awb",), "OGG": (".oga",), "3GP": (".3gpp",)}


def _formats(kind: Kind, *labels: str, kept_as_is: bool = False) -> Tuple[UploadFormat, ...]:
    return tuple(UploadFormat(extension, label, kind, kept_as_is)
                 for label in labels
                 for extension in (f".{label.lower()}", *_MORE_EXTENSIONS.get(label, ())))


UPLOAD_FORMATS: Tuple[UploadFormat, ...] = (
    *_formats("audio", "MP3", "WAV", "M4A", "FLAC", kept_as_is=True),
    *_formats("audio", "AAC", "AMR", "3GA", "OGG", "OPUS", "QTA"),
    *_formats("video", "MP4", "MOV", "MKV", "WebM", "AVI", "WMV", "M4V", "3GP", "MPG", "MPEG"),
)

_BY_EXTENSION = {f.extension: f for f in UPLOAD_FORMATS}


@dataclass(frozen=True)
class Rejected:
    reason: str


def check_upload(filename: str, size: int) -> Union[UploadFormat, Rejected]:
    extension = PurePath(filename).suffix.lower()
    upload_format = _BY_EXTENSION.get(extension)
    if upload_format is None:
        shown = extension or "沒有副檔名"
        return Rejected(f"不支援這種檔案格式（{shown}）。可以上傳的音檔：{_labels('audio')}；"
                        f"影片：{_labels('video')}")
    if size <= 0:
        return Rejected("檔案是空的（0 位元組），請確認檔案沒有損壞")
    if size > MAX_UPLOAD_BYTES:
        return Rejected(f"檔案太大（{_size_text(size)}），上限是 {_size_text(MAX_UPLOAD_BYTES)}。"
                        "音檔可以先轉成 FLAC 或 MP3，影片可以先剪成幾段再上傳")
    return upload_format


def limits() -> dict:
    return {
        "formats": [{"extension": f.extension, "label": f.label, "kind": f.kind}
                    for f in UPLOAD_FORMATS],
        "max_bytes": MAX_UPLOAD_BYTES,
    }


def _labels(kind: Kind) -> str:
    return "、".join(dict.fromkeys(f.label for f in UPLOAD_FORMATS if f.kind == kind))


def _size_text(size: int) -> str:
    tenths = math.ceil(size * 10 / 1024 ** 3)
    return f"{tenths // 10} GB" if tenths % 10 == 0 else f"{tenths / 10:.1f} GB"
