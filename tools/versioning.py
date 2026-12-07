"""版本號（ADR 0012）：vA.B.C.N 怎麼算、合併到 main 時要打哪些 tag、包版用哪個版本號。

- A.B：下面的 BASE，只用 PR 改。B 跟版本規格走，A 等使用者宣布結束公開測試期才變 1。
- N：這個 commit 是 main 上的第幾個 commit（git rev-list --count --first-parent），只增不減。main 只准用
  合併進來、不准 force push，所以同一個 commit 的 N 永遠不變；PR 裡面的 commit 不算。
- C：包版的次數。包版時 C = 這個 A.B 已有的最大 C + 1（第一次是 1）；commit 的 tag 帶「比它早的包版裡
  最大的 C」，還沒包過版時是 0。A 或 B 一變，C 從 0 重來，N 照算。

兩種 tag 都寫成 vA.B.C.N：
- commit 的 tag（lightweight）：.github/workflows/tag-main.yml 在每次合併到 main 時建，例如 v0.2.0.316。
- 包版 tag（annotated，訊息寫著是哪一次發測試版建的）：.github/workflows/release.yml（發測試版）在按下按鈕時
  建，例如 v0.2.1.316，和同一個 commit 的 v0.2.0.316 並存。每個包版 tag 對應一個 GitHub Release；
  那次包版沒做完又不重新執行時，tag 留著、沒有 Release，那個 C 就跳過不用。

commit 的 tag 可能留空號：GitHub 不讓 Actions 內建權杖（GITHUB_TOKEN）在 .github/workflows 和 main 最新的
commit 不同的 commit 上建 tag（見下面的 FORBIDDEN）。往回補的時候碰到這種 commit 就不建、印一個警告，繼續建
後面的；版本號照算，那個號碼空著。例如 v0.2.0.315（#390 的合併）：它那次被「v* tag」規則擋下，#391 又改了
workflow，就再也建不了。

只用標準函式庫：workflow 用 runner 內建的 Python 執行。建 tag 呼叫 gh（GitHub 的 runner 內建）。

用法（在 repo 根目錄，要有完整的歷史與 tag：actions/checkout 用 fetch-depth: 0）：

    python3 -m tools.versioning commit-tags <commit>                     # 列出要補打的 commit tag（不建）
    python3 -m tools.versioning commit-tags <commit> --create --repo o/r  # 補打（tag-main.yml）
    python3 -m tools.versioning package <commit> --released <檔案>         # 包版的版本號（release.yml 的 version）
    python3 -m tools.versioning package-tag <tag> <commit> --repo o/r --run-url <網址>  # 建包版 tag
"""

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

# A.B（ADR 0012）：B 跟版本規格走，v0.2 的規格（#25）在 2026-11-17 驗收，所以從 0.2 開始；下一份規格驗收後
# 開一個只改這一行的 PR 改成 0.3。A 等使用者宣布結束公開測試期才變 1（那時寫成 1.0）。改了之後的第一個合併
# 就用新的 A.B，C 從 0 重來；不能改得比已經有的 tag 小
BASE = "0.2"

# 從 main 的第幾個 commit 開始打 commit 的 tag：main 在 f666590（PR #389）是第 314 個，之前的合併不補。
# 合併時打 tag 的那次執行失敗或被取代時，下一次執行從最新的往回補到這裡為止
FIRST_NUMBER = 315

# exe 的版本資訊每一段最大 65534（build_release.ps1 的 ConvertTo-FileVersion 也檢查）
MAX_PART = 65534

_NUMBER = r"(0|[1-9][0-9]*)"
TAG = re.compile(rf"v{_NUMBER}\.{_NUMBER}\.{_NUMBER}\.{_NUMBER}")

# 「v* tag」規則還限制建立時，建 ref 的 API 回的訊息（2026-12-07 #390 合併時的第一次執行實際碰到，HTTP 422）
RULESET_REJECTED = "Reference update failed"
RULESET_HINT = ("。常見的原因是 repo 的「v* tag」規則還限制建立：GitHub Actions 加不進可略過名單，要在 Settings → "
                "Rules → Rulesets 取消勾選 Restrict creations（保留更新與刪除的限制，ADR 0012），再重新執行")

# GitHub 不讓內建權杖建 tag 時，建 ref 的 API 回的訊息（HTTP 403）。2026-12-07 #391 合併後的執行實際碰到：要補打的
# 第 315 個 commit 的 .github/workflows 和 main 最新的 commit 不同（#391 改了 release.yml、加了 first-launch.yml）；
# 前一次在它還是最新的 commit 時，同樣的權限只被規則擋下（422）。GitHub 沒有文件寫這條規則；外部的實測
# （blinkbitcoin/shared-workflows 的 issue #29）是：新的 tag 指向的 commit 的 .github/workflows 和預設分支最新的
# commit 有任何不同，GitHub 就當成要新增或修改 workflow，而內建權杖沒有 workflows 權限。所以合併時當場建不受影響，
# 事後補打的 commit 只要之後改過 workflow 就建不了。GitHub 先查這條，才查「v* tag」規則
FORBIDDEN = "Resource not accessible by integration"
FORBIDDEN_HINT = ("。常見的原因是這個 commit 的 .github/workflows 和 main 最新的 commit 不同（之後又合併了改 workflow 的 PR）："
                  "GitHub 不讓 Actions 的內建權杖在這種 commit 上建 tag")
WORKFLOWS = ".github/workflows"

# 包版 tag 的建立者：GitHub Actions 內建權杖（GITHUB_TOKEN）的身分
TAGGER_NAME = "github-actions[bot]"
TAGGER_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"


