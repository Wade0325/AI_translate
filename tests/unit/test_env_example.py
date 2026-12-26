import re
from pathlib import Path

from pydantic import AliasChoices

from app.core.config import Settings

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"

TEMPLATE_LINE = re.compile(r"^#?\s*([A-Z_0-9]+)=")

RUNTIME_KEYS = {"DATABASE_URL", "REDIS_HOST"}

# 還沒寫進範本的舊缺口，只減不增：補進範本後從這裡拿掉。新設定直接寫進範本，不要加到這裡。
# 補之前先想好該不該讓使用者改：APP_MODE 與 AIT_* 由免安裝版的 launcher 注入；三個執行期資料夾
# 一改名，.dockerignore 與 build_release.ps1 就排除不到（見 test_runtime_dirs_excluded.py）
KNOWN_GAPS = {
    "APP_MODE", "AIT_DATA_DIR", "AIT_FFMPEG_DIR", "AIT_STATIC_DIR",
    "STANDALONE_WORKER_CONCURRENCY",
    "POSTGRES_SERVER", "POSTGRES_PORT", "REDIS_PORT",
    "CELERY_TIMEZONE", "CELERY_RESULT_EXPIRES",
    "TEMP_UPLOADS_DIR", "VAD_ARTIFACTS_DIR", "AUDIO_STORE_DIR",
}


def _setting_keys() -> set[str]:
    keys = set()
    for name, field in Settings.model_fields.items():
        alias = field.validation_alias
        choices = alias.choices if isinstance(alias, AliasChoices) else [alias or name]
        names = [choice.upper() for choice in choices if isinstance(choice, str)]
        keys.add(next((n for n in names if n.startswith("AIT_")), names[0]))
    return keys


def _template_keys() -> set[str]:
    lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    return {m.group(1) for line in lines if (m := TEMPLATE_LINE.match(line))}


def _gaps() -> set[str]:
    return _setting_keys() - _template_keys()


def test_every_setting_has_a_line_in_env_example():
    missing = _gaps() - RUNTIME_KEYS - KNOWN_GAPS
    assert not missing, (
        f".env.example 少了這些設定：{', '.join(sorted(missing))}。"
        "選填的設定照範本的寫法補兩行：上一行說明用途，下一行寫 `# KEY=預設值`")


def test_known_gaps_are_still_gaps():
    closed = KNOWN_GAPS - _gaps()
    assert not closed, (
        f"KNOWN_GAPS 裡這些鍵已經不是缺口（範本有了這一行，或 Settings 不再讀）："
        f"{', '.join(sorted(closed))}。把它們從 KNOWN_GAPS 拿掉")
