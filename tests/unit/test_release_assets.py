"""tools/release_assets.py：發版的附件、標題與 release notes（#278、ADR 0012）。

真的建置、抓 FFmpeg 原始碼與上傳 GitHub Release 要在 Windows 與 GitHub 上跑：prepare 與 check 由 CI 的
portable job 每個 PR 跑一次，上傳、公開與轉正式版要按「發測試版」「轉正式版」才跑得到。這裡測判斷本身：
附件缺一個、多一個、雜湊不符，或草稿上的附件和建置的不同時，都要擋下來；三個階段（測試中、正式版、未通過）
的標題與說明各自正確，「已知限制」與連結都指向這個 tag；轉正式版前後是同一個 release、附件完全不變。
"""
import hashlib
import json
import re
from pathlib import Path

import pytest

from tools import ffmpeg_sources, portable_zip, release_assets

ROOT = Path(__file__).resolve().parents[2]
REPO = "Wade0325/AI_translate"
TAG = "v0.2.1.315"
PINS = ffmpeg_sources.pins((ROOT / "build_release.ps1").read_text(encoding="utf-8-sig"))
EXPECTED = release_assets.expected_assets(TAG, PINS)
# Markdown 連結的目標不是網址（沒有 scheme）
RELATIVE_LINK = re.compile(r"\]\((?![a-zA-Z][a-zA-Z0-9+.-]*:)[^)]*\)")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _assets(directory: Path, expected=EXPECTED) -> Path:
    """每個附件都放一點內容，SHA256SUMS 列出其他每一個。"""
    directory.mkdir(parents=True, exist_ok=True)
    names = [name for name in expected if name != release_assets.SUMS]
    for name in names:
        (directory / name).write_bytes(f"內容 {name}".encode())
    ffmpeg_sources.write_sums(directory, names)
    return directory


class TestTitle:
    def test_each_stage_has_its_title(self):
        assert release_assets.title(TAG) == "Mimiji v0.2.1.315（測試中）"
        assert release_assets.title(TAG, release_assets.OFFICIAL) == "Mimiji v0.2.1.315"
        assert release_assets.title(TAG, release_assets.FAILED) == "Mimiji v0.2.1.315（未通過，請勿使用）"

    def test_official_title_has_no_beta(self):
        # ADR 0012：正式版不寫 beta（改了 #24「標示 beta」的共識）
        assert "beta" not in release_assets.title(TAG, release_assets.OFFICIAL)

    @pytest.mark.parametrize("tag", ["vfoo", "v1", "v1.2", "v0.1.0", "v0.1.0-rc.1", "0.2.1.315", "v0.2.1.315-rc.1",
                                     "v0.02.1.315", "v0.2.1.315 beta", 'v0.2.1.315"', "v0.2.1.315/x", "ci", "dev"])
    def test_other_tags_are_rejected_before_building(self, tag):
        with pytest.raises(ValueError, match="不是發版的格式"):
            release_assets.title(tag)

    def test_unknown_stage_fails(self):
        with pytest.raises(ValueError, match="不是 prerelease、official、failed 之一"):
            release_assets.title(TAG, "beta")


class TestExpectedAssets:
    def test_package_then_ffmpeg_sources_then_sums(self):
        assert EXPECTED == (
            f"{portable_zip.PRODUCT}-{TAG}-win64.zip",
            PINS.asset,
            f"FFmpeg-{PINS.ffmpeg_commit}.tar.gz",
            f"FFmpeg-Builds-{PINS.btbn_commit}.tar.gz",
            "SHA256SUMS",
        )

    def test_zip_name_matches_what_portable_zip_checks(self):
        assert portable_zip.ZIP_NAME.fullmatch(release_assets.zip_name(TAG))["version"] == TAG


