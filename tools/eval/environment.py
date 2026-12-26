from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cli import REPO_ROOT

ENVIRONMENT_REMEDY = ("先在目前的環境用 main 重建基準，再重跑評測。差異如果正是這個 PR 的改動（例如升級套件、"
                      "換模型權重的 revision 或改設定的預設值），重建基準也消不掉，交給使用者決定")

_COMMIT = re.compile(r"[0-9a-f]{7,64}")

IsAncestor = Callable[[str, str], bool | None]


@dataclass(frozen=True)
class _Value:
    key: str | None
    text: str


_UNRECORDED = _Value(None, "沒有記錄")
_ABSENT = _Value("\0absent", "沒有")


@dataclass(frozen=True)
class Item:
    name: str
    base: str
    head: str
    result: str
    ok: bool
    remedy: str | None = None


@dataclass(frozen=True)
class Comparison:
    items: list[Item]

    @property
    def problems(self) -> list[Item]:
        return [item for item in self.items if not item.ok]

    @property
    def ok(self) -> bool:
        return not self.problems


def compare(base: Sequence[dict[str, Any]], head: Sequence[dict[str, Any]], *,
            is_ancestor: IsAncestor | None = None) -> Comparison:
    if not base or not head:
        raise ValueError("兩邊都要至少一份 manifest")
    items = [_commit(base, head, is_ancestor or git_is_ancestor)]
    base_leaves = [dict(_leaves(m)) for m in base]
    head_leaves = [dict(_leaves(m)) for m in head]
    names = list(dict.fromkeys(name for leaves in (*base_leaves, *head_leaves) for name in leaves))
    for name in names:
        items.append(_item(name, [leaves.get(name, _ABSENT) for leaves in base_leaves],
                           [leaves.get(name, _ABSENT) for leaves in head_leaves]))
    return Comparison(items)


def git_is_ancestor(base: str, head: str, repo: Path = REPO_ROOT) -> bool | None:
    if not (_COMMIT.fullmatch(base) and _COMMIT.fullmatch(head)):
        return None
    try:
        done = subprocess.run(["git", "merge-base", "--is-ancestor", base, head], cwd=repo,
                              capture_output=True, check=False)
    except OSError:
        return None
    return {0: True, 1: False}.get(done.returncode)


def render(comparison: Comparison) -> str:
    out = ["### 環境比對", "",
           "基準與這個 PR 要在同一台電腦、同一套環境轉錄，錯字率的差異才是改動造成的（docs/adr/0009）；"
           "有一項不能比就不下回歸判定。commit 不比相同，只確認基準在這個 PR 的歷史裡。", "",
           "| 項目 | 基準 | 這個 PR | 比對 |", "|---|---|---|---|"]
    out += [f"| {_cell(i.name)} | {_cell(i.base)} | {_cell(i.head)} | {i.result} |"
            for i in comparison.items]
    out.append("")
    environment = [item.name for item in comparison.problems if item.remedy is None]
    if environment:
        out.append(f"- ⚠ 環境不同（{'、'.join(environment)}）：{ENVIRONMENT_REMEDY}。")
    out += [f"- ⚠ {item.name}：{item.remedy}。" for item in comparison.problems if item.remedy]
    if comparison.ok:
        out.append("- 環境相同，可以直接和基準比。")
    return "\n".join(out) + "\n"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _item(name: str, base: list[_Value], head: list[_Value]) -> Item:
    base_text, head_text = _texts(base), _texts(head)
    unknown = next((v.text for v in (*base, *head) if v.key is None), None)
    if unknown:
        result = f"{unknown}，確認不了相同"
    elif len({v.key for v in base}) > 1:
        result = "基準的音檔之間就不同"
    elif len({v.key for v in head}) > 1:
        result = "這個 PR 的音檔之間就不同"
    elif base[0].key != head[0].key:
        result = "不同"
    else:
        return Item(name, base_text, "同左", "相同", ok=True)
    return Item(name, base_text, head_text, f"**{result}**", ok=False)


def _texts(values: list[_Value]) -> str:
    return "；".join(dict.fromkeys(v.text for v in values))


