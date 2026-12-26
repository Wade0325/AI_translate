from __future__ import annotations

import argparse
import itertools
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BASE = "0.2"

FIRST_NUMBER = 315

# exe 的版本資訊每一段最大 65534
MAX_PART = 65534

_NUMBER = r"(0|[1-9][0-9]*)"
TAG = re.compile(rf"v{_NUMBER}\.{_NUMBER}\.{_NUMBER}\.{_NUMBER}")

RULESET_REJECTED = "Reference update failed"
RULESET_HINT = ("。常見的原因是 repo 的「v* tag」規則還限制建立：GitHub Actions 加不進可略過名單，要在 Settings → "
                "Rules → Rulesets 取消勾選 Restrict creations（保留更新與刪除的限制，ADR 0012），再重新執行")

FORBIDDEN = "Resource not accessible by integration"
FORBIDDEN_HINT = ("。常見的原因是這個 commit 的 .github/workflows 和 main 最新的 commit 不同（之後又合併了改 workflow 的 PR）："
                  "GitHub 不讓 Actions 的內建權杖在這種 commit 上建 tag")
WORKFLOWS = ".github/workflows"

TAGGER_NAME = "github-actions[bot]"
TAGGER_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"


@dataclass(frozen=True, order=True)
class Version:
    major: int
    minor: int
    package: int
    number: int

    @classmethod
    def parse(cls, text: str) -> Version | None:
        match = TAG.fullmatch(text)
        return None if match is None else cls(*(int(part) for part in match.groups()))

    @property
    def base(self) -> tuple[int, int]:
        return (self.major, self.minor)

    def __str__(self) -> str:
        return f"v{self.major}.{self.minor}.{self.package}.{self.number}"


@dataclass(frozen=True)
class Tag:
    name: str
    version: Version
    commit: str
    annotated: bool


def parse_base(text: str) -> tuple[int, int]:
    match = re.fullmatch(rf"{_NUMBER}\.{_NUMBER}", text)
    if match is None:
        raise ValueError(f"BASE「{text}」不是 A.B 的寫法，例如 0.2")
    return int(match[1]), int(match[2])


def _checked(version: Version) -> Version:
    too_large = [part for part in (version.major, version.minor, version.package, version.number) if part > MAX_PART]
    if too_large:
        raise ValueError(f"版本號 {version} 裡的 {too_large[0]} 超過 {MAX_PART}，exe 的版本資訊放不下")
    return version


Git = Callable[..., str]


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                            check=False)
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args)} 失敗：{result.stderr.strip()}")
    return result.stdout


def first_parents(head: str, run: Git = git) -> list[str]:
    return run("rev-list", "--first-parent", head).split()


def read_tags(run: Git = git) -> list[Tag]:
    out = run("for-each-ref", "--format=%(refname:strip=2)%09%(objecttype)%09%(objectname)%09"
              "%(*objecttype)%09%(*objectname)", "refs/tags")
    tags = []
    for line in out.splitlines():
        name, kind, target, peeled_kind, peeled = line.split("\t")
        version = Version.parse(name)
        if version is None:
            continue
        if kind == "commit":
            tags.append(Tag(name, version, target, annotated=False))
        elif kind == "tag" and peeled_kind == "commit":
            tags.append(Tag(name, version, peeled, annotated=True))
    return tags


def workflow_changes(commit: str, head: str, run: Git = git) -> list[str]:
    return run("diff-tree", "-r", "--name-only", commit, head, "--", WORKFLOWS).splitlines()


def check_base(base: tuple[int, int], tags: Iterable[Tag]) -> None:
    newest = max((tag.version.base for tag in tags), default=None)
    if newest is not None and base < newest:
        raise ValueError(f"BASE 是 {base[0]}.{base[1]}，比已經有的 tag 的 {newest[0]}.{newest[1]} 小：版本號不能倒退")


def commit_version(base: tuple[int, int], number: int, tags: Iterable[Tag]) -> Version:
    packages = [tag.version.package for tag in tags
                if tag.annotated and tag.version.base == base and tag.version.number < number]
    return _checked(Version(*base, max(packages, default=0), number))


