"""發測試版（release.yml）、轉正式版（promote.yml）、合併時打 tag（tag-main.yml）與乾淨 Windows 首次啟動
（first-launch.yml）的結構（#278、ADR 0012）。

這幾個 workflow 要在 GitHub 上按按鈕或合併到 main 才跑得到；這裡守住改 workflow 時最容易不小心弄壞的幾件事：
- 只能手動觸發（推 tag 不會發布），只從 main 發（試跑可以選其他分支）；同一時間只跑一次。
- 能寫的 job 只有建 tag、發布與轉正式版的那幾個，它們不執行建置或第三方套件（npm 套件與建置腳本在唯讀的 job）。
- 發布的 job 依序：檢查附件 → 確認 tag → 建草稿 → 上傳 → 確認草稿上的附件 → 公開；失敗時刪掉這次建的草稿，
  tag 不動。試跑時不建 tag、不發布。
- 建置用的映像、zip 的名稱與附件的檢查，和 ci.yml 的 portable job 每個 PR 跑的相同。
- 發版時呼叫的 CI 和合併到 main 的 CI 不會互相取消。
- 首次啟動測的是同一次執行建好的附件（或已經發布的 Release），只有讀取權限，使用者填的版本號不直接寫進指令。
"""
from pathlib import Path

import yaml

from tools import portable_zip

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


RELEASE = _workflow("release.yml")
PROMOTE = _workflow("promote.yml")
TAG_MAIN = _workflow("tag-main.yml")
FIRST_LAUNCH = _workflow("first-launch.yml")
CI = _workflow("ci.yml")
JOBS = RELEASE["jobs"]


def _triggers(workflow: dict) -> dict:
    # PyYAML 把 on: 讀成 True（YAML 1.1 的布林值）
    return workflow[True]


def _steps(job: str, jobs: dict = JOBS) -> list[dict]:
    return jobs[job]["steps"]


def _runs(job: str, jobs: dict = JOBS) -> list[str]:
    return [step["run"] for step in _steps(job, jobs) if "run" in step]


def _writers(workflow: dict) -> list[str]:
    return [name for name, job in workflow["jobs"].items() if "write" in (job.get("permissions") or {}).values()]


