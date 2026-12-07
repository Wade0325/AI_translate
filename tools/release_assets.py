"""發版附件、標題與 release notes（#278、ADR 0012）：發測試版（release.yml）與轉正式版（promote.yml）呼叫，
判斷寫在這裡才能用 pytest 測。

按下「發測試版」之後，release.yml 把下列檔案上傳到同一個 GitHub Release：

- Mimiji-<tag>-win64.zip：免安裝版（build_release.ps1 產生）。
- FFmpeg 的原始碼取得方式（#274，tools/ffmpeg_sources.py 準備並驗證）：BtbN 的 build zip、
  FFmpeg-<commit>.tar.gz、FFmpeg-Builds-<commit>.tar.gz。
- SHA256SUMS：以上每個檔案的 SHA-256（sha256sum -c 的格式）。

流程：Windows 的建置 job 只有讀取權限，執行 prepare 與 check，把附件交給發布的 job；發布的 job
（發測試版裡唯一能寫 release 的 job）再 check 一次，建草稿、上傳，用 verify-release 確認草稿上的附件齊全、
大小與 SHA-256 相同，才以 Pre-release（預發布）公開。任何一步失敗都只留下草稿（workflow 會刪掉），不會半發布。

同一個 Release 有三個階段（stage），標題與說明的第一段跟著換，附件從頭到尾不變：
- prerelease：剛發布、還在跑發布前的固定流程。標題「Mimiji v0.2.1.315（測試中）」，以 Pre-release 公開。
- official：通過固定流程，轉正式版（promote.yml）把同一個 Release 改成正式版並標成 Latest。標題
  「Mimiji v0.2.1.315」，不寫 beta（ADR 0012；版本號開頭的 0 已經表示還在公開測試期）。
- failed：沒通過，留在 Releases 頁、仍是 Pre-release，標題「Mimiji v0.2.1.315（未通過，請勿使用）」。

用法（在 repo 根目錄執行；CI 的 portable job 用版本 ci 跑 prepare 與 check）：

    python -m tools.release_assets title <tag> [--stage S]                # 印出 release 的標題
    python -m tools.release_assets prepare <版本> <outdir>                 # 放進 zip、抓 FFmpeg 原始碼、寫 SHA256SUMS
    python -m tools.release_assets check <版本> <dir>                      # 附件剛好是該有的那幾個，SHA256SUMS 對得上
    python -m tools.release_assets previous <tag> <releases.json> [--stage S]   # 變更清單從哪一版算起
    python -m tools.release_assets notes <tag> <owner/repo> <輸出檔> [--stage S] [--changes 檔案] [--readme 檔案]
    python -m tools.release_assets verify-release <tag> <dir> <release.json> (--draft | --published) [--stage S]
    python -m tools.release_assets check-promotion <tag> <release.json> <releases.json> --stage S
    python -m tools.release_assets verify-promotion <tag> <轉之前.json> <轉之後.json> --stage S [--latest 檔案]

release notes 的「已知限制」取自 README.md 的「已知限制」一節，那裡是唯一來源（#281 定稿時只改 README）；
其中的相對連結改成指向這個 tag 的 README 與檔案。變更清單由 GitHub 產生（generate-notes），workflow 存成
檔案用 --changes 接在最後。只用標準函式庫：發布的 job 用 runner 內建的 Python 執行。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from tools import ffmpeg_sources, portable_zip, versioning

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
SUMS = "SHA256SUMS"

# Release 的三個階段（見最上面的說明）
PRERELEASE = "prerelease"
OFFICIAL = "official"
FAILED = "failed"
STAGES = (PRERELEASE, OFFICIAL, FAILED)
_TITLE_SUFFIX = {PRERELEASE: "（測試中）", OFFICIAL: "", FAILED: "（未通過，請勿使用）"}
# release notes 的第一段：測試中與未通過的才有，Releases 頁一打開就看得到。驗證時認的是粗體的那一句
_BANNER_MARK = {PRERELEASE: "**這是測試中的版本（預發布）**", FAILED: "**這一版沒有通過發布前的固定流程，請勿使用**"}
_BANNER = {
    PRERELEASE: f"> {_BANNER_MARK[PRERELEASE]}：還在跑發布前的固定流程，可能有還沒發現的問題；通過後這一版會原地"
                "轉成正式版，檔案不變。想用已經通過的版本，請下載 Releases 頁上標 **Latest** 的正式版。",
    FAILED: f"> {_BANNER_MARK[FAILED]}：請改用 Releases 頁上標 **Latest** 的正式版，或更新的版本。",
}
# 改版前的三段 tag（例如 v0.1.0）：只用來排出變更清單從哪一版算起，不再用它發版
_LEGACY_TAG = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)(?:-[0-9A-Za-z.]+)?")
KNOWN_LIMITATIONS = "已知限制"
_LIMITATIONS_HEADING = re.compile(rf"^##\s+(?:\S+\s+)?{KNOWN_LIMITATIONS}\s*$")
_SECTION_END = re.compile(r"^(##\s|---\s*$)")
# Markdown 連結的目標（[文字](目標) 與 ![圖](目標)）；有 scheme 的（https:、mailto: 等）不動
_LINK_TARGET = re.compile(r"\]\((?![a-zA-Z][a-zA-Z0-9+.-]*:)([^)\s]+)\)")
_SUMS_LINE = re.compile(r"([0-9a-f]{64})  (\S.*)")


def check_tag(tag: str) -> str:
    """tag 是包版的版本號（vA.B.C.N，ADR 0012）就原樣回傳，不是時丟 ValueError。"""
    if versioning.Version.parse(tag) is None:
        raise ValueError(f"tag「{tag}」不是發版的格式：要寫成 vA.B.C.N，例如 v0.2.1.315")
    return tag


def _check_stage(stage: str) -> str:
    if stage not in STAGES:
        raise ValueError(f"階段「{stage}」不是 {'、'.join(STAGES)} 之一")
    return stage


def title(tag: str, stage: str = PRERELEASE) -> str:
    """release 的標題，例如「Mimiji v0.2.1.315（測試中）」、正式版「Mimiji v0.2.1.315」。"""
    return f"{portable_zip.PRODUCT} {check_tag(tag)}{_TITLE_SUFFIX[_check_stage(stage)]}"


def release_key(tag: str) -> tuple[int, int, int, int] | None:
    """排先後用的鍵：vA.B.C.N 照四個數字；改版前的三段 tag vX.Y.Z 排在 X.Y 的最前面；其他是 None。"""
    version = versioning.Version.parse(tag)
    if version is not None:
        return (version.major, version.minor, version.package, version.number)
    legacy = _LEGACY_TAG.fullmatch(tag)
    if legacy is not None:
        return (int(legacy[1]), int(legacy[2]), -1, int(legacy[3]))
    return None


def previous_release(tag: str, releases: Sequence[Mapping[str, object]], stage: str = PRERELEASE) -> str | None:
    """變更清單從哪一版算起：比 tag 早、已經公開的 release 裡最新的那一個；沒有時是 None。

    測試中與未通過的版本從上一個發出去的版本算起（不管它是不是正式版）。正式版給從上一個正式版升級的人看，
    從上一個正式版算起；還沒有正式版時，從改版前的三段版本（v0.1.0）算起。
    """
    current = release_key(check_tag(tag))
    candidates = []
    for release in releases:
        name = release.get("tag_name")
        key = release_key(name) if isinstance(name, str) else None
        if key is None or current is None or key >= current or release.get("draft") is not False:
            continue
        if _check_stage(stage) == OFFICIAL and release.get("prerelease") is not False \
                and versioning.Version.parse(str(name)) is not None:
            continue
        candidates.append((key, str(name)))
    return max(candidates)[1] if candidates else None


def zip_name(version: str) -> str:
    """build_release.ps1 -Version <version> 產生的 zip 的檔名。"""
    return f"{portable_zip.PRODUCT}-{version}-win64.zip"


def expected_assets(version: str, pins: ffmpeg_sources.Pins) -> tuple[str, ...]:
    """要上傳的附件：發布包、FFmpeg 的三個檔案，SHA256SUMS 放最後。"""
    return (zip_name(version), *pins.release_assets)


def _pins() -> ffmpeg_sources.Pins:
    return ffmpeg_sources.pins(ffmpeg_sources.BUILD_SCRIPT.read_text(encoding="utf-8-sig"))


def prepare(version: str, outdir: Path, build_dir: Path = ROOT / "build", *,
            fetch: Callable[[Path, str], list[Path]] = ffmpeg_sources.fetch) -> list[Path]:
    """把 build_dir 裡的發布包、FFmpeg 的原始碼附件放進 outdir，寫涵蓋全部的 SHA256SUMS；回傳附件的路徑。

    fetch 準備並驗證 FFmpeg 的附件（ffmpeg_sources.fetch，它也寫一份只有 FFmpeg 的 SHA256SUMS，
    這裡換成涵蓋發布包的那一份）。
    """
    package = build_dir / zip_name(version)
    if not package.is_file():
        raise ValueError(f"找不到發布包 {package}：先執行 build_release.ps1 -Version {version}")
    outdir = outdir.resolve()
    ffmpeg = fetch(outdir, ffmpeg_sources.BUILD_SCRIPT.read_text(encoding="utf-8-sig"))
    shutil.copyfile(package, outdir / package.name)
    names = [package.name, *(path.name for path in ffmpeg if path.name != SUMS)]
    ffmpeg_sources.write_sums(outdir, names)
    return [outdir / name for name in (*names, SUMS)]


def parse_sums(text: str) -> tuple[dict[str, str], list[str]]:
    """SHA256SUMS 的內容 → （檔名 → SHA-256，格式的問題）。"""
    sums: dict[str, str] = {}
    problems = []
    for number, line in enumerate(text.splitlines(), 1):
        match = _SUMS_LINE.fullmatch(line)
        if match is None:
            problems.append(f"{SUMS} 第 {number} 行不是「SHA-256、兩個空白、檔名」：{line!r}")
        elif match[2] in sums:
            problems.append(f"{SUMS} 重複列了 {match[2]}")
        else:
            sums[match[2]] = match[1]
    return sums, problems


def check(directory: Path, expected: Sequence[str]) -> list[str]:
    """directory 裡剛好是 expected 這些檔案、都不是空檔，SHA256SUMS 列出其他每一個且雜湊相符；回傳問題。"""
    if not directory.is_dir():
        return [f"找不到附件的資料夾 {directory}"]
    present = {path.name: path for path in directory.iterdir()}
    problems = [f"缺少附件：{name}" for name in expected if name not in present]
    problems += [f"多出不該上傳的檔案：{name}" for name in sorted(set(present) - set(expected))]
    problems += [f"{name} 不是檔案" for name in expected if name in present and not present[name].is_file()]
    problems += [f"附件是空的：{name}" for name in expected
                 if name in present and present[name].is_file() and present[name].stat().st_size == 0]
    if problems:
        return problems

    sums, problems = parse_sums(present[SUMS].read_text(encoding="ascii", errors="replace"))
    listed = [name for name in expected if name != SUMS]
    problems += [f"{SUMS} 沒有列出 {name}" for name in listed if name not in sums]
    problems += [f"{SUMS} 列了不是附件的 {name}" for name in sorted(set(sums) - set(listed))]
    for name in listed:
        if name in sums and ffmpeg_sources.sha256_of(present[name]) != sums[name]:
            problems.append(f"{name} 的 SHA-256 和 {SUMS} 寫的不同")
    return problems


def known_limitations(readme: str, repo: str, tag: str) -> str:
    """README 的「已知限制」一節的內容（不含標題），相對連結改成指向這個 tag。找不到或是空的時丟 ValueError。"""
    lines = readme.replace("\r\n", "\n").split("\n")
    start = next((i for i, line in enumerate(lines) if _LIMITATIONS_HEADING.match(line)), None)
    if start is None:
        raise ValueError(f"README.md 裡找不到「## {KNOWN_LIMITATIONS}」這一節")
    body = []
    for line in lines[start + 1:]:
        if _SECTION_END.match(line):
            break
        body.append(line)
    text = "\n".join(body).strip()
    if not text:
        raise ValueError(f"README.md 的「{KNOWN_LIMITATIONS}」是空的")
    return absolute_links(text, repo, tag)


def absolute_links(markdown: str, repo: str, tag: str) -> str:
    """把 README 裡的相對連結改成這個 tag 的網址：#錨點 指向 README.md，其他路徑指向 repo 裡的檔案。"""
    blob = f"https://github.com/{repo}/blob/{tag}"

    def absolute(match: re.Match[str]) -> str:
        target = match[1]
        if target.startswith("#"):
            return f"]({blob}/README.md{target})"
        return f"]({blob}/{target.removeprefix('./')})"

    return _LINK_TARGET.sub(absolute, markdown)


