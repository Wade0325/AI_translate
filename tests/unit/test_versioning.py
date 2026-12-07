"""tools/versioning.py：版本號 vA.B.C.N 的算法、合併時要補打的 tag、包版的版本號（ADR 0012）。

真的建 tag 要在 GitHub 上跑（tag-main.yml 與 release.yml）；這裡用暫存的 git repo 與假的 gh api 測判斷本身：
N 只算 main 上的 commit、C 只看比它早的包版、中途失敗時從舊的補起、重新執行不重複建 tag、包版沒做完時沿用
同一個版本號、GitHub 不讓內建權杖建的舊 commit 留空號。
"""
import json
import subprocess
from pathlib import Path

import pytest

from tools import versioning
from tools.versioning import Tag, Version

BASE = (0, 2)


def _chain(length: int) -> list[str]:
    """假的 first-parent 鏈：最新的在前面，第 i 個 commit 叫 c<i>（N = i）。"""
    return [f"c{number}" for number in range(length, 0, -1)]


def _commit_tag(number: int, package: int = 0, base=BASE) -> Tag:
    version = Version(*base, package, number)
    return Tag(str(version), version, f"c{number}", annotated=False)


def _package_tag(number: int, package: int, base=BASE) -> Tag:
    version = Version(*base, package, number)
    return Tag(str(version), version, f"c{number}", annotated=True)


class TestVersion:
    @pytest.mark.parametrize("text", ["v0.2.1.315", "v0.2.0.0", "v1.0.0.400", "v10.20.30.65534"])
    def test_parses_and_prints_four_numbers(self, text):
        version = Version.parse(text)
        assert version is not None
        assert str(version) == text

    @pytest.mark.parametrize("text", ["v0.1.0", "v0.2.1", "0.2.1.315", "v0.2.1.315-rc.1", "v0.02.1.315",
                                      "v0.2.1.315 ", "V0.2.1.315", "v0.2.1.3.4", "v０.2.1.315", "vfoo"])
    def test_other_names_are_not_versions(self, text):
        assert Version.parse(text) is None

    def test_orders_by_a_b_c_then_n(self):
        assert Version(0, 2, 1, 315) < Version(0, 2, 1, 316) < Version(0, 2, 2, 300) < Version(0, 3, 0, 1)

    def test_base(self):
        assert versioning.parse_base("0.2") == (0, 2)
        assert versioning.parse_base(versioning.BASE) >= (0, 2)
        for text in ("0.2.1", "v0.2", "02.1", "0"):
            with pytest.raises(ValueError, match="不是 A.B"):
                versioning.parse_base(text)


class TestCommitVersion:
    def test_c_is_zero_before_any_package(self):
        assert versioning.commit_version(BASE, 320, []) == Version(0, 2, 0, 320)

    def test_only_earlier_packages_of_the_same_base_count(self):
        tags = [_package_tag(316, 1), _package_tag(318, 2), _package_tag(310, 7, base=(0, 1)), _commit_tag(317, 9)]
        assert versioning.commit_version(BASE, 316, tags) == Version(0, 2, 0, 316)  # 同一個 commit 的包版不算
        assert versioning.commit_version(BASE, 317, tags) == Version(0, 2, 1, 317)
        assert versioning.commit_version(BASE, 319, tags) == Version(0, 2, 2, 319)

    def test_numbers_too_large_for_the_exe_fail(self):
        with pytest.raises(ValueError, match="超過 65534"):
            versioning.commit_version(BASE, 65535, [])


