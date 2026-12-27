from __future__ import annotations

import errno
import os
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest


@contextmanager
def open_elsewhere(path: Path):
    """別的程式開著的檔案，Windows 上不能搬、不能刪；別的系統可以，用替身做出一樣的錯誤。"""
    def refused(real):
        def call(target, *args, **kwargs):
            if Path(target) == path:
                raise PermissionError(errno.EACCES, "檔案正由另一個程序使用", str(target))
            return real(target, *args, **kwargs)
        return call

    with path.open("rb"), pytest.MonkeyPatch.context() as patch:
        if sys.platform != "win32":
            for name in ("rename", "replace", "unlink", "remove"):
                patch.setattr(os, name, refused(getattr(os, name)))
        yield