class TestPrepare:
    def test_adds_the_package_and_hashes_every_asset(self, tmp_path):
        build = tmp_path / "build"
        build.mkdir()
        package = build / release_assets.zip_name("ci")
        package.write_bytes(b"PK zip")

        def fake_fetch(outdir: Path, script: str) -> list[Path]:
            # ffmpeg_sources.fetch 的行為：三個附件加上只列它們的 SHA256SUMS
            assert "$FfmpegCommit" in script
            outdir.mkdir(parents=True, exist_ok=True)
            names = list(PINS.release_assets[:-1])
            for name in names:
                (outdir / name).write_bytes(name.encode())
            ffmpeg_sources.write_sums(outdir, names)
            return [outdir / name for name in PINS.release_assets]

        out = tmp_path / "assets"
        paths = release_assets.prepare("ci", out, build, fetch=fake_fetch)

        expected = release_assets.expected_assets("ci", PINS)
        assert [path.name for path in paths] == list(expected)
        assert release_assets.check(out, expected) == []
        sums, problems = release_assets.parse_sums((out / "SHA256SUMS").read_text(encoding="ascii"))
        assert problems == []
        assert sums[package.name] == _sha256(b"PK zip")

    def test_missing_package_fails_before_fetching(self, tmp_path):
        def fetch_must_not_run(outdir: Path, script: str) -> list[Path]:
            raise AssertionError("沒有發布包時不該抓 FFmpeg 原始碼")

        with pytest.raises(ValueError, match="找不到發布包"):
            release_assets.prepare("ci", tmp_path / "out", tmp_path, fetch=fetch_must_not_run)


class TestCheck:
    def test_complete_assets_pass(self, tmp_path):
        assert release_assets.check(_assets(tmp_path / "a"), EXPECTED) == []

    def test_missing_asset_fails(self, tmp_path):
        directory = _assets(tmp_path / "a")
        (directory / PINS.btbn_archive).unlink()
        assert release_assets.check(directory, EXPECTED) == [f"缺少附件：{PINS.btbn_archive}"]

    def test_missing_folder_fails(self, tmp_path):
        assert release_assets.check(tmp_path / "nothing", EXPECTED) == [f"找不到附件的資料夾 {tmp_path / 'nothing'}"]

    def test_extra_file_fails(self, tmp_path):
        directory = _assets(tmp_path / "a")
        (directory / "app.db").write_bytes(b"x")
        assert release_assets.check(directory, EXPECTED) == ["多出不該上傳的檔案：app.db"]

    def test_empty_asset_fails(self, tmp_path):
        directory = _assets(tmp_path / "a")
        (directory / EXPECTED[0]).write_bytes(b"")
        assert release_assets.check(directory, EXPECTED) == [f"附件是空的：{EXPECTED[0]}"]

    def test_changed_asset_fails(self, tmp_path):
        directory = _assets(tmp_path / "a")
        (directory / EXPECTED[0]).write_bytes(b"changed")
        assert release_assets.check(directory, EXPECTED) == [f"{EXPECTED[0]} 的 SHA-256 和 SHA256SUMS 寫的不同"]

    def test_sums_must_list_every_asset_and_nothing_else(self, tmp_path):
        directory = _assets(tmp_path / "a")
        names = [EXPECTED[1], EXPECTED[2], EXPECTED[3]]
        ffmpeg_sources.write_sums(directory, names)  # 只有 FFmpeg 的那一份
        with (directory / "SHA256SUMS").open("a", encoding="ascii", newline="\n") as f:
            f.write(f"{'0' * 64}  other.zip\n")
        assert release_assets.check(directory, EXPECTED) == [
            f"SHA256SUMS 沒有列出 {EXPECTED[0]}", "SHA256SUMS 列了不是附件的 other.zip"]

    def test_malformed_and_duplicate_lines_fail(self):
        sums, problems = release_assets.parse_sums(f"{'a' * 64}  x.zip\n{'b' * 64}  x.zip\n{'c' * 64} y.zip\n")
        assert sums == {"x.zip": "a" * 64}
        assert problems == ["SHA256SUMS 重複列了 x.zip",
                            f"SHA256SUMS 第 3 行不是「SHA-256、兩個空白、檔名」：'{'c' * 64} y.zip'"]


README = """\
# 標題

## 🔒 資料與隱私

不相干的內容

---

## 🚧 已知限制

目前是測試版：

- **一項**：見[資料與隱私](#-資料與隱私)與 [ADR 0010](docs/adr/0010-no-code-signing.md)、[本機](./tools/x.md)。
- **兩項**：見 [Microsoft](https://learn.microsoft.com/x) 或 <mailto:a@example.com>。

---

## 🔧 開發者指南

不該出現
"""