class TestRelease:
    def test_only_a_button_publishes(self):
        # 推 tag 不再發布：commit 的 tag 每次合併都會建
        assert list(_triggers(RELEASE)) == ["workflow_dispatch"]
        dry_run = _triggers(RELEASE)["workflow_dispatch"]["inputs"]["dry_run"]
        assert dry_run["type"] == "boolean" and dry_run["default"] is False

    def test_one_release_at_a_time(self):
        assert RELEASE["concurrency"] == {"group": "release", "cancel-in-progress": False}
        assert PROMOTE["concurrency"] == RELEASE["concurrency"]

    def test_only_from_main_except_dry_runs(self):
        guard = _steps("version")[0]
        assert guard["env"] == {"REF": "${{ github.ref }}", "DRY_RUN": "${{ inputs.dry_run }}"}
        assert '[ "$REF" != "refs/heads/main" ] && [ "$DRY_RUN" != "true" ]' in guard["run"]
        assert "exit 1" in guard["run"]

    def test_permissions_are_granted_per_job_and_only_tag_and_publish_can_write(self):
        assert RELEASE["permissions"] == {}
        assert JOBS["version"]["permissions"] == {"contents": "read"}
        assert JOBS["tag"]["permissions"] == {"contents": "write"}
        assert JOBS["ci"]["permissions"] == {"contents": "read", "pull-requests": "read"}
        assert JOBS["build"]["permissions"] == {"contents": "read"}
        assert JOBS["publish"]["permissions"] == {"contents": "write"}
        assert JOBS["first-launch"]["permissions"] == {"contents": "read"}
        assert _writers(RELEASE) == ["tag", "publish"]

    def test_jobs_run_in_order_and_dry_run_skips_tag_and_publish(self):
        assert JOBS["tag"]["needs"] == "version"
        assert JOBS["tag"]["if"] == "${{ !inputs.dry_run }}"
        assert JOBS["build"]["needs"] == ["version", "ci"]
        # 試跑時 tag 被跳過，publish 跟著跳過（needs 裡的 job 被跳過時，沒有 if 的 job 也跳過）
        assert JOBS["publish"]["needs"] == ["version", "tag", "build"]
        assert "if" not in JOBS["publish"]
        # 首次啟動只等 build：不擋 publish，試跑時一樣跑
        assert JOBS["first-launch"]["needs"] == ["version", "build"]
        assert "if" not in JOBS["first-launch"]

    def test_every_job_uses_the_version_the_version_job_computed(self):
        assert JOBS["version"]["outputs"]["version"] == "${{ steps.version.outputs.version }}"
        tag_step = _steps("tag")[-1]
        assert tag_step["env"]["TAG"] == "${{ needs.version.outputs.version }}"
        assert JOBS["build"]["env"]["TAG"] == "${{ needs.version.outputs.version }}"
        assert JOBS["publish"]["env"]["TAG"] == "${{ needs.version.outputs.version }}"
        version_run = _steps("version")[-1]["run"]
        assert 'python3 -m tools.versioning package "$GITHUB_SHA" --released' in version_run
        assert '>> "$GITHUB_OUTPUT"' in version_run
        assert 'python3 -m tools.versioning package-tag "$TAG" "$GITHUB_SHA"' in tag_step["run"]

    def test_version_and_tag_jobs_see_the_whole_history(self):
        for job in ("version", "tag"):
            checkout = next(step for step in _steps(job) if step.get("uses", "").startswith("actions/checkout@"))
            assert checkout["with"]["fetch-depth"] == 0

    def test_writers_run_no_build_or_third_party_code(self):
        for job, allowed in (("tag", ["actions/checkout"]), ("publish", ["actions/checkout", "actions/download-artifact"])):
            actions = [step["uses"].split("@")[0] for step in _steps(job) if "uses" in step]
            assert actions == allowed
            for run in _runs(job):
                assert "npm" not in run and "build_release" not in run and "pip install" not in run

    def test_publish_drafts_verifies_then_publishes_and_cleans_up_on_failure(self):
        ids = [step.get("id") for step in _steps("publish") if "run" in step]
        assert ids == ["check", "tag-commit", "unique", "draft", "upload", "verify", "publish", "cleanup"]
        steps = {step.get("id"): step for step in _steps("publish")}
        assert "-F draft=true -F prerelease=true" in steps["draft"]["run"]
        assert "releases/generate-notes" in steps["draft"]["run"]
        assert 'python3 -m tools.release_assets previous "$TAG"' in steps["draft"]["run"]
        assert "verify-release" in steps["verify"]["run"] and "--draft" in steps["verify"]["run"]
        assert "-F draft=false" in steps["publish"]["run"] and "--published" in steps["publish"]["run"]
        # Pre-release 不能是 Latest：發測試版不碰 make_latest
        assert all("make_latest" not in run for run in _runs("publish"))
        cleanup = steps["cleanup"]
        assert cleanup["if"] == "${{ (failure() || cancelled()) && steps.unique.outcome == 'success' }}"
        # 只刪草稿，不刪 tag（gh release delete --cleanup-tag 之類）
        assert '[ "$draft" = "true" ]' in cleanup["run"]
        assert "--method DELETE \"repos/$GH_REPO/releases/$id\"" in cleanup["run"]
        assert "cleanup-tag" not in cleanup["run"] and "git/refs" not in cleanup["run"]

    def test_publish_checks_the_tag_points_at_the_build(self):
        steps = {step.get("id"): step for step in _steps("publish")}
        assert 'gh api "repos/$GH_REPO/commits/tags/$TAG"' in steps["tag-commit"]["run"]
        assert '[ "$commit" != "$GITHUB_SHA" ]' in steps["tag-commit"]["run"]

    def test_publish_uses_the_artifact_build_uploaded(self):
        upload = next(step for step in _steps("build") if step.get("uses", "").startswith("actions/upload-artifact@"))
        download = next(step for step in _steps("publish")
                        if step.get("uses", "").startswith("actions/download-artifact@"))
        assert upload["with"]["name"] == download["with"]["name"]
        assert upload["with"]["path"] == "build/release-assets/"
        assert upload["with"]["if-no-files-found"] == "error"

    def test_build_matches_the_portable_job_every_pr_runs(self):
        portable = CI["jobs"]["portable"]
        assert JOBS["build"]["runs-on"] == portable["runs-on"]
        runs = _runs("build")
        assert '.\\build_release.ps1 -Version "$env:TAG" -SkipFrontend' in runs
        assert f'python tools/portable_zip.py check "build/{portable_zip.PRODUCT}-$env:TAG-win64.zip"' in runs
        assert 'python -m tools.release_assets prepare "$env:TAG" build/release-assets' in runs
        assert 'python -m tools.release_assets check "$env:TAG" build/release-assets' in runs
        portable_runs = [step["run"] for step in portable["steps"] if "run" in step]
        assert "python -m tools.release_assets prepare ci build/release-assets" in portable_runs
        assert "python -m tools.release_assets check ci build/release-assets" in portable_runs

    def test_build_checks_the_version_before_building(self):
        names = [step.get("name") for step in _steps("build")]
        assert names.index("檢查版本號的格式") < names.index("Build release package")

    def test_checkouts_do_not_keep_credentials(self):
        for workflow in (RELEASE, PROMOTE, TAG_MAIN, FIRST_LAUNCH):
            for job in workflow["jobs"].values():
                for step in job.get("steps", []):
                    if step.get("uses", "").startswith("actions/checkout@"):
                        assert step["with"]["persist-credentials"] is False


