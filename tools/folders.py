"""資料夾分類：repo 裡哪些資料夾的檔案可以上傳到 GitHub，哪些只留在本機。

repo 是公開的，推上任何分支就公開了。上傳的檔案都要放在分類成可以上傳的資料夾（UPLOAD_FOLDERS），
或是根目錄列出的檔案（UPLOAD_ROOT_FILES）；下列的一律擋下：

- 只留本機的資料夾（LOCAL_FOLDERS），例如免安裝模式的資料目錄 data/；
- 不分資料夾都只留本機的：執行期資料夾與開發環境的殘留（LOCAL_DIR_NAMES），以及音檔、影片、
  環境變數檔、資料庫與日誌（local_file()）；
- 還沒分類的資料夾與根目錄的檔案：新的資料夾先在這裡分類，才能上傳。

同一份分類在三個地方擋：

- git 的 pre-commit：tools/check.py 的 folders 項目檢查下一個 commit 的全部檔案（暫存區）。
- git 的 pre-push（.githooks/pre-push）：檢查這次要推、遠端追蹤分支還沒有的每一個 commit 新增或改過的
  檔案。後來的 commit 刪掉的也算：推上去的是每一個 commit，不只最後一個。
- CI 的 folders job：checkout 的全部檔案，PR 另外檢查每一個 commit。CI 擋得住合併，擋不住已經推上
  GitHub 的檔案，所以 push 之前就要擋。

用法（在哪個目錄執行都可以，一律以 repo 根目錄為基準）：

    python tools/folders.py                       # 暫存區的全部檔案（tools/check.py folders）
    python tools/folders.py push                  # git 的 pre-push 用：從 stdin 讀 git 給的 ref
    python tools/folders.py commits <base> <head>  # CI 用：base..head 的每一個 commit

改分類屬於單向門（docs/agents/merging.md）。只用標準函式庫：pre-push 與 CI 不必安裝依賴。
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

ROOT = Path(__file__).resolve().parent.parent

# ── 資料夾分類 ──────────────────────────────────────────────────────────────

# 可以上傳的資料夾：底下的檔案都可以 commit、push，LOCAL_FOLDERS、LOCAL_DIR_NAMES 與 local_file() 擋的除外
UPLOAD_FOLDERS = (
    "backend/", "frontend/", "tests/", "tools/", "docs/", "migrations/",
    ".github/", ".githooks/", ".basedpyright/", ".claude/", ".vscode/",
    # 只推、不合併的分支：wayfinder 的研究筆記（research/<名稱> 分支，見 CLAUDE.md），
    # 以及 PR 內文引用的截圖（pr-assets/<名稱> 分支）
    "research/", "pr-assets/",
)

# 根目錄可以上傳的檔案
UPLOAD_ROOT_FILES = (
    ".env.example", ".gitattributes", ".gitignore", ".worktreeinclude",
    "CLAUDE.md", "CODING_STANDARDS.md", "GLOSSARY.md", "LICENSE", "NOTICE", "README.md",
    "build_release.ps1", "dc.bat", "dc.ps1", "docker-compose.yml", "local_worker.bat",
    "pyrightconfig.json", "pytest.ini", "ruff.toml",
)

# 只留本機的資料夾，從 repo 根目錄算 → 原因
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

# 只留本機的資料夾名稱，在哪一層都算 → 原因
LOCAL_DIR_NAMES = {
    # 執行期資料夾：名稱和 backend/app/core/config.py 一致，persistent_uploads 是舊版的名稱。Docker 模式與
    # 從原始碼執行時寫在 backend/ 底下，免安裝模式寫在 data/ 底下
    "temp_uploads": "上傳暫存（使用者的音檔）",
    "vad_artifacts": "去靜音的除錯產物（使用者的音檔）",
    "audio_store": "保留音檔",
    "persistent_uploads": "舊版的保留音檔",
    # 開發環境的殘留
    ".venv": "虛擬環境",
    "venv": "虛擬環境",
    "node_modules": "前端的依賴",
    "__pycache__": "Python 的快取",
    ".pytest_cache": "pytest 的快取",
    ".ruff_cache": "ruff 的快取",
    ".cache": "下載快取（可能有模型權重）",
}

# 音檔與影片的副檔名（小寫）：轉錄頁收的格式（backend/app/core/upload_formats.py）都在裡面。
# 不列 .ts 與 .mts：那是 TypeScript 的副檔名
MEDIA_SUFFIXES = frozenset({
    ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".oga", ".opus", ".aac", ".wma", ".aif", ".aiff", ".amr",
    ".mka", ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".3gp", ".mpg", ".mpeg", ".flv",
})

# SQLite 的資料庫與它旁邊的暫存檔
DATABASE_SUFFIXES = (".db", ".db-journal", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")

# 還沒分類的資料夾與根目錄的檔案，problem() 回傳的原因裡有這幾個字
UNCLASSIFIED = "還沒分類"


def local_file(path: str) -> str | None:
    """不分資料夾都只留本機的檔案（從 repo 根目錄算、用 /）：回傳原因；不是的話回傳 None。"""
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
    """一個檔案（從 repo 根目錄算、用 /）不能上傳時回傳原因；可以上傳時回傳 None。"""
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


# ── 從 git 取檔案清單 ────────────────────────────────────────────────────────


def _git(*args: str) -> str:
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout
    return out.decode("utf-8", errors="replace")


def _split(out: str) -> list[str]:
    """``-z`` 的輸出 → 不重複的路徑，照第一次出現的順序。"""
    return list(dict.fromkeys(p for p in out.split("\0") if p))


def index_paths() -> list[str]:
    """暫存區的全部檔案：下一個 commit 會有的檔案。"""
    return _split(_git("ls-files", "-z"))


def changed_paths(revs: Sequence[str]) -> list[str]:
    """revs 選到的每一個 commit 新增或改過的檔案。合併的 commit 和每一個 parent 各比一次，
    所以解衝突時才加進來的檔案也算。"""
    return _split(_git("log", "--format=", "--name-only", "-z", "-m", "--no-renames",
                       "--diff-filter=ACMRT", "--no-show-signature", *revs))


def commits_touching(path: str, revs: Sequence[str]) -> list[str]:
    """revs 選到的 commit 裡，新增或改過這個檔案的那些（短 SHA，新的在前）。"""
    out = _git("--literal-pathspecs", "log", "--format=%h", "-m", "--no-renames",
               "--diff-filter=ACMRT", "--no-show-signature", *revs, "--", path)
    return list(dict.fromkeys(out.split()))


def pushed_revs(refs: str) -> list[str]:
    """pre-push 從 stdin 收到的 ref（每行「本機 ref、本機 SHA、遠端 ref、遠端 SHA」）裡要上傳的 commit。

    刪除遠端 ref 的那一行本機 SHA 全是 0，不上傳任何檔案。
    """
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


# ── 回報 ──────────────────────────────────────────────────────────────────

# 一次最多列出幾個不能上傳的檔案：整個 node_modules 加進來時有上萬個
MAX_LISTED = 30

_INDEX_REMEDY = "只留本機的檔案移出暫存區：git rm --cached -- <檔案>（檔案留在本機），並加進 .gitignore。"

_PUSH_REMEDY = """這次 push 已經取消，什麼都還沒上傳。這些 commit 還沒推上去：改寫它們、拿掉這些檔案之後再 push。
檔案在後來的 commit 刪掉了也一樣要改寫：推上去的是每一個 commit。"""

_PR_REMEDY = """合併之後，這些檔案會留在 main 的歷史裡：改寫這個分支的 commit，拿掉它們之後再推。
這些檔案已經在 GitHub 上了：裡面有 API 金鑰之類的機密時，立刻撤銷、換新的。"""

_CLASSIFY_HINT = """還沒分類的資料夾或根目錄的檔案要上傳的話，先加進 tools/folders.py 的 UPLOAD_FOLDERS 或 UPLOAD_ROOT_FILES
（單向門，見 docs/agents/merging.md）。"""


def _report(paths: Sequence[str], where: str, remedy: str,
            revs: Sequence[str] | None = None) -> int:
    """擋下不能上傳的檔案：有的話印出每一個與原因，回傳 1；都可以上傳時回傳 0。

    給了 revs 時，另外列出 revs 選到的 commit 裡新增或改過那個檔案的是哪幾個。
    """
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
            # 遠端追蹤分支已經有的 commit 推過了，不再檢查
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
    # 輸出到管線時用的是系統碼頁；印不出的字元改用跳脫，不讓腳本自己因為編碼而失敗
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