def release_notes(tag: str, repo: str, readme: str, pins: ffmpeg_sources.Pins, *, stage: str = PRERELEASE,
                  changes: str = "") -> str:
    """release notes：階段的提醒（正式版沒有）、下載哪個檔案、附件的說明、回報問題與「已知限制」。

    changes 是 GitHub 產生的變更清單（generate-notes 的 body），接在最後。
    """
    check_tag(tag)
    blob = f"https://github.com/{repo}/blob/{tag}"
    package = zip_name(tag)
    limitations = known_limitations(readme, repo, tag)
    banner = _BANNER.get(_check_stage(stage))
    head = f"{banner}\n\n" if banner else ""
    tail = f"\n{changes.strip()}\n" if changes.strip() else ""
    return f"""\
{head}## 下載

一般使用者只要下載 **`{package}`**：Windows 免安裝版，解壓縮後雙擊 `{portable_zip.PRODUCT}.exe`。系統需求與安裝步驟見 [README]({blob}/README.md#-安裝)。

其他附件：

- `{SUMS}`：每個附件的 SHA-256。要確認下載的檔案完整，在 PowerShell 執行 `Get-FileHash .\\{package}`，印出的 Hash 和 `{SUMS}` 裡同一個檔名的那一行相同就對了（不分大小寫）。
- 免安裝版隨附的 FFmpeg（`bin\\ffmpeg.exe` 與 `bin\\ffprobe.exe`）的原始碼。依 FFmpeg 的授權（LGPL 第 3 版）和發布包放在同一個地方，一般使用者不用下載；說明見發布包裡的 `THIRD_PARTY_NOTICES.txt`。
  - `{pins.asset}`：這兩個檔案取自的 BtbN build 原檔。
  - `{pins.ffmpeg_archive}`：這個 build 的 FFmpeg 原始碼。
  - `{pins.btbn_archive}`：產生這個 build 的 BtbN 建置腳本。

## 回報問題

遇到問題請到 [Issues](https://github.com/{repo}/issues/new/choose) 回報；Issue 是公開的，回報前先看 README 的[回報問題]({blob}/README.md#-回報問題)，不要附私人錄音或轉錄內容。

## {KNOWN_LIMITATIONS}

{limitations}
{tail}"""


