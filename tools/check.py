"""CI 的 job 照名稱挑項目（.github/workflows/ci.yml）：加了新項目，也要把名稱加進對應的 job，不然 CI 不會跑它。"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ESLINT_JS = Path("node_modules") / "eslint" / "bin" / "eslint.js"
TSC_JS = Path("node_modules") / "typescript" / "bin" / "tsc"
VITEST_JS = Path("node_modules") / "vitest" / "vitest.mjs"
PLAYWRIGHT_JS = Path("node_modules") / "@playwright" / "test" / "cli.js"

PYTHON_DIRS = ("backend/", "tests/", "tools/", ".basedpyright/")
PYTHON_FILES = ("pytest.ini", "ruff.toml", "pyrightconfig.json")


@dataclass(frozen=True)
class Check:
    name: str
    cmd: tuple[str, ...]
    cwd: Path
    missing: Callable[[], str | None] = lambda: None
    runs_for: Callable[[str], bool] = lambda path: True
    pre_commit: bool = False


def _python_related(path: str) -> bool:
    return path.endswith(".py") or path.startswith(PYTHON_DIRS) or path in PYTHON_FILES


def _frontend_related(path: str) -> bool:
    return path.startswith("frontend/") and not path.startswith("frontend/dist/")


def _ratchet_related(path: str) -> bool:
    return path.startswith(("frontend/src/", ".basedpyright/"))


def _python_module_missing(module: str) -> Callable[[], str | None]:
    def missing() -> str | None:
        if importlib.util.find_spec(module) is not None:
            return None
        return (f"{sys.executable} 沒有安裝 {module}：先執行 "
                f"`{sys.executable} -m pip install -r backend/requirements-dev.txt`，"
                "或改用 backend/.venv 裡的 python 執行 tools/check.py")
    return missing


def _frontend_tool_missing(frontend: Path, entry: Path) -> Callable[[], str | None]:
    def missing() -> str | None:
        problems = []
        if shutil.which("node") is None:
            problems.append("找不到 node：先安裝 frontend/.nvmrc 指定的 Node 版本"
                            "（Windows：winget install OpenJS.NodeJS.LTS），再重開終端機或"
                            " Claude Code，讓 PATH 生效")
        if not (frontend / entry).is_file():
            problems.append(f"{frontend / entry} 不存在（這個 checkout 還沒裝前端依賴）："
                            f'照 package-lock.json 安裝：npm ci --prefix "{frontend}"')
        return "\n".join(problems) or None
    return missing


def checks(root: Path = ROOT) -> tuple[Check, ...]:
    frontend = root / "frontend"
    python = sys.executable
    return (
        Check("folders", (python, str(root / "tools" / "folders.py")), root, pre_commit=True),
        Check("ruff", (python, "-m", "ruff", "check", "."), root,
              _python_module_missing("ruff"), _python_related, pre_commit=True),
        Check("basedpyright", (python, str(root / "tools" / "typecheck_py.py")), root,
              _python_module_missing("basedpyright"), _python_related, pre_commit=True),
        Check("pytest", (python, "-m", "pytest", "tests/", "-q"), root,
              _python_module_missing("pytest"), _python_related),
        # 直接用 node 跑 eslint 與 tsc 的入口，避開 Windows 上 npx.cmd／npm.cmd 得經過 shell 的問題
        Check("eslint", ("node", str(ESLINT_JS), ".", "--quiet"), frontend,
              _frontend_tool_missing(frontend, ESLINT_JS), _frontend_related, pre_commit=True),
        Check("tsc", ("node", str(TSC_JS), "--noEmit", "-p", "tsconfig.json"), frontend,
              _frontend_tool_missing(frontend, TSC_JS), _frontend_related, pre_commit=True),
        Check("vitest", ("node", str(VITEST_JS), "run"), frontend,
              _frontend_tool_missing(frontend, VITEST_JS), _frontend_related),
        Check("playwright", ("node", str(PLAYWRIGHT_JS), "test"), frontend,
              _frontend_tool_missing(frontend, PLAYWRIGHT_JS), _frontend_related),
        Check("ratchet", (python, str(root / "tools" / "ratchet.py")), root,
              runs_for=_ratchet_related, pre_commit=True),
    )


CHECKS: tuple[Check, ...] = checks()


def _staged_paths() -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"],
        cwd=ROOT, capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def _run(check: Check) -> str | None:
    print(f"\n==> {check.name}: {' '.join(check.cmd)}", flush=True)
    remedy = check.missing()
    if remedy:
        print(remedy, flush=True)
        return f"無法執行：{remedy}"
    try:
        returncode = subprocess.run(check.cmd, cwd=check.cwd).returncode
    except OSError as e:
        print(f"無法執行：{e}", flush=True)
        return f"無法執行：{e}"
    return None if returncode == 0 else f"失敗（結束碼 {returncode}）"


def main(argv: Sequence[str] | None = None) -> int:
    names = [c.name for c in CHECKS]
    parser = argparse.ArgumentParser(
        prog="tools/check.py",
        description="依序執行 repo 的檢查（" + " → ".join(names) + "）。")
    parser.add_argument("checks", nargs="*", metavar="CHECK",
                        help="只跑這些項目（" + "、".join(names) + "）；不給就全部跑")
    parser.add_argument("--list", action="store_true", help="列出所有項目後結束")
    parser.add_argument("--staged", action="store_true",
                        help="只跑標了 pre_commit、和暫存區的檔案有關的項目（git 的 pre-commit 用）")
    args = parser.parse_args(argv)

    if args.list:
        print("\n".join(names))
        return 0
    unknown = [n for n in args.checks if n not in names]
    if unknown:
        parser.error(f"沒有這個檢查：{'、'.join(unknown)}（可用：{'、'.join(names)}）")

    selected = [c for c in CHECKS if not args.checks or c.name in args.checks]
    if args.staged:
        paths = _staged_paths()
        selected = [c for c in selected
                    if c.pre_commit and any(c.runs_for(p) for p in paths)]
        if not selected:
            print("暫存區沒有要在 commit 前檢查的檔案")
            return 0
    results = [(c.name, _run(c)) for c in selected]

    print("\n結果：")
    width = max(len(name) for name, _ in results)
    for name, failure in results:
        print(f"  {name:<{width}}  {failure or '通過'}")
    return 1 if any(failure for _, failure in results) else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