def plan_commit_tags(chain: Sequence[str], tags: Sequence[Tag], base: tuple[int, int],
                     first: int = FIRST_NUMBER) -> list[tuple[str, Version]]:
    check_base(base, tags)
    numbers = {commit: len(chain) - index for index, commit in enumerate(chain)}
    tagged = {tag.commit for tag in tags if not tag.annotated and numbers.get(tag.commit) == tag.version.number}
    missing = list(itertools.takewhile(lambda commit: commit not in tagged and numbers[commit] >= first, chain))
    by_name = {tag.name: tag for tag in tags}
    plan = []
    for commit in reversed(missing):
        version = commit_version(base, numbers[commit], tags)
        clash = by_name.get(str(version))
        if clash is not None:
            raise ValueError(f"要給 main 的第 {numbers[commit]} 個 commit（{commit}）打 {version}，"
                             f"但這個 tag 已經存在，指向 {clash.commit}")
        plan.append((commit, version))
    return plan


def plan_package(chain: Sequence[str], tags: Sequence[Tag], base: tuple[int, int],
                 released: Iterable[str] = ()) -> tuple[Version, bool]:
    check_base(base, tags)
    if not chain:
        raise ValueError("找不到要包版的 commit")
    head = chain[0]
    mine = sorted((tag for tag in tags if tag.annotated and tag.commit == head and tag.version.base == base),
                  key=lambda tag: tag.version)
    if mine:
        latest = mine[-1]
        if latest.name in set(released):
            raise ValueError(f"這個 commit 已經包過版：{latest.name} 已經有 Release。要再包版，先合併新的改動")
        return latest.version, True
    packages = [tag.version.package for tag in tags if tag.annotated and tag.version.base == base]
    version = _checked(Version(*base, max(packages, default=0) + 1, len(chain)))
    clash = next((tag for tag in tags if tag.name == str(version)), None)
    if clash is not None:
        raise ValueError(f"包版的版本號 {version} 已經被 {clash.commit} 的 tag 用掉了")
    return version, False


class ApiError(Exception):
    pass


class TagForbidden(ValueError):
    pass


Api = Callable[..., str]


def gh_api(*args: str) -> str:
    result = subprocess.run(["gh", "api", *args], capture_output=True, text=True, encoding="utf-8", check=False)
    if result.returncode != 0:
        raise ApiError(result.stderr.strip() or f"gh api 結束碼 {result.returncode}")
    return result.stdout


def create_tag(api: Api, repo: str, name: str, commit: str, message: str | None = None) -> bool:
    target = commit
    try:
        if message is not None:
            created = api("--method", "POST", f"repos/{repo}/git/tags", "-f", f"tag={name}", "-f", f"message={message}",
                          "-f", f"object={commit}", "-f", "type=commit",
                          "-f", f"tagger[name]={TAGGER_NAME}", "-f", f"tagger[email]={TAGGER_EMAIL}")
            target = json.loads(created)["sha"]
        api("--method", "POST", f"repos/{repo}/git/refs", "-f", f"ref=refs/tags/{name}", "-f", f"sha={target}")
        return True
    except ApiError as error:
        try:
            existing = json.loads(api(f"repos/{repo}/commits/tags/{name}"))["sha"]
        except ApiError:
            if FORBIDDEN in str(error):
                raise TagForbidden(f"建 tag {name} 失敗：{error}{FORBIDDEN_HINT}") from error
            hint = RULESET_HINT if RULESET_REJECTED in str(error) else ""
            raise ValueError(f"建 tag {name} 失敗：{error}{hint}") from error
        if existing != commit:
            raise ValueError(f"tag {name} 已經存在，指向 {existing}，不是 {commit}") from error
        return False