def body_problems(body: object, stage: str) -> list[str]:
    """release notes 的問題：要有「已知限制」，第一段是這個階段的提醒（正式版沒有提醒）。"""
    if not isinstance(body, str):
        return ["release 沒有說明"]
    problems = []
    if f"## {KNOWN_LIMITATIONS}" not in body:
        problems.append(f"release notes 沒有「{KNOWN_LIMITATIONS}」一節")
    mark = _BANNER_MARK.get(_check_stage(stage))
    if mark is not None and not body.startswith(f"> {mark}"):
        problems.append(f"release notes 的第一段不是「{mark.strip('*')}」的提醒")
    for other_stage, other in _BANNER_MARK.items():
        if other_stage != stage and other in body:
            problems.append(f"release notes 還有「{other.strip('*')}」的提醒")
    return problems


def _sha256_digest(path: Path) -> str:
    return f"sha256:{ffmpeg_sources.sha256_of(path)}"


def _stage_problems(release: Mapping[str, object], tag: str, stage: str) -> list[str]:
    """release 的 tag、是不是 Pre-release、標題與說明符合這個階段；回傳問題。"""
    problems = []
    if release.get("tag_name") != tag:
        problems.append(f"release 的 tag 是 {release.get('tag_name')}，不是 {tag}")
    prerelease = _check_stage(stage) != OFFICIAL
    if release.get("prerelease") is not prerelease:
        problems.append(f"release {'沒有標成 Pre-release' if prerelease else '還是 Pre-release'}"
                        f"（prerelease 是 {release.get('prerelease')}）")
    if release.get("name") != title(tag, stage):
        problems.append(f"release 的標題是「{release.get('name')}」，應該是「{title(tag, stage)}」")
    return problems + body_problems(release.get("body"), stage)