class TestKnownLimitations:
    def test_takes_the_section_until_the_separator(self):
        text = release_assets.known_limitations(README, REPO, TAG)
        assert text.startswith("目前是測試版：")
        assert "**兩項**" in text
        assert "不該出現" not in text and "---" not in text and "不相干" not in text

    def test_section_ends_at_the_next_heading_without_separator(self):
        readme = "## 已知限制\n\n- 一項\n\n## 下一節\n\n- 不該出現\n"
        assert release_assets.known_limitations(readme, REPO, TAG) == "- 一項"

    def test_relative_links_point_at_the_tag(self):
        text = release_assets.known_limitations(README, REPO, TAG)
        blob = f"https://github.com/{REPO}/blob/{TAG}"
        assert f"[資料與隱私]({blob}/README.md#-資料與隱私)" in text
        assert f"[ADR 0010]({blob}/docs/adr/0010-no-code-signing.md)" in text
        assert f"[本機]({blob}/tools/x.md)" in text
        assert "[Microsoft](https://learn.microsoft.com/x)" in text
        assert "<mailto:a@example.com>" in text

    def test_missing_section_fails(self):
        with pytest.raises(ValueError, match="找不到「## 已知限制」"):
            release_assets.known_limitations("## 安裝\n\n內容\n", REPO, TAG)

    def test_empty_section_fails(self):
        with pytest.raises(ValueError, match="是空的"):
            release_assets.known_limitations("## 🚧 已知限制\n\n---\n", REPO, TAG)

    def test_the_real_readme_has_the_section(self):
        # 改 README 的標題或刪掉這一節時在這裡紅燈，不要等到發測試版才失敗
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        text = release_assets.known_limitations(readme, REPO, TAG)
        assert "說話者編號" in text
        assert RELATIVE_LINK.findall(text) == []


CHANGES = "## What's Changed\n* 改了一件事 by @someone in https://github.com/o/r/pull/1\n"


class TestReleaseNotes:
    def _notes(self, stage: str = release_assets.PRERELEASE, changes: str = "") -> str:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        return release_assets.release_notes(TAG, REPO, readme, PINS, stage=stage, changes=changes)

    def test_prerelease_starts_with_the_testing_banner(self):
        notes = self._notes()
        assert notes.startswith("> **這是測試中的版本（預發布）**：還在跑發布前的固定流程")
        assert "標 **Latest** 的正式版" in notes
        assert "\n## 已知限制\n" in notes
        assert release_assets.body_problems(notes, release_assets.PRERELEASE) == []

    def test_official_has_no_banner(self):
        notes = self._notes(release_assets.OFFICIAL)
        assert notes.startswith("## 下載\n")
        assert "\n## 已知限制\n" in notes
        assert release_assets.body_problems(notes, release_assets.OFFICIAL) == []

    def test_failed_starts_with_do_not_use(self):
        notes = self._notes(release_assets.FAILED)
        assert notes.startswith("> **這一版沒有通過發布前的固定流程，請勿使用**")
        assert release_assets.body_problems(notes, release_assets.FAILED) == []

    def test_every_stage_tells_how_to_report_without_private_recordings(self):
        for stage in release_assets.STAGES:
            notes = self._notes(stage)
            assert "\n## 回報問題\n" in notes
            assert "不要附私人錄音或轉錄內容" in notes

    def test_changes_go_last(self):
        notes = self._notes(changes=CHANGES)
        assert notes.endswith(f"\n{CHANGES}")
        assert notes.index("## 已知限制") < notes.index("## What's Changed")

    def test_no_changes_no_trailing_section(self):
        assert self._notes(changes="  \n").endswith(release_assets.known_limitations(
            (ROOT / "README.md").read_text(encoding="utf-8"), REPO, TAG) + "\n")

    def test_names_every_asset(self):
        notes = self._notes()
        for name in EXPECTED:
            assert f"`{name}`" in notes or f"**`{name}`**" in notes

    def test_links_are_absolute_and_point_at_the_tag(self):
        notes = self._notes()
        assert RELATIVE_LINK.findall(notes) == []
        assert f"https://github.com/{REPO}/blob/{TAG}/README.md#-安裝" in notes

    def test_rejects_a_bad_tag(self):
        with pytest.raises(ValueError, match="不是發版的格式"):
            release_assets.release_notes("latest", REPO, README, PINS)