def tag_package(api: Api, repo: str, chain: Sequence[str], tags: Sequence[Tag], base: tuple[int, int],
                name: str, run_url: str) -> bool:
    head = chain[0]
    existing = next((tag for tag in tags if tag.name == name), None)
    if existing is not None:
        if not existing.annotated or existing.commit != head:
            raise ValueError(f"{name} 已經存在，但不是 {head} 的包版 tag")
        return False
    version, reused = plan_package(chain, tags, base)
    if reused or str(version) != name:
        raise ValueError(f"現在算出的版本號是 {version}，不是 {name}：重新按一次「發測試版」")
    message = f"包版：Mimiji {name}\n\n由「發測試版」建立：{run_url}"
    try:
        return create_tag(api, repo, name, head, message)
    except TagForbidden as error:
        raise ValueError(f"{error}。在最新的 main 上重新按一次「發測試版」") from error


def gap_warning(version: Version, changed: Sequence[str]) -> str:
    files = "、".join(path.removeprefix(f"{WORKFLOWS}/") for path in changed)
    return (f"::warning title=留空號 {version}::{version} 不建：這個 commit 的 {WORKFLOWS}（{files}）和 main 最新的 "
            f"commit 不同，GitHub 不讓 Actions 的內建權杖在這種 commit 上建 tag。版本號照算，這個號碼空著，"
            f"後面的照常建（ADR 0012）")


def _released(path: Path | None) -> set[str]:
    if path is None:
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def main(argv: Sequence[str] | None = None, *, run: Git = git, api: Api = gh_api) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m tools.versioning", description="版本號與 tag（ADR 0012）。")
    commands = parser.add_subparsers(dest="command", required=True)
    commit_parser = commands.add_parser("commit-tags", help="列出（或建立）還沒有 commit tag 的合併")
    commit_parser.add_argument("commit", help="main 上的 commit，通常是 $GITHUB_SHA")
    commit_parser.add_argument("--create", action="store_true", help="用 gh api 建立")
    commit_parser.add_argument("--repo", help="owner/repo（--create 時必填）")
    package_parser = commands.add_parser("package", help="印出包版的版本號（version=…、existing=true/false）")
    package_parser.add_argument("commit")
    package_parser.add_argument("--released", type=Path, help="已經有 Release 的 tag，一行一個")
    tag_parser = commands.add_parser("package-tag", help="建包版 tag（已經有了就確認指向同一個 commit）")
    tag_parser.add_argument("tag")
    tag_parser.add_argument("commit")
    tag_parser.add_argument("--repo", required=True)
    tag_parser.add_argument("--run-url", required=True, help="這次執行的網址，寫進 tag 的訊息")
    args = parser.parse_args(argv)

    try:
        base = parse_base(BASE)
        chain = first_parents(args.commit, run)
        tags = read_tags(run)
        if args.command == "commit-tags":
            if args.create and not args.repo:
                raise ValueError("--create 要和 --repo 一起用")
            plan = plan_commit_tags(chain, tags, base, FIRST_NUMBER)
            if not plan:
                print(f"沒有要補打的 commit tag（{args.commit} 是 main 的第 {len(chain)} 個 commit）", file=sys.stderr)
            for commit, version in plan:
                if not args.create:
                    print(f"{commit}\t{version}")
                    continue
                try:
                    created = create_tag(api, args.repo, str(version), commit)
                except TagForbidden:
                    changed = workflow_changes(commit, chain[0], run)
                    if not changed:
                        raise
                    print(f"{commit}\t{version}\t留空號")
                    print(gap_warning(version, changed))
                    continue
                print(f"{commit}\t{version}\t{'建立' if created else '已經有了'}")
            return 0
        if args.command == "package":
            version, existing = plan_package(chain, tags, base, _released(args.released))
            print(f"main 的第 {len(chain)} 個 commit；{base[0]}.{base[1]} "
                  f"{'已經有這個 commit 的包版 tag，沿用' if existing else '包版用'} {version}", file=sys.stderr)
            print(f"version={version}")
            print(f"existing={'true' if existing else 'false'}")
            return 0
        created = tag_package(api, args.repo, chain, tags, base, args.tag, args.run_url)
        print(f"{args.tag}：{'建立包版 tag' if created else '包版 tag 已經有了'}，指向 {chain[0]}")
        return 0
    except ValueError as e:
        print(f"失敗：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.stderr.reconfigure(errors="backslashreplace")
    sys.exit(main())
