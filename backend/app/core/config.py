import os
from functools import lru_cache
from pathlib import Path
from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import SettingsConfigDict

from app.transcription.tuning import TranscriptionTuning

_BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
_PROJECT_ROOT = _BACKEND_DIR.parent

def _find_env_file() -> Path | None:
    # backend/.env 是給 Docker 模式的設定（DATABASE_URL 指 Postgres 等），一旦被免安裝模式讀到會蓋掉 SQLite 推導
    if os.environ.get("APP_MODE", "").lower() == "standalone":
        data_dir = os.environ.get("AIT_DATA_DIR")
        candidate = (Path(data_dir) if data_dir
                     else _PROJECT_ROOT / "data") / ".env"
        return candidate if candidate.exists() else None

    for candidate in [_BACKEND_DIR / ".env", _PROJECT_ROOT / ".env"]:
        if candidate.exists():
            return candidate
    return None

ENV_FILE_PATH = _find_env_file()

DOCKER_HF_HOME = r"D:\AI_translate\models\hf_cache"


class Settings(TranscriptionTuning):
    app_mode: str = "docker"

    data_dir: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ait_data_dir", "data_dir"))
    ffmpeg_dir: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ait_ffmpeg_dir", "ffmpeg_dir"))
    static_dir: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ait_static_dir", "static_dir"))
    standalone_worker_concurrency: int = 4

    @property
    def is_standalone(self) -> bool:
        return self.app_mode.lower() == "standalone"

    @property
    def data_path(self) -> Path:
        if self.data_dir:
            return Path(self.data_dir)
        return _PROJECT_ROOT / "data"

    @property
    def static_path(self) -> Path | None:
        if self.static_dir:
            return Path(self.static_dir)
        if self.is_standalone:
            return _PROJECT_ROOT / "frontend" / "dist"
        return None

    postgres_user: str = "user"
    postgres_password: str = "password"
    postgres_server: str = "localhost"
    postgres_port: str = "5432"
    postgres_db: str = "mydatabase"

    database_url: str | None = None
    db_pool_size: int = 10
    db_max_overflow: int = 20

    @property
    def sync_database_url(self) -> str:
        if self.database_url:
            return self.database_url

        if self.is_standalone:
            return f"sqlite:///{(self.data_path / 'app.db').as_posix()}"

        return f"postgresql://{self.postgres_user}:{self.postgres_password}@{self.postgres_server}:{self.postgres_port}/{self.postgres_db}"

    redis_host: str = "localhost"
    redis_port: int = 6379

    celery_timezone: str = "Asia/Taipei"
    celery_result_expires: int = 86400

    temp_uploads_dir: str = "temp_uploads"
    vad_keep_artifacts: bool = False
    vad_artifacts_dir: str = "vad_artifacts"
    dev_tools: bool = False

    language_model_url: str = ""
    language_model_name: str = ""

    retain_audio: bool = True
    audio_store_dir: str = "audio_store"
    audio_retention_days: int = 30
    temp_uploads_max_age_hours: int = 24

    cors_allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def cors_origins(self) -> list[str]:
        origins = []
        for item in self.cors_allowed_origins.split(","):
            origin = item.strip().rstrip("/").lower()
            if origin and origin != "*":
                origins.append(origin)
        return origins

    hf_home: str = ""

    @model_validator(mode="after")
    def _default_hf_home(self) -> "Settings":
        if not self.hf_home:
            self.hf_home = (str(self.data_path / "models" / "hf_cache") if self.is_standalone
                            else DOCKER_HF_HOME)
        return self

    @property
    def temp_uploads_path(self) -> Path:
        if self.is_standalone:
            return self.data_path / self.temp_uploads_dir
        return Path(self.temp_uploads_dir)

    @property
    def vad_artifacts_path(self) -> Path:
        if self.is_standalone:
            return self.data_path / self.vad_artifacts_dir
        return Path(self.vad_artifacts_dir)

    @property
    def audio_store_path(self) -> Path:
        # Docker 模式用 cwd 相對路徑（容器 worker 與主機 GPU worker 都解析到 backend/）
        if self.is_standalone:
            return self.data_path / self.audio_store_dir
        return Path(self.audio_store_dir)

    transcription_max_duration_seconds: int = 180
    transient_error_retries: int = 3
    transient_error_initial_wait_seconds: float = 10.0
    transient_error_max_wait_seconds: float = 120.0
    batch_cost_discount: float = 0.5
    flex_cost_discount: float = 0.5
    stale_processing_max_age_hours: int = 12

    model_config = SettingsConfigDict(
        env_file=ENV_FILE_PATH if ENV_FILE_PATH else None,
        env_file_encoding="utf-8",
        extra="ignore"
    )

    @property
    def redis_url(self) -> str:
        return f"redis://{self.redis_host}:{self.redis_port}/0"

    @property
    def celery_backend_url(self) -> str:
        url = self.sync_database_url
        if url.startswith("postgresql+psycopg2://"):
            return url.replace("postgresql+psycopg2://", "db+postgresql://")
        elif url.startswith("postgresql://"):
            return url.replace("postgresql://", "db+postgresql://")
        return url


@lru_cache()
def get_settings() -> Settings:
    return Settings()