class TestBodyProblems:
    def test_needs_known_limitations(self):
        assert release_assets.body_problems("## 下載\n", release_assets.OFFICIAL) == ["release notes 沒有「已知限制」一節"]

    def test_banner_must_match_the_stage(self):
        prerelease = _body(release_assets.PRERELEASE)
        assert release_assets.body_problems(prerelease, release_assets.FAILED) == [
            "release notes 的第一段不是「這一版沒有通過發布前的固定流程，請勿使用」的提醒",
            "release notes 還有「這是測試中的版本（預發布）」的提醒",
        ]
        assert release_assets.body_problems(prerelease, release_assets.OFFICIAL) == [
            "release notes 還有「這是測試中的版本（預發布）」的提醒"]

    def test_missing_body(self):
        assert release_assets.body_problems(None, release_assets.OFFICIAL) == ["release 沒有說明"]


def _body(stage: str) -> str:
    banner = {release_assets.PRERELEASE: "> **這是測試中的版本（預發布）**：…\n\n",
              release_assets.FAILED: "> **這一版沒有通過發布前的固定流程，請勿使用**：…\n\n"}.get(stage, "")
    return f"{banner}## 下載\n\n## 已知限制\n\n- 一項\n\n## What's Changed\n"


def _release(directory: Path, *, draft: bool = True, stage: str = release_assets.PRERELEASE, **overrides) -> dict:
    """GitHub API 回傳的 release：附件都上傳完成，大小與 digest 和 directory 裡的相同。"""
    assets = [{"id": number, "name": name, "state": "uploaded", "size": (directory / name).stat().st_size,
               "digest": f"sha256:{_sha256((directory / name).read_bytes())}"}
              for number, name in enumerate(EXPECTED, 100)]
    release = {"id": 7, "tag_name": TAG, "draft": draft, "prerelease": stage != release_assets.OFFICIAL,
               "name": release_assets.title(TAG, stage), "body": _body(stage), "assets": assets}
    release.update(overrides)
    return release


