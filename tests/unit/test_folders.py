"""tools/folders.py：資料夾分類。git 的 pre-commit、pre-push 與 CI 照它擋不該上傳的檔案。

最要緊的性質：使用者的音檔、機密、資料庫與只留本機的資料夾，不管放在哪一層、哪一個 commit 加進來
（後來的 commit 刪掉也算），都擋得下；還沒分類的資料夾也擋。分類直接測 problem()；從 git 取檔案清單
的部分在暫存的 repo 裡測；pre-push 的 hook 在暫存的 repo 裡真的 push 一次。
"""
import io
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.upload_formats import UPLOAD_FORMATS
from tools import folders, portable_zip

ROOT = Path(__file__).resolve().parents[2]
ZERO = "0" * 40


# ── 分類 ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", [
    "backend/main.py",
    "backend/app/transcription/local/provider.py",
    "frontend/src/App.jsx",
    "frontend/public/icon.svg",
    "tests/fixtures/replace_all/cases.json",
    "tools/folders.py",
    "docs/adr/0001-transcription-is-the-core.md",
    "migrations/0001_init.sql",
    ".github/workflows/ci.yml",
    ".githooks/pre-push",
    ".claude/settings.json",
    "README.md",
    ".env.example",
    "backend/.env.example",
    "research/121-chinese-eval-material.md",
    "pr-assets/01-transcribe.png",
])
def test_files_in_upload_folders_pass(path):
    assert folders.problem(path) is None


@pytest.mark.parametrize("path, reason", [
    # 音檔與影片：放在哪一層都擋，副檔名不分大小寫
    ("tests/audio_input/會議錄音.m4a", "音檔或影片"),
    ("docs/demo.MP4", "音檔或影片"),
    ("backend/app/sample.wav", "音檔或影片"),
    ("pr-assets/screen.webm", "音檔或影片"),
    # 機密、資料庫、日誌與個人設定
    (".env", "環境變數檔"),
    ("backend/.env", "環境變數檔"),
    ("frontend/.env.local", "環境變數檔"),
    ("backend/app.db", "資料庫"),
    ("tests/app.sqlite3", "資料庫"),
    ("backend/app.log", "日誌"),
    (".claude/settings.local.json", "個人設定"),
    ("backend/.claude/settings.local.json", "個人設定"),
    # 只留本機的資料夾
    ("data/settings.json", "data/ 只留本機"),
    ("models/hf_cache/config.json", "models/ 只留本機"),
    ("build/Mimiji-ci-win64.zip", "build/ 只留本機"),
    ("lab/data/eval/gold.txt", "lab/ 只留本機"),
    ("tests/audio_input/notes.txt", "tests/audio_input/ 只留本機"),
    ("frontend/dist/index.html", "frontend/dist/ 只留本機"),
    (".claude/worktrees/x/README.md", ".claude/worktrees/ 只留本機"),
    # 在哪一層都只留本機的資料夾
    ("backend/temp_uploads/x.txt", "temp_uploads/ 只留本機"),
    ("backend/app/__pycache__/x.cpython-311.pyc", "__pycache__/ 只留本機"),
    ("frontend/node_modules/react/index.js", "node_modules/ 只留本機"),
    ("backend/.venv/pyvenv.cfg", ".venv/ 只留本機"),
    # 還沒分類
    ("scripts/run.py", "scripts/ 還沒分類"),
    ("Backend/main.py", "Backend/ 還沒分類"),  # 大小寫不同就是另一個資料夾
    ("notes.txt", "根目錄的檔案，還沒分類"),
    ("01-transcribe.png", "根目錄的檔案，還沒分類"),  # PR 的截圖放在 pr-assets/ 底下
])
def test_local_and_unclassified_files_are_blocked(path, reason):
    assert reason in (folders.problem(path) or "")


def test_every_classified_entry_is_where_the_table_says():
    assert all(f.endswith("/") and f.count("/") == 1 for f in folders.UPLOAD_FOLDERS)
    assert all("/" not in name for name in folders.UPLOAD_ROOT_FILES)
    assert all(f.endswith("/") for f in folders.LOCAL_FOLDERS)
    assert not set(folders.LOCAL_FOLDERS) & set(folders.UPLOAD_FOLDERS)
    assert [f for f in folders.UPLOAD_FOLDERS if folders.problem(f"{f}x.py")] == []
    assert [name for name in folders.UPLOAD_ROOT_FILES if folders.problem(name)] == []


