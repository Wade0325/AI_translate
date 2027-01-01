import logging
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional, TextIO
from urllib.parse import quote

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def _worth_printing(record: logging.LogRecord) -> bool:
    match record.args:
        case (_, "GET", str(path), _, int(status)) if path.partition("?")[0] == "/api/v1/tasks":
            return status >= 400
    return True


logging.getLogger("uvicorn.access").addFilter(_worth_printing)

_FORMAT = '%(asctime)s - %(levelname)s - [%(path_aligned)s] - %(message)s'
_DATE_FORMAT = '%Y-%m-%d %H:%M:%S'


class PathAlignedFormatter(logging.Formatter):
    def __init__(self):
        super().__init__(_FORMAT, datefmt=_DATE_FORMAT)

    def format(self, record):
        if hasattr(record, 'name') and record.name:
            name_parts = record.name.split('.')
            if len(name_parts) >= 3 and name_parts[0] == 'app':
                if len(name_parts) >= 4:
                    path_display = f"{name_parts[-2]}/{record.filename}"
                else:
                    path_display = f"{name_parts[-1]}/{record.filename}"
            else:
                path_display = record.filename
        else:
            path_display = record.filename

        file_line = f"{path_display}:{record.lineno}"
        record.path_aligned = f"{file_line:<25}"
        return super().format(record)


def _home_pattern(home: str) -> Optional[re.Pattern]:
    parts = [part for part in re.split(r"[\\/]", home) if part]
    rooted = home[:1] in ("/", "\\")
    if not parts or (len(parts) == 1 and not rooted):
        return None
    separator = r"[\\/]+"
    return re.compile((separator if rooted else "") + separator.join(map(re.escape, parts)),
                      re.IGNORECASE)


class _DeidentifyingFormatter(PathAlignedFormatter):
    def __init__(self, home: str):
        super().__init__()
        self._home = _home_pattern(home)

    def format(self, record):
        text = super().format(record)
        return self._home.sub("~", text) if self._home else text


class DailyLogFile(logging.Handler):
    PREFIX = "app-"
    SUFFIX = ".log"

    def __init__(self, keep_days: int = 7, today: Callable[[], date] = date.today,
                 home: Optional[str] = None):
        super().__init__()
        self._keep_days = keep_days
        self._today = today
        self._home = home
        self._folder: Optional[Path] = None
        self._day: Optional[date] = None
        self._stream: Optional[TextIO] = None
        self._forward: Optional[Callable[[dict], None]] = None

    def forward(self, send: Callable[[dict], None]) -> None:
        self._forward = send

    def start(self, folder: Path) -> None:
        self.acquire()
        try:
            self._close_stream()
            folder.mkdir(parents=True, exist_ok=True)
            if self.formatter is None:
                self.setFormatter(_DeidentifyingFormatter(
                    self._home if self._home is not None else str(Path.home())))
            self._folder = folder
            self._open(self._today())
        finally:
            self.release()

    def stop(self) -> None:
        self.acquire()
        try:
            self._close_stream()
            self._folder = None
        finally:
            self.release()

    def emit(self, record: logging.LogRecord) -> None:
        if self._forward is not None:
            try:
                self._forward(portable_record(record))
            except Exception:
                self.handleError(record)
            return
        if self._folder is None:
            return
        try:
            today = self._today()
            stream = self._stream if today == self._day and self._stream else self._open(today)
            stream.write(self.format(record) + "\n")
            stream.flush()
        except Exception:
            self.handleError(record)

    def close(self) -> None:
        self.stop()
        super().close()

    def _open(self, day: date) -> TextIO:
        assert self._folder is not None
        self._close_stream()
        self._remove_expired(self._folder, day)
        self._stream = (self._folder / f"{self.PREFIX}{day.isoformat()}{self.SUFFIX}").open(
            "a", encoding="utf-8")
        self._day = day
        return self._stream

    def _remove_expired(self, folder: Path, today: date) -> None:
        oldest_kept = today - timedelta(days=self._keep_days - 1)
        for path in folder.glob(f"{self.PREFIX}*{self.SUFFIX}"):
            try:
                day = date.fromisoformat(path.name[len(self.PREFIX):-len(self.SUFFIX)])
            except ValueError:
                continue
            if day < oldest_kept:
                try:
                    path.unlink()
                except OSError:
                    pass

    def _close_stream(self) -> None:
        if self._stream is not None:
            self._stream.close()
        self._stream = None
        self._day = None


_PORTABLE_FIELDS = ("name", "levelno", "levelname", "pathname", "filename", "module", "lineno", "funcName",
                    "created", "msecs", "relativeCreated", "thread", "threadName", "processName", "process",
                    "stack_info")


def portable_record(record: logging.LogRecord) -> dict:
    portable = {field: getattr(record, field, None) for field in _PORTABLE_FIELDS}
    exc_text = record.exc_text
    if record.exc_info and not exc_text:
        exc_text = logging.Formatter().formatException(record.exc_info)
    return {**portable, "msg": record.getMessage(), "args": None, "exc_info": None, "exc_text": exc_text}


LOG_FILE = DailyLogFile()

_SERVER_LOGGER = "uvicorn.error"


def start_log_file(folder: Path) -> None:
    LOG_FILE.start(folder)
    server = logging.getLogger(_SERVER_LOGGER)
    if LOG_FILE not in server.handlers:
        server.addHandler(LOG_FILE)


def stop_log_file() -> None:
    logging.getLogger(_SERVER_LOGGER).removeHandler(LOG_FILE)
    LOG_FILE.stop()


def show_version_in_address(version: str) -> None:
    """升級後打開不帶版本號的網址，瀏覽器會拿出之前存的舊畫面（tools/launcher.cs 的 PageUrl）。"""
    url_format = "%s://%s:%d"
    page_url_format = f"{url_format}/?v={quote(version, safe='').replace('%', '%%')}"

    def edit(record: logging.LogRecord) -> bool:
        for field in ("msg", "color_message"):  # Uvicorn 印顏色時用的是 color_message
            text = getattr(record, field, None)
            if isinstance(text, str):
                setattr(record, field, text.replace(url_format, page_url_format))
        return True

    logging.getLogger(_SERVER_LOGGER).addFilter(edit)


def setup_logger(name: str = None) -> logging.Logger:
    logger = logging.getLogger(name)

    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(PathAlignedFormatter())
    logger.addHandler(handler)
    logger.addHandler(LOG_FILE)

    logger.propagate = False

    return logger