class TestVerifyRelease:
    def test_matching_draft_passes(self, tmp_path):
        directory = _assets(tmp_path / "a")
        assert release_assets.verify_release(_release(directory), TAG, directory, EXPECTED, draft=True) == []

    def test_published_release_passes_after_publishing(self, tmp_path):
        directory = _assets(tmp_path / "a")
        release = _release(directory, draft=False)
        assert release_assets.verify_release(release, TAG, directory, EXPECTED, draft=False) == []

    def test_draft_state_must_match_the_step(self, tmp_path):
        directory = _assets(tmp_path / "a")
        assert release_assets.verify_release(_release(directory, draft=False), TAG, directory, EXPECTED,
                                             draft=True) == ["release 應該還是草稿，draft 是 False"]

    def test_must_be_a_testing_prerelease_for_this_tag(self, tmp_path):
        directory = _assets(tmp_path / "a")
        release = _release(directory, tag_name="v9.9.9.9", prerelease=False, name=f"Mimiji {TAG}", body="")
        assert release_assets.verify_release(release, TAG, directory, EXPECTED, draft=True) == [
            f"release 的 tag 是 v9.9.9.9，不是 {TAG}",
            "release 沒有標成 Pre-release（prerelease 是 False）",
            f"release 的標題是「Mimiji {TAG}」，應該是「Mimiji {TAG}（測試中）」",
            "release notes 沒有「已知限制」一節",
            "release notes 的第一段不是「這是測試中的版本（預發布）」的提醒",
        ]

    def test_official_stage_must_not_be_a_prerelease(self, tmp_path):
        directory = _assets(tmp_path / "a")
        release = _release(directory, draft=False, stage=release_assets.OFFICIAL, prerelease=True)
        assert release_assets.verify_release(release, TAG, directory, EXPECTED, draft=False,
                                             stage=release_assets.OFFICIAL) == [
            "release 還是 Pre-release（prerelease 是 True）"]

    def test_missing_and_extra_assets_fail(self, tmp_path):
        directory = _assets(tmp_path / "a")
        release = _release(directory)
        release["assets"] = [a for a in release["assets"] if a["name"] != PINS.ffmpeg_archive]
        release["assets"].append({"id": 1, "name": "notes.md", "state": "uploaded", "size": 1, "digest": None})
        assert release_assets.verify_release(release, TAG, directory, EXPECTED, draft=True) == [
            f"release 缺少附件：{PINS.ffmpeg_archive}", "release 多出附件：notes.md"]

    def test_unfinished_wrong_size_or_wrong_digest_fails(self, tmp_path):
        directory = _assets(tmp_path / "a")
        release = _release(directory)
        release["assets"][0]["state"] = "starter"
        release["assets"][1]["size"] = 1
        release["assets"][2]["digest"] = "sha256:" + "0" * 64
        assert release_assets.verify_release(release, TAG, directory, EXPECTED, draft=True) == [
            f"附件 {EXPECTED[0]} 沒有上傳完成（state 是 starter）",
            f"附件 {EXPECTED[1]} 的大小是 1，本機是 {(directory / EXPECTED[1]).stat().st_size}",
            f"附件 {EXPECTED[2]} 的 SHA-256 和本機不同（GitHub 算的是 sha256:{'0' * 64}）",
        ]

    def test_asset_without_digest_is_checked_by_size(self, tmp_path):
        directory = _assets(tmp_path / "a")
        release = _release(directory)
        release["assets"][0]["digest"] = None
        assert release_assets.verify_release(release, TAG, directory, EXPECTED, draft=True) == []


def _published(tag: str, *, prerelease: bool, draft: bool = False, name: str = "") -> dict:
    return {"tag_name": tag, "prerelease": prerelease, "draft": draft, "name": name}


RELEASES = [
    _published("v0.1.0", prerelease=True),  # 改版前的三段版本，以 Pre-release 發布
    _published("v0.2.1.315", prerelease=True),
    _published("v0.2.2.320", prerelease=False),
    _published("v0.2.3.330", prerelease=True),
    _published("v0.2.4.340", prerelease=True, draft=True),
    _published("nightly", prerelease=True),
]


class TestPreviousRelease:
    @pytest.mark.parametrize(("tag", "previous"), [
        ("v0.2.1.315", "v0.1.0"),
        ("v0.2.2.320", "v0.2.1.315"),
        ("v0.2.4.340", "v0.2.3.330"),  # 草稿不算
        ("v0.3.1.400", "v0.2.3.330"),
    ])
    def test_testing_versions_start_from_the_last_published_release(self, tag, previous):
        assert release_assets.previous_release(tag, RELEASES) == previous

    @pytest.mark.parametrize(("tag", "previous"), [
        ("v0.2.1.315", "v0.1.0"),  # 還沒有正式版：從改版前的 v0.1.0 算起
        ("v0.2.2.320", "v0.1.0"),
        ("v0.2.4.340", "v0.2.2.320"),
    ])
    def test_official_starts_from_the_last_official_release(self, tag, previous):
        assert release_assets.previous_release(tag, RELEASES, release_assets.OFFICIAL) == previous

    def test_nothing_earlier(self):
        assert release_assets.previous_release("v0.0.1.1", RELEASES) is None

    def test_orders_legacy_tags_before_the_same_minor(self):
        assert release_assets.release_key("v0.1.0") < release_assets.release_key("v0.1.0.1")
        assert release_assets.release_key("v0.1.9") < release_assets.release_key("v0.2.0.1")
        assert release_assets.release_key("nightly") is None