def _assets(release: Mapping[str, object]) -> dict[str, Mapping[str, object]]:
    raw_assets = release.get("assets")
    assets: dict[str, Mapping[str, object]] = {}
    for asset in raw_assets if isinstance(raw_assets, list) else []:
        if isinstance(asset, Mapping) and isinstance(asset.get("name"), str):
            assets[str(asset["name"])] = asset
    return assets


def verify_release(release: Mapping[str, object], tag: str, directory: Path, expected: Sequence[str],
                   *, draft: bool, stage: str = PRERELEASE) -> list[str]:
    """GitHub API 回傳的 release（GET /repos/{owner}/{repo}/releases/{id}）和這次要發布的相符；回傳問題。

    draft=True 是上傳後、公開前的檢查，False 是公開後的檢查。附件要剛好是 expected、都上傳完成、
    大小與本機相同；GitHub 有算 SHA-256（digest）時也要相同。
    """
    problems = []
    if release.get("draft") is not draft:
        problems.append(f"release 應該{'還是草稿' if draft else '已經公開'}，draft 是 {release.get('draft')}")
    problems += _stage_problems(release, tag, stage)

    assets = _assets(release)
    problems += [f"release 缺少附件：{name}" for name in expected if name not in assets]
    problems += [f"release 多出附件：{name}" for name in sorted(set(assets) - set(expected))]
    for name in expected:
        asset = assets.get(name)
        if asset is None:
            continue
        local = directory / name
        if not local.is_file():
            problems.append(f"本機沒有附件 {name}，無法比對")
            continue
        if asset.get("state") != "uploaded":
            problems.append(f"附件 {name} 沒有上傳完成（state 是 {asset.get('state')}）")
        if asset.get("size") != local.stat().st_size:
            problems.append(f"附件 {name} 的大小是 {asset.get('size')}，本機是 {local.stat().st_size}")
        digest = asset.get("digest")
        if digest is not None and digest != _sha256_digest(local):
            problems.append(f"附件 {name} 的 SHA-256 和本機不同（GitHub 算的是 {digest}）")
    return problems