class TestPlanCommitTags:
    def test_first_run_starts_at_the_first_number(self):
        plan = versioning.plan_commit_tags(_chain(317), [], BASE, first=315)
        assert plan == [("c315", Version(0, 2, 0, 315)), ("c316", Version(0, 2, 0, 316)),
                        ("c317", Version(0, 2, 0, 317))]

    def test_fills_the_gap_since_the_newest_commit_tag_oldest_first(self):
        tags = [_commit_tag(315), _commit_tag(316)]
        plan = versioning.plan_commit_tags(_chain(319), tags, BASE, first=315)
        assert plan == [("c317", Version(0, 2, 0, 317)), ("c318", Version(0, 2, 0, 318)),
                        ("c319", Version(0, 2, 0, 319))]

    def test_nothing_to_do_when_the_head_has_its_tag(self):
        tags = [_commit_tag(316)]
        assert versioning.plan_commit_tags(_chain(316), tags, BASE, first=315) == []

    def test_does_not_go_back_past_the_first_number(self):
        assert versioning.plan_commit_tags(_chain(314), [], BASE, first=315) == []

    def test_commits_after_a_package_get_the_new_c(self):
        # 第 316 個 commit 包成 v0.2.1.316：它自己的 commit tag 還是 C=0，之後的才是 C=1
        tags = [_commit_tag(315), _package_tag(316, 1)]
        plan = versioning.plan_commit_tags(_chain(318), tags, BASE, first=315)
        assert plan == [("c316", Version(0, 2, 0, 316)), ("c317", Version(0, 2, 1, 317)),
                        ("c318", Version(0, 2, 1, 318))]

    def test_a_package_tag_is_not_a_commit_tag(self):
        tags = [_commit_tag(315), _package_tag(316, 1)]
        plan = versioning.plan_commit_tags(_chain(316), tags, BASE, first=315)
        assert plan == [("c316", Version(0, 2, 0, 316))]

    def test_a_tag_whose_n_is_not_its_position_does_not_count(self):
        wrong = Tag("v0.2.0.999", Version(0, 2, 0, 999), "c316", annotated=False)
        plan = versioning.plan_commit_tags(_chain(316), [_commit_tag(315), wrong], BASE, first=315)
        assert plan == [("c316", Version(0, 2, 0, 316))]

    def test_new_base_starts_c_at_zero(self):
        tags = [_commit_tag(315), _package_tag(316, 1), _commit_tag(317, 1)]
        plan = versioning.plan_commit_tags(_chain(318), tags, (0, 3), first=315)
        assert plan == [("c318", Version(0, 3, 0, 318))]

    def test_base_cannot_go_back(self):
        with pytest.raises(ValueError, match="版本號不能倒退"):
            versioning.plan_commit_tags(_chain(318), [_commit_tag(317, base=(0, 3))], BASE, first=315)

    def test_name_taken_by_another_commit_fails(self):
        clash = Tag("v0.2.0.316", Version(0, 2, 0, 316), "elsewhere", annotated=False)
        with pytest.raises(ValueError, match="已經存在，指向 elsewhere"):
            versioning.plan_commit_tags(_chain(316), [_commit_tag(315), clash], BASE, first=315)


class TestPlanPackage:
    def test_first_package_of_a_base_is_c_1(self):
        tags = [_commit_tag(315), _commit_tag(316)]
        assert versioning.plan_package(_chain(316), tags, BASE) == (Version(0, 2, 1, 316), False)

    def test_c_goes_up_from_the_largest_package_of_the_base(self):
        tags = [_package_tag(310, 4, base=(0, 1)), _package_tag(316, 1), _package_tag(318, 2), _commit_tag(320, 2)]
        assert versioning.plan_package(_chain(320), tags, BASE) == (Version(0, 2, 3, 320), False)

    def test_unfinished_package_of_this_commit_is_reused(self):
        tags = [_commit_tag(316), _package_tag(316, 1)]
        assert versioning.plan_package(_chain(316), tags, BASE, released=["v0.1.0"]) == (Version(0, 2, 1, 316), True)

    def test_released_package_of_this_commit_is_not_repeated(self):
        tags = [_commit_tag(316), _package_tag(316, 1)]
        with pytest.raises(ValueError, match="已經包過版：v0.2.1.316 已經有 Release"):
            versioning.plan_package(_chain(316), tags, BASE, released=["v0.2.1.316"])

    def test_an_abandoned_package_on_another_commit_uses_up_its_c(self):
        tags = [_package_tag(316, 1), _commit_tag(317, 1)]
        assert versioning.plan_package(_chain(317), tags, BASE) == (Version(0, 2, 2, 317), False)

    def test_base_cannot_go_back(self):
        with pytest.raises(ValueError, match="版本號不能倒退"):
            versioning.plan_package(_chain(320), [_package_tag(318, 1, base=(1, 0))], BASE)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                           "-c", "tag.gpgsign=false", *args],
                          cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


