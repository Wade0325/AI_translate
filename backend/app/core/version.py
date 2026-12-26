from pathlib import Path

VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"

DEV_VERSION = "dev"


def read_version(path: Path = VERSION_FILE) -> str:
    """PowerShell 寫的檔案可能帶 BOM 與 CRLF"""
    try:
        text = path.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return DEV_VERSION
    return text or DEV_VERSION


APP_VERSION = read_version()