def promotion_problems(tag: str, release: Mapping[str, object], releases: Sequence[Mapping[str, object]],
                       stage: str) -> list[str]:
    """轉正式版（stage=official）或標成未通過（failed）之前的檢查；回傳問題。

    release 要是這個 tag 已經公開、還在測試中的 Pre-release（已經轉過或標過的不再動）。轉正式版時，
    不能已經有比它新的正式版，否則「Latest」會倒退回舊版。
    """
    if _check_stage(stage) == PRERELEASE:
        raise ValueError("只能轉成正式版（official）或標成未通過（failed）")
    problems = []
    if release.get("draft") is not False:
        problems.append(f"{tag} 的 release 還是草稿，沒有公開過")
    problems += [f"{problem}：只有還在測試中的版本能轉正式版或標成未通過"
                 for problem in _stage_problems(release, tag, PRERELEASE)]
    if not _assets(release):
        problems.append(f"{tag} 的 release 沒有附件")
    if stage == OFFICIAL:
        current = release_key(tag)
        newer = []
        for other in releases:
            name = str(other.get("tag_name"))
            key = release_key(name)
            if other.get("draft") is False and other.get("prerelease") is False and key is not None \
                    and current is not None and key > current:
                newer.append(name)
        if newer:
            problems.append(f"已經有比 {tag} 新的正式版：{'、'.join(sorted(newer))}")
    return problems


def _asset_identity(release: Mapping[str, object]) -> dict[str, tuple[object, ...]]:
    return {name: (asset.get("id"), asset.get("size"), asset.get("digest"), asset.get("state"))
            for name, asset in _assets(release).items()}