@pytest.fixture
def repo(tmp_path) -> Path:
    """main 有 4 個 commit：兩個直接的、一個合併了有 2 個 commit 的 PR、再一個直接的。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "-c", "init.defaultBranch=main", "init", "-q")
    for name in ("one", "two"):
        (repo / f"{name}.txt").write_text(name, encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", name)
    _git(repo, "checkout", "-q", "-b", "feature")
    for name in ("pr-a", "pr-b"):
        (repo / f"{name}.txt").write_text(name, encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", name)
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge PR", "feature")
    (repo / "four.txt").write_text("four", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "four")
    return repo


def _commit(repo: Path, name: str, text: str) -> str:
    """在 main 上加一個改了 name 這個檔的 commit，回傳它的 SHA。"""
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", f"改 {name}")
    return _git(repo, "rev-parse", "HEAD")


WORKFLOW = ".github/workflows/ci.yml"


def _runner(repo: Path):
    def run(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                              encoding="utf-8").stdout
    return run


class TestGit:
    def test_n_counts_only_commits_on_main(self, repo):
        chain = versioning.first_parents("HEAD", _runner(repo))
        assert len(chain) == 4  # PR 裡的兩個 commit 不算
        assert chain[0] == _git(repo, "rev-parse", "HEAD")
        assert chain[1] == _git(repo, "rev-parse", "HEAD~1")  # 合併的 commit
        assert chain[2] == _git(repo, "rev-parse", "HEAD~2")  # 合併前的 main

    def test_reads_both_kinds_of_tags_and_skips_others(self, repo):
        head, merge = _git(repo, "rev-parse", "HEAD"), _git(repo, "rev-parse", "HEAD~1")
        _git(repo, "tag", "v0.2.0.3", merge)
        _git(repo, "tag", "-a", "-m", "包版", "v0.2.1.3", merge)
        _git(repo, "tag", "v0.2.1.4", head)
        _git(repo, "tag", "v0.1.0", head)  # 舊的三段 tag
        _git(repo, "tag", "v0.2.9.9", "HEAD^{tree}")  # 指向 tree，不是這裡建的
        tags = sorted(versioning.read_tags(_runner(repo)), key=lambda tag: tag.name)
        assert tags == [Tag("v0.2.0.3", Version(0, 2, 0, 3), merge, annotated=False),
                        Tag("v0.2.1.3", Version(0, 2, 1, 3), merge, annotated=True),
                        Tag("v0.2.1.4", Version(0, 2, 1, 4), head, annotated=False)]

    def test_workflow_changes_lists_only_files_under_github_workflows(self, repo):
        run = _runner(repo)
        before = _git(repo, "rev-parse", "HEAD")
        added = _commit(repo, WORKFLOW, "on: push\n")
        assert versioning.workflow_changes(before, added, run) == [WORKFLOW]  # 新增的也算
        other = _commit(repo, ".github/actionlint.yaml", "x\n")  # .github 底下、workflows 以外的不算
        assert versioning.workflow_changes(added, other, run) == []
        changed = _commit(repo, WORKFLOW, "on: pull_request\n")
        assert versioning.workflow_changes(before, changed, run) == [WORKFLOW]
        assert versioning.workflow_changes(changed, changed, run) == []


class FakeApi:
    """假的 gh api：記下每次呼叫；refs 裡已經有的 tag 再建一次時失敗（GitHub 回 422）。"""

    def __init__(self, existing: dict[str, str] | None = None, fail_lookup: bool = False, blocked: bool = False,
                 forbidden: set[str] | None = None):
        self.calls: list[tuple[str, ...]] = []
        self.refs = dict(existing or {})  # tag 名稱 → 它指向的 commit
        self.objects: dict[str, str] = {}  # annotated tag 物件 → 它標的 commit
        self.fail_lookup = fail_lookup
        self.blocked = blocked  # 「v* tag」規則還限制建立
        # GitHub 不讓內建權杖在這些 commit 上建 tag（workflow 和 main 最新的不同）；比規則先查（2026-12-07 實際的順序）
        self.forbidden = set(forbidden or ())

    def __call__(self, *args: str) -> str:
        self.calls.append(args)
        fields = dict(arg.split("=", 1) for arg in args if "=" in arg and not arg.startswith("repos/"))
        if args[:3] == ("--method", "POST", "repos/o/r/git/tags"):
            sha = f"tagobj-{fields['tag']}"
            self.objects[sha] = fields["object"]
            return json.dumps({"sha": sha})
        if args[:3] == ("--method", "POST", "repos/o/r/git/refs"):
            name = fields["ref"].removeprefix("refs/tags/")
            if self.objects.get(fields["sha"], fields["sha"]) in self.forbidden:
                raise versioning.ApiError("gh: Resource not accessible by integration (HTTP 403)")
            if self.blocked:
                raise versioning.ApiError("gh: Reference update failed (HTTP 422)")
            if name in self.refs:
                raise versioning.ApiError("gh: Reference already exists (HTTP 422)")
            self.refs[name] = self.objects.get(fields["sha"], fields["sha"])
            return "{}"
        if args[0].startswith("repos/o/r/commits/tags/"):
            name = args[0].removeprefix("repos/o/r/commits/tags/")
            if self.fail_lookup or name not in self.refs:
                raise versioning.ApiError("gh: Not Found (HTTP 404)")
            return json.dumps({"sha": self.refs[name]})
        raise AssertionError(f"沒預期的呼叫：{args}")


class TestCreateTag:
    def test_commit_tag_is_a_lightweight_ref(self):
        api = FakeApi()
        assert versioning.create_tag(api, "o/r", "v0.2.0.316", "c316") is True
        assert api.calls == [("--method", "POST", "repos/o/r/git/refs", "-f", "ref=refs/tags/v0.2.0.316",
                              "-f", "sha=c316")]

    def test_package_tag_is_annotated(self):
        api = FakeApi()
        assert versioning.create_tag(api, "o/r", "v0.2.1.316", "c316", message="包版") is True
        assert api.calls[0][:3] == ("--method", "POST", "repos/o/r/git/tags")
        assert "message=包版" in api.calls[0] and "object=c316" in api.calls[0] and "type=commit" in api.calls[0]
        assert "-f" in api.calls[0] and f"tagger[name]={versioning.TAGGER_NAME}" in api.calls[0]
        assert api.calls[1] == ("--method", "POST", "repos/o/r/git/refs", "-f", "ref=refs/tags/v0.2.1.316",
                                "-f", "sha=tagobj-v0.2.1.316")
        assert api.refs == {"v0.2.1.316": "c316"}

    def test_existing_tag_on_the_same_commit_is_fine(self):
        api = FakeApi({"v0.2.0.316": "c316"})
        assert versioning.create_tag(api, "o/r", "v0.2.0.316", "c316") is False

    def test_existing_tag_on_another_commit_fails(self):
        api = FakeApi({"v0.2.0.316": "c999"})
        with pytest.raises(ValueError, match="已經存在，指向 c999，不是 c316"):
            versioning.create_tag(api, "o/r", "v0.2.0.316", "c316")

    def test_other_errors_are_reported(self):
        api = FakeApi({"v0.2.0.316": "c316"}, fail_lookup=True)
        with pytest.raises(ValueError, match="建 tag v0.2.0.316 失敗：gh: Reference already exists") as error:
            versioning.create_tag(api, "o/r", "v0.2.0.316", "c316")
        assert "Restrict creations" not in str(error.value)

    def test_a_ruleset_that_still_restricts_creation_says_what_to_change(self):
        # #390 合併時的第一次執行：規則還限制建立，GitHub 回「Reference update failed」
        api = FakeApi(blocked=True)
        with pytest.raises(ValueError) as error:
            versioning.create_tag(api, "o/r", "v0.2.0.315", "c315")
        assert str(error.value).startswith("建 tag v0.2.0.315 失敗：gh: Reference update failed (HTTP 422)。")
        assert "取消勾選 Restrict creations" in str(error.value)

    def test_refused_by_github_says_why(self):
        # #391 合併後的執行：第 315 個 commit 的 workflow 和 main 最新的不同，GitHub 回 403
        api = FakeApi(forbidden={"c315"}, blocked=True)
        with pytest.raises(versioning.TagForbidden) as error:
            versioning.create_tag(api, "o/r", "v0.2.0.315", "c315")
        assert str(error.value).startswith(
            "建 tag v0.2.0.315 失敗：gh: Resource not accessible by integration (HTTP 403)。")
        assert ".github/workflows 和 main 最新的 commit 不同" in str(error.value)
        assert "Restrict creations" not in str(error.value)

    def test_refused_but_the_tag_is_already_there(self):
        # 不知道 GitHub 先查權限還是先查 tag 在不在：已經指向同一個 commit 就算建好了
        api = FakeApi({"v0.2.0.315": "c315"}, forbidden={"c315"})
        assert versioning.create_tag(api, "o/r", "v0.2.0.315", "c315") is False


class TestTagPackage:
    URL = "https://github.com/o/r/actions/runs/1"

    def test_creates_the_planned_package_tag_with_the_run_url(self):
        api = FakeApi()
        tags = [_commit_tag(316)]
        assert versioning.tag_package(api, "o/r", _chain(316), tags, BASE, "v0.2.1.316", self.URL) is True
        assert api.refs == {"v0.2.1.316": "c316"}
        assert f"message=包版：Mimiji v0.2.1.316\n\n由「發測試版」建立：{self.URL}" in api.calls[0]

    def test_rerun_after_the_tag_exists_creates_nothing(self):
        api = FakeApi()
        tags = [_commit_tag(316), _package_tag(316, 1)]
        assert versioning.tag_package(api, "o/r", _chain(316), tags, BASE, "v0.2.1.316", self.URL) is False
        assert api.calls == []

    def test_existing_name_that_is_not_this_package_fails(self):
        tags = [Tag("v0.2.1.316", Version(0, 2, 1, 316), "c316", annotated=False)]
        with pytest.raises(ValueError, match="不是 c316 的包版 tag"):
            versioning.tag_package(FakeApi(), "o/r", _chain(316), tags, BASE, "v0.2.1.316", self.URL)

    def test_refused_package_tag_says_to_press_again_on_the_latest_main(self):
        # 按下之後、建 tag 之前，main 又合併了改 workflow 的 PR
        api = FakeApi(forbidden={"c316"})
        with pytest.raises(ValueError) as error:
            versioning.tag_package(api, "o/r", _chain(316), [_commit_tag(316)], BASE, "v0.2.1.316", self.URL)
        assert "Resource not accessible by integration" in str(error.value)
        assert str(error.value).endswith("。在最新的 main 上重新按一次「發測試版」")
        assert not isinstance(error.value, versioning.TagForbidden)
        assert api.refs == {}

    def test_stale_version_fails(self):
        # version job 算完之後又包過版（例如很久以後才重新執行）：不建一個 C 重複的 tag
        tags = [_package_tag(315, 1)]
        with pytest.raises(ValueError, match="現在算出的版本號是 v0.2.2.316，不是 v0.2.1.316"):
            versioning.tag_package(FakeApi(), "o/r", _chain(316), tags, BASE, "v0.2.1.316", self.URL)


class TestCli:
    def test_lists_missing_commit_tags(self, repo, monkeypatch, capsys):
        monkeypatch.setattr(versioning, "FIRST_NUMBER", 3)
        assert versioning.main(["commit-tags", "HEAD"], run=_runner(repo)) == 0
        merge, head = _git(repo, "rev-parse", "HEAD~1"), _git(repo, "rev-parse", "HEAD")
        assert capsys.readouterr().out == f"{merge}\tv0.2.0.3\n{head}\tv0.2.0.4\n"

    def test_creates_commit_tags(self, repo, monkeypatch, capsys):
        monkeypatch.setattr(versioning, "FIRST_NUMBER", 4)
        api = FakeApi()
        assert versioning.main(["commit-tags", "HEAD", "--create", "--repo", "o/r"], run=_runner(repo), api=api) == 0
        head = _git(repo, "rev-parse", "HEAD")
        assert api.refs == {"v0.2.0.4": head}
        assert capsys.readouterr().out == f"{head}\tv0.2.0.4\t建立\n"

    def test_a_commit_refused_after_a_workflow_change_is_left_as_a_gap(self, repo, monkeypatch, capsys):
        # 第 4 個 commit 的 tag 沒打成，之後合併了改 workflow 的第 5 個：GitHub 不讓內建權杖在第 4 個上建 tag
        monkeypatch.setattr(versioning, "FIRST_NUMBER", 4)
        old = _git(repo, "rev-parse", "HEAD")
        head = _commit(repo, WORKFLOW, "on: push\n")
        api = FakeApi(forbidden={old})
        assert versioning.main(["commit-tags", "HEAD", "--create", "--repo", "o/r"], run=_runner(repo), api=api) == 0
        assert api.refs == {"v0.2.0.5": head}
        out = capsys.readouterr().out.splitlines()
        assert out == [f"{old}\tv0.2.0.4\t留空號", versioning.gap_warning(Version(0, 2, 0, 4), [WORKFLOW]),
                       f"{head}\tv0.2.0.5\t建立"]

    def test_gap_warning_is_a_github_workflow_command(self):
        line = versioning.gap_warning(Version(0, 2, 0, 315), [".github/workflows/first-launch.yml",
                                                               ".github/workflows/release.yml"])
        command, title_and_message = line.split(" ", 1)
        assert command == "::warning"
        title, message = title_and_message.removeprefix("title=").split("::", 1)
        assert title == "留空號 v0.2.0.315"  # 屬性裡不能有半形的逗號與冒號
        assert "（first-launch.yml、release.yml）" in message
        assert not any(char in line for char in "%\r\n")  # 這些要跳脫，不要出現

    @pytest.mark.parametrize("which", ["same-workflows", "head"])
    def test_refusals_that_a_gap_cannot_explain_stop(self, repo, monkeypatch, capsys, which):
        # 拒絕的 commit 的 workflow 和這次合併的一樣（含它就是這次合併的）：例如權限被拿掉，停下來
        monkeypatch.setattr(versioning, "FIRST_NUMBER", 4)
        old = _git(repo, "rev-parse", "HEAD")
        head = _commit(repo, "five.txt", "five")
        refused, name = (old, "v0.2.0.4") if which == "same-workflows" else (head, "v0.2.0.5")
        api = FakeApi(forbidden={refused})
        assert versioning.main(["commit-tags", "HEAD", "--create", "--repo", "o/r"], run=_runner(repo), api=api) == 1
        assert f"失敗：建 tag {name} 失敗：gh: Resource not accessible by integration" in capsys.readouterr().err
        assert head not in api.refs.values()

    def test_other_errors_after_a_gap_still_stop(self, repo, monkeypatch, capsys):
        # 這個 PR 合併時的情形：第 315 個留空號，第 316 個被還限制建立的規則擋下，要改設定再重新執行
        monkeypatch.setattr(versioning, "FIRST_NUMBER", 4)
        old = _git(repo, "rev-parse", "HEAD")
        _commit(repo, WORKFLOW, "on: push\n")
        api = FakeApi(forbidden={old}, blocked=True)
        assert versioning.main(["commit-tags", "HEAD", "--create", "--repo", "o/r"], run=_runner(repo), api=api) == 1
        captured = capsys.readouterr()
        assert captured.out.startswith(f"{old}\tv0.2.0.4\t留空號\n")
        assert "失敗：建 tag v0.2.0.5 失敗：gh: Reference update failed" in captured.err
        assert "取消勾選 Restrict creations" in captured.err

    def test_create_needs_the_repo(self, repo, capsys):
        assert versioning.main(["commit-tags", "HEAD", "--create"], run=_runner(repo)) == 1
        assert "--repo" in capsys.readouterr().err

    def test_package_prints_outputs_for_github(self, repo, tmp_path, capsys):
        merge = _git(repo, "rev-parse", "HEAD~1")
        _git(repo, "tag", "-a", "-m", "包版", "v0.2.1.3", merge)
        released = tmp_path / "released.txt"
        released.write_text("v0.1.0\nv0.2.1.3\n", encoding="utf-8")
        assert versioning.main(["package", "HEAD", "--released", str(released)], run=_runner(repo)) == 0
        assert capsys.readouterr().out == "version=v0.2.2.4\nexisting=false\n"

    def test_package_refuses_a_released_commit(self, repo, tmp_path, capsys):
        _git(repo, "tag", "-a", "-m", "包版", "v0.2.1.4", "HEAD")
        released = tmp_path / "released.txt"
        released.write_text("v0.2.1.4\n", encoding="utf-8")
        assert versioning.main(["package", "HEAD", "--released", str(released)], run=_runner(repo)) == 1
        assert "已經包過版" in capsys.readouterr().err

    def test_package_tag(self, repo, capsys):
        api = FakeApi()
        url = "https://github.com/o/r/actions/runs/1"
        args = ["package-tag", "v0.2.1.4", "HEAD", "--repo", "o/r", "--run-url", url]
        assert versioning.main(args, run=_runner(repo), api=api) == 0
        head = _git(repo, "rev-parse", "HEAD")
        assert api.refs == {"v0.2.1.4": head}
        assert capsys.readouterr().out == f"v0.2.1.4：建立包版 tag，指向 {head}\n"