class TestPromotion:
    def _before(self, tmp_path) -> dict:
        return _release(_assets(tmp_path / "a"), draft=False)

    def _after(self, before: dict, stage: str, **overrides) -> dict:
        after = {**before, "prerelease": stage != release_assets.OFFICIAL, "name": release_assets.title(TAG, stage),
                 "body": _body(stage)}
        after.update(overrides)
        return after

    def test_testing_prerelease_can_be_promoted(self, tmp_path):
        before = self._before(tmp_path)
        for stage in (release_assets.OFFICIAL, release_assets.FAILED):
            assert release_assets.promotion_problems(TAG, before, RELEASES[:2], stage) == []

    def test_only_a_testing_prerelease_can_be_promoted(self, tmp_path):
        before = self._before(tmp_path)
        failed = {**before, "name": release_assets.title(TAG, release_assets.FAILED),
                  "body": _body(release_assets.FAILED)}
        problems = release_assets.promotion_problems(TAG, failed, RELEASES[:2], release_assets.OFFICIAL)
        assert problems[0] == (f"release 的標題是「Mimiji {TAG}（未通過，請勿使用）」，應該是「Mimiji {TAG}（測試中）」"
                               "：只有還在測試中的版本能轉正式版或標成未通過")
        official = {**before, "prerelease": False}
        assert release_assets.promotion_problems(TAG, official, RELEASES[:2], release_assets.FAILED)[0].startswith(
            "release 沒有標成 Pre-release")
        draft = {**before, "draft": True}
        assert release_assets.promotion_problems(TAG, draft, RELEASES[:2], release_assets.OFFICIAL) == [
            f"{TAG} 的 release 還是草稿，沒有公開過"]

    def test_latest_does_not_go_back_to_an_older_version(self, tmp_path):
        before = self._before(tmp_path)
        assert release_assets.promotion_problems(TAG, before, RELEASES, release_assets.OFFICIAL) == [
            f"已經有比 {TAG} 新的正式版：v0.2.2.320"]
        # 標成未通過不受影響
        assert release_assets.promotion_problems(TAG, before, RELEASES, release_assets.FAILED) == []

    def test_promoted_release_keeps_the_same_assets(self, tmp_path):
        before = self._before(tmp_path)
        after = self._after(before, release_assets.OFFICIAL)
        latest = {"tag_name": TAG}
        assert release_assets.verify_promotion(TAG, before, after, release_assets.OFFICIAL, latest) == []

    def test_changed_assets_fail(self, tmp_path):
        before = self._before(tmp_path)
        after = self._after(before, release_assets.OFFICIAL)
        after["assets"] = [{**after["assets"][0], "id": 999}, *after["assets"][1:]]
        assert release_assets.verify_promotion(TAG, before, after, release_assets.OFFICIAL, {"tag_name": TAG}) == [
            "release 的附件和轉之前不同：轉正式版不重建，附件要完全相同"]

    def test_official_must_be_latest(self, tmp_path):
        before = self._before(tmp_path)
        after = self._after(before, release_assets.OFFICIAL)
        assert release_assets.verify_promotion(TAG, before, after, release_assets.OFFICIAL,
                                               {"tag_name": "v0.1.0"}) == [f"現在的 Latest 是 v0.1.0，不是 {TAG}"]
        assert release_assets.verify_promotion(TAG, before, after, release_assets.OFFICIAL) == ["沒有查到現在的 Latest"]

    def test_failed_stays_a_prerelease_with_the_warning(self, tmp_path):
        before = self._before(tmp_path)
        after = self._after(before, release_assets.FAILED)
        assert release_assets.verify_promotion(TAG, before, after, release_assets.FAILED) == []
        wrong = self._after(before, release_assets.FAILED, prerelease=False, id=8)
        assert release_assets.verify_promotion(TAG, before, wrong, release_assets.FAILED) == [
            "改到的 release 是 8，不是 7", "release 沒有標成 Pre-release（prerelease 是 False）"]

    def test_testing_stage_is_not_a_promotion(self, tmp_path):
        with pytest.raises(ValueError, match="只能轉成正式版"):
            release_assets.promotion_problems(TAG, self._before(tmp_path), [], release_assets.PRERELEASE)