def verify_promotion(tag: str, before: Mapping[str, object], after: Mapping[str, object], stage: str,
                     latest: Mapping[str, object] | None = None) -> list[str]:
    """轉正式版或標成未通過之後的檢查：同一個 release、附件完全沒變，標題、說明與 Pre-release 符合新的階段。

    轉正式版時 latest（GET /repos/{owner}/{repo}/releases/latest）也要是這個 tag。
    """
    problems = []
    if after.get("id") != before.get("id"):
        problems.append(f"改到的 release 是 {after.get('id')}，不是 {before.get('id')}")
    if after.get("draft") is not False:
        problems.append(f"release 應該已經公開，draft 是 {after.get('draft')}")
    problems += _stage_problems(after, tag, stage)
    if _asset_identity(after) != _asset_identity(before):
        problems.append("release 的附件和轉之前不同：轉正式版不重建，附件要完全相同")
    if stage == OFFICIAL:
        if latest is None:
            problems.append("沒有查到現在的 Latest")
        elif latest.get("tag_name") != tag:
            problems.append(f"現在的 Latest 是 {latest.get('tag_name')}，不是 {tag}")
    return problems


def _load_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_release(path: Path) -> dict[str, object]:
    release = _load_json(path)
    if not isinstance(release, dict):
        raise ValueError(f"{path} 不是單一 release 的 JSON 物件")
    return release


def _load_releases(path: Path) -> list[Mapping[str, object]]:
    """GET /repos/{owner}/{repo}/releases 的回應；gh api --paginate --slurp 存成的「每頁一個陣列」也收。"""
    data = _load_json(path)
    if not isinstance(data, list):
        raise ValueError(f"{path} 不是 release 的 JSON 陣列")
    pages = data if all(isinstance(page, list) for page in data) else [data]
    return [release for page in pages for release in page if isinstance(release, Mapping)]