class TestCiCalledByRelease:
    def test_release_ci_does_not_cancel_or_get_cancelled_by_main_ci(self):
        # 被呼叫的 workflow 拿到的 github.workflow 是呼叫它的「發測試版」，所以群組名稱和合併後的 CI 不同
        assert CI["concurrency"]["group"] == "ci-${{ github.workflow }}-${{ github.ref }}"
        assert CI["concurrency"]["cancel-in-progress"] is True
        assert "workflow_call" in _triggers(CI)
        assert RELEASE["name"] != CI["name"]
        assert JOBS["ci"]["uses"] == "$/.github/workflows/ci.yml"


class TestPromote:
    JOBS = PROMOTE["jobs"]

    def test_only_a_button_from_main(self):
        inputs = _triggers(PROMOTE)["workflow_dispatch"]["inputs"]
        assert inputs["version"]["required"] is True
        assert inputs["result"]["options"] == ["通過：轉成正式版", "未通過：標成請勿使用"]
        guard = _steps("promote", self.JOBS)[0]["run"]
        assert '[ "$REF" != "refs/heads/main" ]' in guard
        assert '"通過：轉成正式版") stage=official' in guard and '"未通過：標成請勿使用") stage=failed' in guard

    def test_only_the_promote_job_writes_and_runs_no_third_party_code(self):
        assert PROMOTE["permissions"] == {}
        assert _writers(PROMOTE) == ["promote"]
        actions = [step["uses"].split("@")[0] for step in _steps("promote", self.JOBS) if "uses" in step]
        assert actions == ["actions/checkout"]

    def test_user_input_never_goes_straight_into_a_script(self):
        # 版本號與結果經由環境變數傳進去，${{ }} 不直接寫在 run 裡
        for run in _runs("promote", self.JOBS):
            assert "${{" not in run

    def test_checks_before_and_after_changing_the_release(self):
        runs = _runs("promote", self.JOBS)
        before = next(run for run in runs if "check-promotion" in run)
        # 先確認版本號的格式，才拿它組 API 的網址
        assert before.index('release_assets title "$VERSION"') < before.index('releases/tags/$VERSION')
        change = next(run for run in runs if "--method PATCH" in run)
        assert "-F prerelease=false -f make_latest=true" in change
        assert "releases/latest" in change
        assert change.count("verify-promotion") == 2
        # 只改標題、說明與標記：不上傳、不刪附件
        assert all("release upload" not in run and "DELETE" not in run and "/assets" not in run for run in runs)

    def test_known_limitations_come_from_the_released_commit(self):
        notes = next(run for run in _runs("promote", self.JOBS) if "release_assets notes" in run)
        assert 'git show "$VERSION:README.md"' in notes
        assert '--readme "$RUNNER_TEMP/README.md"' in notes
        checkout = next(step for step in _steps("promote", self.JOBS) if "uses" in step)
        assert checkout["with"]["fetch-depth"] == 0


