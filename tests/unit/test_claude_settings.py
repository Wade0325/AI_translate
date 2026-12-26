"""進版控的 .claude/settings.json：只放權限規則與外掛，不登記 hook。

不該上傳的檔案由 git 的 hook 與 CI 照資料夾分類擋（tools/folders.py）：檢查的是 commit 與 push 的內容，
不管檔案是怎麼寫出來的、由誰 commit，所以不靠 Claude Code 的 hook。
"""
import json
from pathlib import Path

import pytest

SETTINGS = Path(__file__).resolve().parents[2] / ".claude" / "settings.json"


@pytest.fixture(scope="module")
def settings():
    return json.loads(SETTINGS.read_text(encoding="utf-8"))


def test_settings_hold_only_permissions_and_plugins(settings):
    assert set(settings) == {"permissions", "extraKnownMarketplaces", "enabledPlugins"}


def test_only_the_original_pstack_is_enabled(settings):
    # 外掛可以自帶 hook，所以要加別的外掛時，先確認它沒有 hook 再加進這裡。
    # 原版的 pstack 在 cursor/plugins，其他叫 pstack 的 repo 是移植版
    assert settings["enabledPlugins"] == {"pstack@cursor-plugins": True}
    assert settings["extraKnownMarketplaces"] == {
        "cursor-plugins": {"source": {"source": "github", "repo": "cursor/plugins"}},
    }


def test_deny_blocks_only_builtin_code_review(settings):
    # #74 無頭實測：Skill(review) 擋內建的 code-review，Matt 版 mattpocock-skills:code-review 照常載入；
    # Skill(skill:code-review)、Skill(code-review) 會連 Matt 版一起擋
    assert settings["permissions"] == {"deny": ["Skill(review)"]}