def _report(problems: Sequence[str], what: str) -> int:
    if problems:
        print(f"{what}有 {len(problems)} 個問題：", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.release_assets",
                                     description="發版附件、標題與 release notes（release.yml、promote.yml 用）。")
    commands = parser.add_subparsers(dest="command", required=True)

    def stage_option(sub: argparse.ArgumentParser, *, required: bool = False) -> None:
        sub.add_argument("--stage", choices=STAGES, required=required, default=None if required else PRERELEASE,
                         help="prerelease（測試中，預設）、official（正式版）或 failed（未通過）")

    title_parser = commands.add_parser("title", help="印出 release 的標題（tag 格式不對時失敗）")
    title_parser.add_argument("tag")
    stage_option(title_parser)
    prepare_parser = commands.add_parser("prepare", help="放進發布包、抓 FFmpeg 原始碼，寫 SHA256SUMS")
    prepare_parser.add_argument("version", help="build_release.ps1 的 -Version，發版時是版本號")
    prepare_parser.add_argument("outdir", type=Path)
    check_parser = commands.add_parser("check", help="附件剛好是該有的那幾個，SHA256SUMS 對得上")
    check_parser.add_argument("version")
    check_parser.add_argument("dir", type=Path)
    previous_parser = commands.add_parser("previous", help="印出變更清單從哪一版算起（沒有就不印）")
    previous_parser.add_argument("tag")
    previous_parser.add_argument("releases_json", type=Path, help="GET /repos/{owner}/{repo}/releases 的回應")
    stage_option(previous_parser)
    notes_parser = commands.add_parser("notes", help="寫 release notes")
    notes_parser.add_argument("tag")
    notes_parser.add_argument("repo", help="owner/repo")
    notes_parser.add_argument("out", type=Path)
    stage_option(notes_parser)
    notes_parser.add_argument("--changes", type=Path, help="GitHub 產生的變更清單，接在最後")
    notes_parser.add_argument("--readme", type=Path, default=README, help="取「已知限制」的 README（預設是這個 repo 的）")
    verify_parser = commands.add_parser("verify-release", help="GitHub 上的 release 和本機的附件相符")
    verify_parser.add_argument("tag")
    verify_parser.add_argument("dir", type=Path)
    verify_parser.add_argument("release_json", type=Path, help="GET /repos/{owner}/{repo}/releases/{id} 的回應")
    state = verify_parser.add_mutually_exclusive_group(required=True)
    state.add_argument("--draft", dest="draft", action="store_true", help="上傳後、公開前")
    state.add_argument("--published", dest="draft", action="store_false", help="公開後")
    stage_option(verify_parser)
    promotable_parser = commands.add_parser("check-promotion", help="轉正式版或標成未通過之前的檢查")
    promotable_parser.add_argument("tag")
    promotable_parser.add_argument("release_json", type=Path)
    promotable_parser.add_argument("releases_json", type=Path)
    stage_option(promotable_parser, required=True)
    promoted_parser = commands.add_parser("verify-promotion", help="轉正式版或標成未通過之後的檢查")
    promoted_parser.add_argument("tag")
    promoted_parser.add_argument("before_json", type=Path, help="轉之前的 release")
    promoted_parser.add_argument("after_json", type=Path, help="轉之後的 release")
    stage_option(promoted_parser, required=True)
    promoted_parser.add_argument("--latest", type=Path, help="GET /repos/{owner}/{repo}/releases/latest 的回應")
    args = parser.parse_args(argv)

    try:
        if args.command == "title":
            print(title(args.tag, args.stage))
            return 0
        if args.command == "prepare":
            paths = prepare(args.version, args.outdir)
            print(f"附件（{args.outdir}）：")
            for path in paths:
                print(f"  {path.stat().st_size:>12}  {path.name}")
            print((args.outdir / SUMS).read_text(encoding="ascii"), end="")
            return 0
        if args.command == "check":
            expected = expected_assets(args.version, _pins())
            code = _report(check(args.dir, expected), f"{args.dir} 的附件")
            if code == 0:
                print(f"{args.dir}：{len(expected)} 個附件都在，{SUMS} 的雜湊都對：{'、'.join(expected)}")
            return code
        if args.command == "previous":
            previous = previous_release(args.tag, _load_releases(args.releases_json), args.stage)
            if previous is not None:
                print(previous)
            return 0
        if args.command == "notes":
            changes = args.changes.read_text(encoding="utf-8") if args.changes else ""
            notes = release_notes(args.tag, args.repo, args.readme.read_text(encoding="utf-8"), _pins(),
                                  stage=args.stage, changes=changes)
            args.out.write_text(notes, encoding="utf-8", newline="\n")
            print(notes)
            return 0
        if args.command == "check-promotion":
            problems = promotion_problems(check_tag(args.tag), _load_release(args.release_json),
                                          _load_releases(args.releases_json), args.stage)
            code = _report(problems, f"{args.tag} 的 release ")
            if code == 0:
                print(f"{args.tag} 是還在測試中的 Pre-release，可以{'轉成正式版' if args.stage == OFFICIAL else '標成未通過'}")
            return code
        if args.command == "verify-promotion":
            latest = _load_release(args.latest) if args.latest else None
            problems = verify_promotion(check_tag(args.tag), _load_release(args.before_json),
                                        _load_release(args.after_json), args.stage, latest)
            code = _report(problems, f"{args.tag} 的 release ")
            if code == 0:
                print(f"{args.tag} 的 release：標題「{title(args.tag, args.stage)}」，附件和轉之前完全相同"
                      + ("，是現在的 Latest" if args.stage == OFFICIAL else ""))
            return code
        release = _load_release(args.release_json)
        expected = expected_assets(check_tag(args.tag), _pins())
        problems = verify_release(release, args.tag, args.dir, expected, draft=args.draft, stage=args.stage)
        code = _report(problems, f"{args.tag} 的 release ")
        if code == 0:
            print(f"{args.tag} 的 release：{'草稿' if args.draft else '已公開'}、標題「{title(args.tag, args.stage)}」，"
                  f"{len(expected)} 個附件都上傳完成，大小與 SHA-256 和本機相同")
        return code
    except ValueError as e:
        print(f"失敗：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # 輸出到管線時用的是系統碼頁；印不出的字元改用跳脫，不讓腳本自己因為編碼而失敗
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.stderr.reconfigure(errors="backslashreplace")
    sys.exit(main())