class TestCli:
    def test_check_fails_with_problems(self, tmp_path, capsys):
        directory = _assets(tmp_path / "a", release_assets.expected_assets("ci", PINS))
        (directory / "extra.txt").write_text("x", encoding="utf-8")
        assert release_assets.main(["check", "ci", str(directory)]) == 1
        assert "多出不該上傳的檔案：extra.txt" in capsys.readouterr().err

    def test_check_passes(self, tmp_path, capsys):
        directory = _assets(tmp_path / "a", release_assets.expected_assets("ci", PINS))
        assert release_assets.main(["check", "ci", str(directory)]) == 0
        assert "5 個附件都在" in capsys.readouterr().out

    def test_notes_writes_the_file(self, tmp_path):
        out = tmp_path / "notes.md"
        assert release_assets.main(["notes", TAG, REPO, str(out)]) == 0
        text = out.read_text(encoding="utf-8")
        assert text.startswith("> **這是測試中的版本（預發布）**")
        assert "## 已知限制" in text

    def test_official_notes_with_changes_from_another_readme(self, tmp_path):
        out, changes, readme = tmp_path / "notes.md", tmp_path / "changes.md", tmp_path / "README.md"
        changes.write_text(CHANGES, encoding="utf-8")
        readme.write_text(README, encoding="utf-8")
        args = ["notes", TAG, REPO, str(out), "--stage", "official", "--changes", str(changes), "--readme", str(readme)]
        assert release_assets.main(args) == 0
        text = out.read_text(encoding="utf-8")
        assert text.startswith("## 下載") and text.endswith(CHANGES)
        assert "目前是測試版：" in text  # 測試用的 README，不是 repo 的

    def test_title_stage(self, capsys):
        assert release_assets.main(["title", TAG, "--stage", "failed"]) == 0
        assert capsys.readouterr().out == f"Mimiji {TAG}（未通過，請勿使用）\n"

    def test_bad_tag_fails(self, capsys):
        assert release_assets.main(["title", "vfoo"]) == 1
        assert "不是發版的格式" in capsys.readouterr().err

    def test_previous_reads_paginated_releases(self, tmp_path, capsys):
        response = tmp_path / "releases.json"
        response.write_text(json.dumps([RELEASES[:3], RELEASES[3:]]), encoding="utf-8")  # gh api --paginate --slurp
        assert release_assets.main(["previous", "v0.2.4.340", str(response)]) == 0
        assert capsys.readouterr().out == "v0.2.3.330\n"
        assert release_assets.main(["previous", "v0.0.1.1", str(response)]) == 0
        assert capsys.readouterr().out == ""

    def test_promotion_commands(self, tmp_path, capsys):
        directory = _assets(tmp_path / "a")
        before, after, releases, latest = (tmp_path / name for name in
                                           ("before.json", "after.json", "releases.json", "latest.json"))
        release = _release(directory, draft=False)
        before.write_text(json.dumps(release), encoding="utf-8")
        releases.write_text(json.dumps([RELEASES[:2]]), encoding="utf-8")
        assert release_assets.main(["check-promotion", TAG, str(before), str(releases), "--stage", "official"]) == 0
        promoted = {**release, "prerelease": False, "name": release_assets.title(TAG, release_assets.OFFICIAL),
                    "body": _body(release_assets.OFFICIAL)}
        after.write_text(json.dumps(promoted), encoding="utf-8")
        latest.write_text(json.dumps({"tag_name": TAG}), encoding="utf-8")
        args = ["verify-promotion", TAG, str(before), str(after), "--stage", "official", "--latest", str(latest)]
        assert release_assets.main(args) == 0
        assert "是現在的 Latest" in capsys.readouterr().out
        # 轉過之後不能再轉一次
        assert release_assets.main(["check-promotion", TAG, str(after), str(releases), "--stage", "official"]) == 1
        assert "只有還在測試中的版本" in capsys.readouterr().err

    def test_verify_release_reads_the_api_response(self, tmp_path):
        directory = _assets(tmp_path / "a")
        response = tmp_path / "release.json"
        response.write_text(json.dumps(_release(directory)), encoding="utf-8")
        assert release_assets.main(["verify-release", TAG, str(directory), str(response), "--draft"]) == 0
        assert release_assets.main(["verify-release", TAG, str(directory), str(response), "--published"]) == 1
