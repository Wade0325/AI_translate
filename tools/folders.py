from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

ROOT = Path(__file__).resolve().parent.parent

UPLOAD_FOLDERS = (
    "backend/", "frontend/", "tests/", "tools/", "docs/", "migrations/",
    ".github/", ".githooks/", ".basedpyright/", ".claude/", ".vscode/",
    "research/", "pr-assets/",
)

UPLOAD_ROOT_FILES = (
    ".env.example", ".gitattributes", ".gitignore", ".worktreeinclude",
    "CLAUDE.md", "CODING_STANDARDS.md", "GLOSSARY.md", "LICENSE", "NOTICE", "README.md",
    "build_release.ps1", "dc.bat", "dc.ps1", "docker-compose.yml", "local_worker.bat",
    "pyrightconfig.json", "pytest.ini", "ruff.toml",
)

LOCAL_FOLDERS = {
    "data/": "免安裝模式的資料目錄（資料庫、設定、保留音檔與日誌）",
    "models/": "模型權重",
    "build/": "免安裝版的建置產物與下載快取",
    "lab/": "研究區的舊位置：研究區放在 repo 外，見 CLAUDE.md",
    "tests/audio_input/": "測試 pipeline 的音檔",
    "tests/audio_output/": "測試 pipeline 的輸出",
    "frontend/dist/": "前端的建置產物",
    "frontend/test-results/": "瀏覽器測試失敗時留下的結果",
    ".claude/worktrees/": "Claude Code 的 worktree",
}

LOCAL_DIR_NAMES = {
    "temp_uploads": "上傳暫存（使用者的音檔）",
    "vad_artifacts": "去靜音的除錯產物（使用者的音檔）",
    "audio_store": "保留音檔",
    "persistent_uploads": "舊版的保留音檔",
    ".venv": "虛擬環境",
    "venv": "虛擬環境",
    "node_modules": "前端的依賴",
    "__pycache__": "Python 的快取",
    ".pytest_cache": "pytest 的快取",
    ".ruff_cache": "ruff 的快取",
    ".cache": "下載快取（可能有模型權重）",
}

MEDIA_SUFFIXES = frozenset({
    ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".oga", ".opus", ".aac", ".wma", ".aif", ".aiff", ".amr", ".awb",
    ".3ga", ".qta", ".mka", ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".3gp", ".3gpp", ".mpg",
    ".mpeg", ".flv",
})

