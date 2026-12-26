from __future__ import annotations

import argparse
import re
import struct
import sys
import tempfile
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
BUILD_SCRIPT = ROOT / "build_release.ps1"

PRODUCT = "Mimiji"
ZIP_NAME = re.compile(rf"{PRODUCT}-(?P<version>.+)-win64\.zip")

RUNTIME_DIRS = ("temp_uploads", "vad_artifacts", "audio_store", "persistent_uploads")
DEV_DIRS = (".venv", "__pycache__", ".pytest_cache", ".cache")
SQLITE_SUFFIXES = (".db", ".db-journal", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")

PLANTED = (
    "backend/temp_uploads/planted.wav",
    "backend/vad_artifacts/planted.wav",
    "backend/audio_store/planted.wav",
    "backend/persistent_uploads/planted.wav",
    "backend/.env",
    "backend/app.db",
    "backend/.venv/planted.txt",
    "backend/__pycache__/planted.cpython-311.pyc",
    "backend/app/__pycache__/planted.cpython-311.pyc",
    "backend/.pytest_cache/planted.txt",
    "backend/.cache/planted.txt",
    "data/app.db",
    "data/.env",
    "data/audio_store/planted.wav",
)
PLANTED_CONTENT = b"planted by tools/portable_zip.py: must not end up in the portable zip\n"

MAX_LISTED = 30

BACKEND_GENERATED = ("backend/VERSION",)


def runtime_data(path: str) -> str | None:
    parts = PurePosixPath(path).parts
    if not parts:
        return None
    name = parts[-1]
    if parts[0] == "data":
        return "免安裝版的資料目錄（資料庫、設定、上傳檔與日誌）"
    for part in parts:
        if part in RUNTIME_DIRS:
            return f"執行期資料夾 {part}（使用者的音檔）"
        if part in DEV_DIRS:
            return f"開發環境的殘留 {part}"
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return "環境變數檔（可能有 API 金鑰）"
    if name.endswith(SQLITE_SUFFIXES):
        return "SQLite 資料庫"
    if name.endswith(".log"):
        return "日誌檔"
    if name.endswith(".pyc"):
        return "Python 的快取"
    return None


def _string_list(script: str, variable: str, what: str) -> list[str]:
    match = re.search(rf"^\${variable} = @\((.*?)\)", script, re.M | re.S)
    if not match:
        raise ValueError(f"build_release.ps1 裡找不到{what}（${variable} = @(...)）")
    items = [f.replace("\\", "/") for f in re.findall(r'"([^"]+)"', match.group(1))]
    if not items:
        raise ValueError(f"build_release.ps1 的{what}（${variable}）是空的")
    return items


def required_files(script: str) -> list[str]:
    return _string_list(script, "required", "第 7 步的必要檔案清單")


def backend_paths(script: str) -> list[str]:
    return _string_list(script, "BackendPaths", "後端白名單")


def _in_backend_whitelist(rel: str, allowed: Sequence[str]) -> bool:
    if rel != "backend" and not rel.startswith("backend/"):
        return True
    if rel in BACKEND_GENERATED:
        return True
    return any(rel == path or rel.startswith(f"{path}/") or path.startswith(f"{rel}/")
               for path in allowed)


@dataclass(frozen=True)
class ExeInfo:
    strings: dict[str, str]
    file_version: str
    icons: int


EXE_STRINGS = ("ProductName", "ProductVersion", "FileVersion", "FileDescription", "LegalCopyright",
               "OriginalFilename")


def read_exe_info(path: Path) -> ExeInfo | None:
    import ctypes
    from ctypes import wintypes

    version = ctypes.WinDLL("version")
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
    version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    version.GetFileVersionInfoW.restype = wintypes.BOOL
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                                       ctypes.POINTER(wintypes.UINT)]
    version.VerQueryValueW.restype = wintypes.BOOL
    shell32 = ctypes.WinDLL("shell32")
    shell32.ExtractIconExW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                       wintypes.UINT]
    shell32.ExtractIconExW.restype = wintypes.UINT

    size = version.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(str(path), 0, size, data):
        return None

    def query(block: str) -> tuple[int, int] | None:
        """字串的長度以字元計，含結尾的 NUL"""
        pointer, length = ctypes.c_void_p(), wintypes.UINT()
        if not version.VerQueryValueW(data, block, ctypes.byref(pointer), ctypes.byref(length)):
            return None
        return (pointer.value, length.value) if pointer.value else None

    fixed = query("\\")
    translation = query("\\VarFileInfo\\Translation")
    if fixed is None or translation is None or translation[1] < 4:
        return None
    # VS_FIXEDFILEINFO：dwSignature、dwStrucVersion 之後是 dwFileVersionMS 與 dwFileVersionLS
    high, low = struct.unpack_from("<II", ctypes.string_at(fixed[0], 16), 8)
    language, codepage = struct.unpack("<HH", ctypes.string_at(translation[0], 4))
    strings = {}
    for key in EXE_STRINGS:
        found = query(f"\\StringFileInfo\\{language:04x}{codepage:04x}\\{key}")
        if found is not None:
            strings[key] = ctypes.wstring_at(found[0], found[1]).rstrip("\0")
    # 圖示的索引給 -1、不給陣列時，回傳 exe 裡圖示的個數
    icons = shell32.ExtractIconExW(str(path), -1, None, None, 0)
    return ExeInfo(strings, f"{high >> 16}.{high & 0xFFFF}.{low >> 16}.{low & 0xFFFF}", icons)