@dataclass(frozen=True, order=True)
class Version:
    """vA.B.C.N；比較大小照 A、B、C、N 的順序。"""

    major: int
    minor: int
    package: int
    number: int

    @classmethod
    def parse(cls, text: str) -> Version | None:
        """vA.B.C.N 的寫法（數字不帶多餘的 0）→ Version；其他寫法回傳 None。"""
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
    commit: str  # tag 指向的 commit（annotated tag 取它標的 commit）
    annotated: bool  # 包版 tag 是 annotated，commit 的 tag 是 lightweight


def parse_base(text: str) -> tuple[int, int]:
    """BASE 的寫法 A.B → (A, B)。"""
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
    """在 repo 根目錄執行 git，回傳標準輸出；失敗時丟 ValueError（帶 git 的錯誤訊息）。"""
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                            check=False)
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args)} 失敗：{result.stderr.strip()}")
    return result.stdout


def first_parents(head: str, run: Git = git) -> list[str]:
    """head 往回沿著第一個父節點的 commit，最新的在前面：第 i 個（從 0 數）的 N 是 len - i。"""
    return run("rev-list", "--first-parent", head).split()


def read_tags(run: Git = git) -> list[Tag]:
    """repo 裡寫成 vA.B.C.N 的 tag。指向 commit 以外的東西的 tag 不是這裡建的，略過。"""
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
    """commit 和 head 之間 .github/workflows 底下不同的檔案（新增、刪除、修改都算），沒有不同時是空的。"""
    return run("diff-tree", "-r", "--name-only", commit, head, "--", WORKFLOWS).splitlines()


def check_base(base: tuple[int, int], tags: Iterable[Tag]) -> None:
    """BASE 不能比已經有的 tag 的 A.B 小（版本號只能往前）。"""
    newest = max((tag.version.base for tag in tags), default=None)
    if newest is not None and base < newest:
        raise ValueError(f"BASE 是 {base[0]}.{base[1]}，比已經有的 tag 的 {newest[0]}.{newest[1]} 小：版本號不能倒退")


def commit_version(base: tuple[int, int], number: int, tags: Iterable[Tag]) -> Version:
    """main 的第 number 個 commit 的 commit tag：C 是同一個 A.B 裡，比它早的包版的最大 C。"""
    packages = [tag.version.package for tag in tags
                if tag.annotated and tag.version.base == base and tag.version.number < number]
    return _checked(Version(*base, max(packages, default=0), number))


def plan_commit_tags(chain: Sequence[str], tags: Sequence[Tag], base: tuple[int, int],
                     first: int = FIRST_NUMBER) -> list[tuple[str, Version]]:
    """還沒有 commit tag 的合併：從最新的往回找，到已經有 commit tag 的那一個或第 first 個為止。

    回傳（commit, 版本號），舊的在前面：照這個順序建，中途失敗時，下一次執行從最新的往回補得到剩下的。
    commit 的 tag 是 N 和它在 main 上的位置相符的 lightweight tag。
    """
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
    """包 chain[0] 這個 commit 時的版本號，以及包版 tag 是不是已經有了（回傳 True 時沿用，不另建）。

    這個 commit 已經有包版 tag、但還沒有 Release（上一次包版沒做完）時沿用它，不多用掉一個 C；
    已經有 Release 時不重複包版。released 是已經有 Release（草稿不算）的 tag 名稱。
    """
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
    """gh api 失敗（HTTP 錯誤或連不上）。"""


class TagForbidden(ValueError):
    """GitHub 不讓內建權杖建這個 tag（HTTP 403）：通常是 commit 的 .github/workflows 和 main 最新的 commit 不同。"""


Api = Callable[..., str]


def gh_api(*args: str) -> str:
    """執行 gh api，回傳回應的內容；失敗時丟 ApiError。權杖與 repo 由 gh 從環境變數 GH_TOKEN 讀。"""
    result = subprocess.run(["gh", "api", *args], capture_output=True, text=True, encoding="utf-8", check=False)
    if result.returncode != 0:
        raise ApiError(result.stderr.strip() or f"gh api 結束碼 {result.returncode}")
    return result.stdout


def create_tag(api: Api, repo: str, name: str, commit: str, message: str | None = None) -> bool:
    """在 commit 上建 tag：message 是 None 時建 lightweight 的 commit tag，否則建 annotated 的包版 tag。

    回傳 True 表示這次建的。同名的 tag 已經指向同一個 commit 時（例如重新執行）不重建，回傳 False；
    指向別的 commit 時丟 ValueError。GitHub 不讓內建權杖建（HTTP 403）時丟 TagForbidden，由呼叫的地方決定
    留空號還是停下來。tag 建了就不能移動或刪除（「v* tag」規則限制更新與刪除）。
    """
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
    """建包版 tag name（指向 chain[0]）；已經有了就確認它指向同一個 commit。回傳 True 表示這次建的。

    name 是 release.yml 的 version job 算的；這裡用剛 checkout 的 tag 再算一次，不同就停下來
    （例如很久以後才重新執行，中間又包過版）。
    """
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
        # 按下之後 main 又合併了改 workflow 的 PR：這個 commit 已經包不了版，包最新的 main
        raise ValueError(f"{error}。在最新的 main 上重新按一次「發測試版」") from error


def gap_warning(version: Version, changed: Sequence[str]) -> str:
    """留空號時印的 GitHub Actions 警告（::warning::），會顯示在那次執行的摘要。"""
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
                    # workflow 和這次合併的 commit 一樣還被拒絕，留空號解決不了，停下來：例如 tag-main.yml 的
                    # contents: write 被拿掉。main 在這次執行開始後又合併了改 workflow 的 PR 時也會停在這裡，
                    # 下一次執行會把它留空號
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