def test_every_format_the_app_accepts_is_blocked():
    # 轉錄頁收的音檔與影片（backend/app/core/upload_formats.py）就是使用者的錄音
    missing = [f.extension for f in UPLOAD_FORMATS if f.extension not in folders.MEDIA_SUFFIXES]
    assert missing == [], f"tools/folders.py 的 MEDIA_SUFFIXES 少了轉錄頁收的格式：{missing}"


def test_runtime_data_kept_out_of_the_portable_build_is_blocked_too():
    # 免安裝版不能打包的執行期資料（tools/portable_zip.py），一樣不能上傳
    assert set(portable_zip.RUNTIME_DIRS) <= set(folders.LOCAL_DIR_NAMES)
    assert set(portable_zip.DEV_DIRS) <= set(folders.LOCAL_DIR_NAMES)
    assert set(portable_zip.SQLITE_SUFFIXES) <= set(folders.DATABASE_SUFFIXES)
    assert [p for p in portable_zip.PLANTED if folders.problem(p) is None] == []


# ── 從 git 取檔案清單 ────────────────────────────────────────────────────────


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
         *args],
        cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def _commit(repo: Path, files: dict[str, str] | None = None, *, remove: tuple[str, ...] = ()) -> str:
    """加進或改寫 files、刪掉 remove 之後 commit，回傳 commit 的 SHA。"""
    files = files or {}
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    if files:
        _git(repo, "add", "-f", "--", *files)
    if remove:
        _git(repo, "rm", "-q", "--", *remove)
    _git(repo, "commit", "-q", "-m", "c")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """暫存的 repo，folders 的 ROOT 指向它；main 的第一個 commit 已經推過（在 origin/main）。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, {"README.md": "x"})
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setattr(folders, "ROOT", repo)
    return repo


def _push(*lines: str) -> int:
    """照 git 給 pre-push 的格式（每行本機 ref、本機 SHA、遠端 ref、遠端 SHA）呼叫 push。"""
    return folders.main(["push"], stdin=io.StringIO("".join(f"{line}\n" for line in lines)))


def _new_branch(sha: str) -> str:
    return f"refs/heads/topic {sha} refs/heads/topic {ZERO}"


class TestIndex:
    def test_blocks_a_staged_local_file(self, repo, capsys):
        (repo / "data").mkdir()
        (repo / "data" / "app.db").write_text("x", encoding="utf-8")
        _git(repo, "add", "-f", "data/app.db")
        assert folders.main([]) == 1
        out = capsys.readouterr().out
        assert "data/app.db：資料庫" in out
        assert "git rm --cached" in out

    def test_checks_files_already_in_the_repo_too(self, repo, capsys):
        # 下一個 commit 的全部檔案都要可以上傳，例如比資料夾分類早加進來、還沒分類的資料夾
        _commit(repo, {"scripts/run.py": "x"})
        assert folders.main([]) == 1
        out = capsys.readouterr().out
        assert "scripts/ 還沒分類" in out
        assert "UPLOAD_FOLDERS" in out  # 還沒分類時才附上分類的方法

    def test_passes_when_everything_is_classified(self, repo, capsys):
        (repo / "backend").mkdir()
        (repo / "backend" / "main.py").write_text("x", encoding="utf-8")
        _git(repo, "add", "backend/main.py")
        assert folders.main([]) == 0
        assert "2 個檔案都可以上傳" in capsys.readouterr().out

    def test_lists_at_most_max_listed_files(self, repo, capsys):
        _commit(repo, {f"frontend/node_modules/m{i}.js": "x" for i in range(folders.MAX_LISTED + 5)})
        assert folders.main([]) == 1
        assert "還有 5 個" in capsys.readouterr().out


class TestPush:
    def test_blocks_a_file_that_a_later_commit_deleted(self, repo, capsys):
        added = _commit(repo, {"data/app.db": "x"})
        head = _commit(repo, remove=("data/app.db",))
        assert _push(_new_branch(head)) == 1
        out = capsys.readouterr().out
        assert "data/app.db：資料庫" in out
        assert _git(repo, "rev-parse", "--short", added) in out
        assert "push 已經取消" in out

    def test_passes_clean_commits(self, repo):
        head = _commit(repo, {"backend/main.py": "x", "docs/x.md": "y"})
        assert _push(_new_branch(head)) == 0

    def test_checks_an_existing_branch_the_same_way(self, repo):
        base = _git(repo, "rev-parse", "HEAD")
        head = _commit(repo, {"tests/audio_input/rec.m4a": "x"})
        assert _push(f"refs/heads/main {head} refs/heads/main {base}") == 1

    def test_skips_commits_a_remote_already_has(self, repo):
        # 推過的 commit 不再檢查，例如資料夾分類上線前就在 main 上的歷史
        old = _commit(repo, {"lab/notes.md": "x"})
        _git(repo, "update-ref", "refs/remotes/origin/old", old)
        head = _commit(repo, {"backend/main.py": "x"})
        assert _push(_new_branch(head)) == 0

    def test_checks_files_added_while_resolving_a_merge(self, repo, capsys):
        _git(repo, "checkout", "-q", "-b", "side")
        _commit(repo, {"backend/a.py": "a"})
        _git(repo, "checkout", "-q", "main")
        _commit(repo, {"backend/b.py": "b"})
        _git(repo, "merge", "-q", "--no-commit", "--no-ff", "side")
        _commit(repo, {"data/app.db": "x"})
        assert _push(_new_branch(_git(repo, "rev-parse", "HEAD"))) == 1
        assert "data/app.db" in capsys.readouterr().out

    def test_deleting_a_remote_branch_uploads_nothing(self, repo):
        head = _git(repo, "rev-parse", "HEAD")
        assert _push(f"(delete) {ZERO} refs/heads/topic {head}") == 0

    def test_input_it_cannot_read_blocks_the_push(self, repo, capsys):
        assert _push("refs/heads/topic") == 1
        assert "看不懂" in capsys.readouterr().out


class TestCommits:
    def test_checks_every_commit_of_the_pr(self, repo, capsys):
        base = _git(repo, "rev-parse", "HEAD")
        _commit(repo, {"tests/audio_input/rec.m4a": "x"})
        head = _commit(repo, remove=("tests/audio_input/rec.m4a",))
        assert folders.main(["commits", base, head]) == 1
        out = capsys.readouterr().out
        assert "tests/audio_input/rec.m4a" in out
        assert "撤銷" in out  # 已經推上 GitHub：機密要換新的

    def test_passes_when_every_commit_is_clean(self, repo):
        base = _git(repo, "rev-parse", "HEAD")
        head = _commit(repo, {"backend/x.py": "x"})
        assert folders.main(["commits", base, head]) == 0

    def test_unknown_revision_blocks(self, repo, capsys):
        assert folders.main(["commits", "no-such-base", "HEAD"]) == 1
        assert "git 失敗" in capsys.readouterr().out


def test_unknown_command_is_a_usage_error():
    assert folders.main(["bogus"]) == 2


# ── git 的 hook ─────────────────────────────────────────────────────────────


def test_every_hook_is_executable_in_git():
    # Linux 與 macOS 上，git 不執行沒有執行權限的 hook，只印一行提示就放行
    listed = subprocess.run(["git", "ls-files", "-s", "--", ".githooks"], cwd=ROOT, check=True,
                            capture_output=True, text=True, encoding="utf-8").stdout
    modes = {line.split("\t")[1]: line.split()[0] for line in listed.splitlines()}
    assert ".githooks/pre-push" in modes
    assert {path for path, mode in modes.items() if mode != "100755"} == set()


def _git_push(work: Path) -> tuple[int, str]:
    """git push origin main 的結束碼與輸出。hook 的輸出用系統碼頁寫，不一定是 UTF-8。"""
    pushed = subprocess.run(["git", "push", "origin", "main"], cwd=work, capture_output=True)
    return pushed.returncode, (pushed.stdout + pushed.stderr).decode("utf-8", errors="replace")


def test_pre_push_hook_stops_the_push(tmp_path):
    """真的 push 一次：hook 接上 tools/folders.py，擋下時遠端收不到任何東西。"""
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", str(remote))
    _git(tmp_path, "init", "-q", "-b", "main", str(work))
    for name in (".githooks/pre-push", "tools/folders.py"):
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, work / name)
    (work / ".githooks" / "pre-push").chmod(0o755)  # 沒有執行權限的 hook，Linux 上的 git 不執行
    # hook 用 backend/.venv 裡的直譯器：放一個轉給跑測試的直譯器的 sh 腳本
    python = work / "backend" / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n',
                      encoding="utf-8", newline="\n")
    python.chmod(0o755)
    _git(work, "config", "core.hooksPath", ".githooks")
    _git(work, "remote", "add", "origin", str(remote))
    first = _commit(work, {"README.md": "x"})
    code, output = _git_push(work)
    assert code == 0, output

    _commit(work, {"data/app.db": "x"})
    code, output = _git_push(work)
    assert code != 0, output
    assert "data/app.db" in output
    assert _git(remote, "rev-parse", "main") == first