DATABASE_SUFFIXES = (".db", ".db-journal", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")

UNCLASSIFIED = "還沒分類"


def local_file(path: str) -> str | None:
    parts = path.split("/")
    name = parts[-1]
    lower = name.lower()
    if os.path.splitext(lower)[1] in MEDIA_SUFFIXES:
        return "音檔或影片（可能是使用者的私人錄音）"
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return "環境變數檔（可能有 API 金鑰）"
    if lower.endswith(DATABASE_SUFFIXES):
        return "資料庫（使用者的轉錄結果與設定）"
    if lower.endswith(".log"):
        return "日誌"
    if parts[-2:] == [".claude", "settings.local.json"]:
        return "Claude Code 的個人設定"
    return None


def problem(path: str) -> str | None:
    reason = local_file(path)
    if reason:
        return reason
    parts = path.split("/")
    for name in parts[:-1]:
        if name in LOCAL_DIR_NAMES:
            return f"{name}/ 只留本機：{LOCAL_DIR_NAMES[name]}"
    for folder, why in LOCAL_FOLDERS.items():
        if path.startswith(folder):
            return f"{folder} 只留本機：{why}"
    if len(parts) == 1:
        return None if path in UPLOAD_ROOT_FILES else f"根目錄的檔案，{UNCLASSIFIED}"
    folder = f"{parts[0]}/"
    return None if folder in UPLOAD_FOLDERS else f"{folder} {UNCLASSIFIED}"


def _git(*args: str) -> str:
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout
    return out.decode("utf-8", errors="replace")


def _split(out: str) -> list[str]:
    return list(dict.fromkeys(p for p in out.split("\0") if p))


def index_paths() -> list[str]:
    return _split(_git("ls-files", "-z"))


def changed_paths(revs: Sequence[str]) -> list[str]:
    return _split(_git("log", "--format=", "--name-only", "-z", "-m", "--no-renames",
                       "--diff-filter=ACMRT", "--no-show-signature", *revs))


def commits_touching(path: str, revs: Sequence[str]) -> list[str]:
    out = _git("--literal-pathspecs", "log", "--format=%h", "-m", "--no-renames",
               "--diff-filter=ACMRT", "--no-show-signature", *revs, "--", path)
    return list(dict.fromkeys(out.split()))


def pushed_revs(refs: str) -> list[str]:
    revs = []
    for line in refs.splitlines():
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 4:
            raise ValueError(f"看不懂 git 給 pre-push 的這一行：{line!r}")
        if set(fields[1]) != {"0"}:
            revs.append(fields[1])
    return revs


MAX_LISTED = 30

_INDEX_REMEDY = "只留本機的檔案移出暫存區：git rm --cached -- <檔案>（檔案留在本機），並加進 .gitignore。"

_PUSH_REMEDY = """這次 push 已經取消，什麼都還沒上傳。這些 commit 還沒推上去：改寫它們、拿掉這些檔案之後再 push。
檔案在後來的 commit 刪掉了也一樣要改寫：推上去的是每一個 commit。"""

_PR_REMEDY = """PR 的每一個 commit 都是公開的，合併之後也看得到：改寫這個分支的 commit，拿掉這些檔案之後再推。
這些檔案已經在 GitHub 上了：裡面有 API 金鑰之類的機密時，立刻撤銷、換新的。"""

_CLASSIFY_HINT = """還沒分類的資料夾或根目錄的檔案要上傳的話，先加進 tools/folders.py 的 UPLOAD_FOLDERS 或 UPLOAD_ROOT_FILES
（單向門，見 docs/agents/merging.md）。"""


def _report(paths: Sequence[str], where: str, remedy: str,
            revs: Sequence[str] | None = None) -> int:
    blocked = [(path, reason) for path in paths if (reason := problem(path))]
    if not blocked:
        print(f"資料夾分類：{len(paths)} 個檔案都可以上傳")
        return 0
    print(f"資料夾分類（tools/folders.py）：{where}裡有 {len(blocked)} 個檔案不能上傳")
    for path, reason in blocked[:MAX_LISTED]:
        print(f"  {path}：{reason}")
        if revs is not None:
            print(f"      新增或改過它的 commit：{'、'.join(commits_touching(path, revs))}")
    if len(blocked) > MAX_LISTED:
        print(f"  ……還有 {len(blocked) - MAX_LISTED} 個")
    print(remedy)
    if any(UNCLASSIFIED in reason for _, reason in blocked):
        print(_CLASSIFY_HINT)
    return 1


def main(argv: Sequence[str] | None = None, stdin: TextIO | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if not args:
            return _report(index_paths(), "暫存區（下一個 commit）", _INDEX_REMEDY)
        if args == ["push"]:
            revs = pushed_revs((stdin or sys.stdin).read())
            if not revs:
                return 0
            selection = [*revs, "--not", "--remotes"]
            return _report(changed_paths(selection), "要推的 commit ",
                           _PUSH_REMEDY, selection)
        if args[0] == "commits" and len(args) == 3:
            selection = [f"{args[1]}..{args[2]}"]
            return _report(changed_paths(selection), "這個 PR 的 commit ",
                           _PR_REMEDY, selection)
    except subprocess.CalledProcessError as e:
        stderr = (e.stderr or b"").decode("utf-8", errors="replace").strip()
        print(f"資料夾分類：git 失敗，當作不能上傳：{' '.join(map(str, e.cmd))}\n{stderr}")
        return 1
    except ValueError as e:
        print(f"資料夾分類：{e}，當作不能上傳")
        return 1
    print("用法：python tools/folders.py [push | commits <base> <head>]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