class TestTagMain:
    JOBS = TAG_MAIN["jobs"]

    def test_runs_on_every_push_to_main_one_at_a_time(self):
        assert _triggers(TAG_MAIN) == {"push": {"branches": ["main"]}}
        assert TAG_MAIN["concurrency"] == {"group": "tag-main", "cancel-in-progress": False}

    def test_only_creates_tags(self):
        assert TAG_MAIN["permissions"] == {}
        assert self.JOBS["tag"]["permissions"] == {"contents": "write"}
        actions = [step["uses"].split("@")[0] for step in _steps("tag", self.JOBS) if "uses" in step]
        assert actions == ["actions/checkout"]
        checkout = _steps("tag", self.JOBS)[0]
        assert checkout["with"]["fetch-depth"] == 0
        assert _runs("tag", self.JOBS) == [
            'python3 -m tools.versioning commit-tags "$GITHUB_SHA" --create --repo "$GH_REPO"']


class TestFirstLaunch:
    JOBS = FIRST_LAUNCH["jobs"]

    def _step(self, name: str) -> dict:
        return next(step for step in _steps("first-launch", self.JOBS) if step.get("name") == name)

    def test_called_by_release_or_run_by_hand(self):
        triggers = _triggers(FIRST_LAUNCH)
        assert list(triggers) == ["workflow_call", "workflow_dispatch"]
        called = triggers["workflow_call"]["inputs"]
        assert called["version"]["required"] is True and called["artifact"]["default"] == ""
        assert list(triggers["workflow_dispatch"]["inputs"]) == ["version"]

    def test_release_tests_the_package_it_just_built(self):
        job = JOBS["first-launch"]
        assert job["uses"] == "$/.github/workflows/first-launch.yml"
        upload = next(step for step in _steps("build") if step.get("uses", "").startswith("actions/upload-artifact@"))
        assert job["with"] == {"version": "${{ needs.version.outputs.version }}", "artifact": upload["with"]["name"]}

    def test_reads_only_on_the_same_image_the_package_was_built_on(self):
        assert FIRST_LAUNCH["permissions"] == {}
        assert self.JOBS["first-launch"]["permissions"] == {"contents": "read"}
        assert self.JOBS["first-launch"]["runs-on"] == JOBS["build"]["runs-on"]
        assert self.JOBS["first-launch"]["timeout-minutes"] <= 60

    def test_user_input_never_goes_straight_into_a_script(self):
        assert self.JOBS["first-launch"]["env"]["VERSION"] == "${{ inputs.version }}"
        for run in _runs("first-launch", self.JOBS):
            assert "${{" not in run

    def test_checks_the_version_before_using_it(self):
        names = [step.get("name") for step in _steps("first-launch", self.JOBS)]
        assert names.index("檢查版本號的格式") < names.index("從 Release 下載發布包") < names.index("首次啟動")
        assert self._step("檢查版本號的格式")["run"] == 'python -m tools.release_assets title "$env:VERSION"'

    def test_takes_the_artifact_or_downloads_the_release(self):
        artifact = self._step("取得這次建置的附件")
        assert artifact["if"] == "${{ inputs.artifact != '' }}"
        assert artifact["with"]["name"] == "${{ inputs.artifact }}"
        download = self._step("從 Release 下載發布包")
        assert download["if"] == "${{ inputs.artifact == '' }}"
        package = f"{portable_zip.PRODUCT}-$env:VERSION-win64.zip"
        assert download["run"] == (f'gh release download "$env:VERSION" --pattern "{package}" --pattern SHA256SUMS '
                                   '--dir "$env:RUNNER_TEMP/assets"')
        assert artifact["with"]["path"] == "${{ runner.temp }}/assets"
        assert self._step("首次啟動")["run"] == (
            f'python -m tools.first_launch "$env:RUNNER_TEMP/assets/{package}" "$env:VERSION" '
            '--sums "$env:RUNNER_TEMP/assets/SHA256SUMS" --out "$env:RUNNER_TEMP/first-launch"')

    def test_keeps_the_logs_even_when_it_fails(self):
        keep = self._step("保留結果與日誌")
        assert keep["if"] == "${{ !cancelled() }}"
        assert keep["with"]["path"] == "${{ runner.temp }}/first-launch/"