def exe_problems(info: ExeInfo | None, name: str, version: str | None) -> list[str]:
    if info is None:
        return [f"{name} 沒有版本資訊"]
    problems = []
    for key, label in (("ProductName", "產品名稱"), ("FileDescription", "檔案描述")):
        if info.strings.get(key) != PRODUCT:
            problems.append(f"{name} 的{label}是「{info.strings.get(key, '')}」，應該是 {PRODUCT}")
    if version is not None and info.strings.get("ProductVersion") != version:
        problems.append(f"{name} 的產品版本是「{info.strings.get('ProductVersion', '')}」，"
                        f"應該和 backend/VERSION 一樣是 {version}")
    file_version = info.strings.get("FileVersion", "")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+", file_version) or file_version != info.file_version:
        problems.append(f"{name} 的檔案版本是「{file_version}」（數字的是 {info.file_version}），"
                        "應該是 4 個數字，兩者相同")
    release = re.fullmatch(r"v([0-9]+)\.([0-9]+)\.([0-9]+)\.([0-9]+)", version or "")
    if release is not None:
        expected = ".".join(str(int(part)) for part in release.groups())
        if info.file_version != expected:
            problems.append(f"{name} 的檔案版本是 {info.file_version}，版本號 {version} 應該是 {expected}")
    if info.icons < 1:
        problems.append(f"{name} 沒有圖示")
    return problems


EXE_READER: Callable[[Path], ExeInfo | None] | None = read_exe_info if sys.platform == "win32" else None


def batch_file_problems(data: bytes) -> list[str]:
    problems = []
    if data.startswith(b"\xef\xbb\xbf"):
        problems.append("開頭有 BOM，cmd 會把它當成第一行指令的一部分")
    elif not data.isascii():
        problems.append("有 ASCII 以外的字元，cmd 會算錯下一行的位置、把後面的字當成指令執行")
    if data.replace(b"\r\n", b"").count(b"\n"):
        problems.append("換行不是 CRLF，cmd 可能讀錯行")
    return problems


