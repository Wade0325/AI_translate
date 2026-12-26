import re
from pathlib import Path

from app.core.task_status import TaskStatus

FRONTEND_CONSTANTS = (
    Path(__file__).resolve().parents[2] / "frontend" / "src" / "constants" / "taskStatus.js"
)


def _frontend_task_status(source: str) -> dict[str, str]:
    block = re.search(r"export const TASK_STATUS = Object\.freeze\(\{(.*?)\}\)", source, re.S)
    assert block, "taskStatus.js 找不到 TASK_STATUS 常數"
    return dict(re.findall(r"(\w+):\s*['\"](\w+)['\"]", block.group(1)))


def test_status_strings_are_unchanged():
    assert {s.value for s in TaskStatus} == {
        "QUEUED",
        "PROCESSING",
        "COMPLETED",
        "FAILED",
        "CANCELLED",
        "BATCH_SUBMITTED",
        "BATCH_COMPLETED",
    }
    assert all(s.name == s.value for s in TaskStatus)


def test_frontend_constants_match_backend_enum():
    frontend = _frontend_task_status(FRONTEND_CONSTANTS.read_text(encoding="utf-8"))
    assert frontend == {s.name: s.value for s in TaskStatus}