def _commit(base: Sequence[dict[str, Any]], head: Sequence[dict[str, Any]],
            is_ancestor: IsAncestor) -> Item:
    base_codes = list(dict.fromkeys(_code(m) for m in base))
    head_codes = list(dict.fromkeys(_code(m) for m in head))
    base_text = "；".join(_commit_text(*code) for code in base_codes)
    head_text = "；".join(_commit_text(*code) for code in head_codes)

    def cannot(result: str, remedy: str) -> Item:
        return Item("commit", base_text, head_text, f"**{result}**", ok=False, remedy=remedy)

    if any(commit is None or dirty is None for commit, dirty in (*base_codes, *head_codes)):
        return cannot("沒有記錄", "確認不了基準是不是 main 的結果、在不在這個 PR 的歷史裡："
                                  "用 python -m tools.eval transcribe 重新轉錄")
    if len(base_codes) > 1:
        return cannot("基準來自不只一個 commit", "基準要整份用 main 的同一個 commit 轉錄：重建基準")
    if len(head_codes) > 1:
        return cannot("這個 PR 來自不只一個 commit", "這個 PR 的每個音檔要用同一個 commit 轉錄：用最新的 commit 全部重跑")
    (base_commit, base_dirty), (head_commit, head_dirty) = base_codes[0], head_codes[0]
    if base_dirty:
        return cannot("基準有沒 commit 的改動", "基準要是 main 的結果：在沒有改動的 main 上重建基準")
    if head_dirty:
        return cannot("這個 PR 有沒 commit 的改動", "數字要對得上這個 PR 的 commit：commit 之後重跑這個 PR 的轉錄")
    assert base_commit is not None and head_commit is not None
    if base_commit == head_commit:
        return Item("commit", base_text, "同左", "同一個 commit", ok=True)
    ancestor = is_ancestor(base_commit, head_commit)
    if ancestor is None:
        return cannot("確認不了", "git 找不到這兩個 commit，確認不了基準在這個 PR 的歷史裡："
                                  "在轉錄用的 repo 執行 summary，或先 git fetch")
    if not ancestor:
        return cannot("基準不在這個 PR 的歷史裡", "這個 PR 落後 main 時，先合併 main 再重跑這個 PR 的轉錄；"
                                              "基準不是 main 的結果時，重建基準")
    return Item("commit", base_text, head_text, "基準在這個 PR 的歷史裡", ok=True)


def _code(manifest: dict[str, Any]) -> tuple[str | None, bool | None]:
    code = manifest.get("code")
    if not isinstance(code, dict):
        return None, None
    commit, dirty = code.get("commit"), code.get("dirty")
    return (str(commit) if commit else None), (dirty if isinstance(dirty, bool) else None)


def _commit_text(commit: str | None, dirty: bool | None) -> str:
    if commit is None:
        return "沒有記錄"
    return f"`{commit[:12]}`" + ("（有沒 commit 的改動）" if dirty else "")


def _leaves(manifest: dict[str, Any]) -> Iterator[tuple[str, _Value]]:
    request = manifest.get("request")
    if isinstance(request, dict) and request.get("provider") and request.get("model"):
        provider, model = str(request["provider"]), str(request["model"])
        yield "模型", _Value(_key([provider, model]), f"{provider}／{model}")
    else:
        yield "模型", _UNRECORDED

    environment = manifest.get("environment")
    environment = environment if isinstance(environment, dict) else {}
    gpu = environment.get("gpu", _UNRECORDED)
    cpu = environment.get("cpu")
    if gpu is None:
        unused = "沒有用顯卡" if isinstance(cpu, dict) else "沒有顯卡"
        yield "顯卡", _Value("none", unused)
        yield "驅動", _Value("none", unused)
    elif isinstance(gpu, dict) and gpu.get("name"):
        card = {"name": gpu["name"], "vram_gb": gpu.get("vram_gb")}
        yield "顯卡", _Value(_key(card), f"{gpu['name']}（{gpu.get('vram_gb')} GB）")
        if "driver" not in gpu:
            yield "驅動", _UNRECORDED
        elif not gpu["driver"]:
            yield "驅動", _Value(None, "讀不到")
        else:
            yield "驅動", _Value(_key(gpu["driver"]), str(gpu["driver"]))
    else:
        yield "顯卡", _UNRECORDED
        yield "驅動", _UNRECORDED
    if isinstance(cpu, dict):
        yield "CPU", _Value(_key(cpu), f"{cpu.get('name')}（{cpu.get('threads')} 執行緒，{cpu.get('dtype')}，"
                                     f"單次 {cpu.get('single_pass_seconds', 0):g} 秒）")

    yield from _category(environment, "packages", "套件", _package)
    yield from _category(environment, "model_revisions", "模型權重",
                         lambda revision: _Value(_key(revision), f"`{str(revision)[:12]}`"))
    yield from _category(environment, "settings", "設定",
                         lambda value: _Value(_key(value), json.dumps(value, ensure_ascii=False)))


def _category(environment: dict[str, Any], field: str, label: str,
              value: Callable[[Any], _Value]) -> Iterator[tuple[str, _Value]]:
    entries = environment.get(field)
    if not isinstance(entries, dict):
        yield label, _UNRECORDED
        return
    for name, entry in entries.items():
        yield f"{label}：{name}", value(entry)


def _package(entry: Any) -> _Value:
    if not isinstance(entry, dict):
        return _UNRECORDED
    version, source = entry.get("version"), entry.get("source")
    text = str(version) if version else "沒有安裝"
    if source:
        shown = str(source).rstrip("/").rsplit("/", 1)[-1] if str(source).startswith("file:") else source
        text += f"（{shown}）"
    return _Value(_key({"version": version, "source": source}), text)


def _key(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