def _batch_files(zip_path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(zip_path) as archive:
        return {info.filename.replace("\\", "/"): archive.read(info) for info in archive.infolist()
                if info.filename.lower().endswith(".bat")}


def contents(zip_path: Path) -> dict[str, tuple[bool, int]]:
    with zipfile.ZipFile(zip_path) as archive:
        infos = archive.infolist()
    # Windows PowerShell 5.1 的 Compress-Archive 用 \ 當分隔符號（zip 規格是 /）
    entries = {}
    for info in infos:
        name = info.filename.replace("\\", "/")
        entries[name.rstrip("/")] = (name.endswith("/"), info.file_size)
    return entries


def _read(zip_path: Path, name: str) -> bytes | None:
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            if info.filename.replace("\\", "/") == name:
                return archive.read(info)
    return None


def _name_problems(zip_path: Path, top: str, version: str | None) -> list[str]:
    problems = []
    match = ZIP_NAME.fullmatch(zip_path.name)
    if match is None:
        problems.append(f"zip 的檔名應該是 {PRODUCT}-<版本>-win64.zip，實際是 {zip_path.name}")
    elif version is not None and match["version"] != version:
        problems.append(f"zip 檔名的版本 {match['version']} 和 {top}/backend/VERSION 的 {version} 不同")
    if top != PRODUCT:
        problems.append(f"zip 最上層的資料夾應該是 {PRODUCT}，實際是 {top}")
    return problems


def _exe_problems(zip_path: Path, top: str, version: str | None,
                  read_exe: Callable[[Path], ExeInfo | None]) -> list[str]:
    name = f"{top}/{PRODUCT}.exe"
    data = _read(zip_path, name)
    if not data:
        return []
    with tempfile.TemporaryDirectory() as folder:
        exe = Path(folder) / f"{PRODUCT}.exe"
        exe.write_bytes(data)
        return exe_problems(read_exe(exe), name, version)


def check(zip_path: Path, required: Sequence[str], backend: Sequence[str],
          read_exe: Callable[[Path], ExeInfo | None] | None = None) -> list[str]:
    entries = contents(zip_path)
    if not entries:
        return ["zip 是空的"]

    tops = sorted({name.split("/", 1)[0] for name in entries})
    loose = sorted(name for name, (is_dir, _) in entries.items() if "/" not in name and not is_dir)
    if len(tops) != 1 or loose:
        return [f"zip 的最上層應該剛好是一個資料夾，實際是：{'、'.join(tops)}"]
    top = tops[0]

    version_file = _read(zip_path, f"{top}/backend/VERSION")
    version = version_file.decode("utf-8-sig").strip() if version_file else None
    problems = _name_problems(zip_path, top, version)
    for rel in required:
        entry = entries.get(f"{top}/{rel}")
        if entry is None or entry[0]:
            problems.append(f"缺少必要的檔案：{top}/{rel}")
        elif entry[1] == 0:
            problems.append(f"必要的檔案是空的：{top}/{rel}")

    leaked = []
    for name in sorted(entries):
        if name == top:
            continue
        rel = name.split("/", 1)[1]
        reason = runtime_data(rel)
        if reason:
            leaked.append(f"不該打包：{name}（{reason}）")
        elif not _in_backend_whitelist(rel, backend):
            leaked.append(f"不該打包：{name}（不在後端白名單 $BackendPaths 裡）")
    problems += leaked[:MAX_LISTED]
    if len(leaked) > MAX_LISTED:
        problems.append(f"不該打包的還有 {len(leaked) - MAX_LISTED} 個，沒有列出")
    for name, data in sorted(_batch_files(zip_path).items()):
        problems += [f"批次檔 {name} {problem}" for problem in batch_file_problems(data)]
    if read_exe is not None:
        problems += _exe_problems(zip_path, top, version, read_exe)
    return problems


def plant(root: Path) -> list[Path]:
    created = []
    for rel in PLANTED:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as f:
                f.write(PLANTED_CONTENT)
        except FileExistsError:
            continue
        created.append(path)
    return created


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/portable_zip.py",
        description="免安裝版的 zip 檢查（CI 的 portable job 用）。")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plant", help="建置前在 backend/ 與 data/ 放進執行期資料（只新增，不覆寫）")
    check_parser = commands.add_parser("check", help="檢查 zip 的結構，以及沒有執行期資料")
    check_parser.add_argument("zip", type=Path, help="build_release.ps1 產生的 zip")
    args = parser.parse_args(argv)

    if args.command == "plant":
        created = plant(ROOT)
        print(f"放進 {len(created)} 個執行期資料的檔案（已經存在的 {len(PLANTED) - len(created)} 個沒動）：")
        for path in created:
            print(f"  {path.relative_to(ROOT).as_posix()}")
        return 0

    script = BUILD_SCRIPT.read_text(encoding="utf-8-sig")
    required = required_files(script)
    read_exe = EXE_READER
    problems = check(args.zip, required, backend_paths(script), read_exe)
    files = sorted((name, size) for name, (is_dir, size) in contents(args.zip).items() if not is_dir)
    print(f"{args.zip} 的內容（{len(files)} 個檔案，位元組）：")
    for name, size in files:
        print(f"  {size:>12}  {name}")
    if problems:
        print(f"{args.zip} 有 {len(problems)} 個問題：")
        for problem in problems:
            print(f"  {problem}")
        return 1
    print(f"{args.zip}：名稱是 {PRODUCT}，必要的 {len(required)} 個檔案都在，後端只有白名單裡的檔案，"
          "沒有執行期資料")
    if read_exe is None:
        print(f"不是 Windows：沒有檢查 {PRODUCT}.exe 的版本資訊與圖示（CI 的 portable job 在 Windows 上檢查）")
    else:
        print(f"{PRODUCT}.exe 的產品名稱、產品版本、檔案版本與圖示都對")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
