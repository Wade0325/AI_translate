import logging
import sys
import pytest
from contextlib import asynccontextmanager, contextmanager
from unittest.mock import MagicMock
from sqlalchemy.orm import sessionmaker

_HEAVY_MODULES = [
    "torch",
    "torchaudio",
    "torchaudio.transforms",
    "torchaudio.functional",
]
for _mod in _HEAVY_MODULES:
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()

sys.modules["silero_vad"] = None


@contextmanager
def _database(path):
    from app.database.models import Base
    from app.database.session import _create_engine

    engine = _create_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(bind=engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def test_engine(tmp_path_factory):
    with _database(tmp_path_factory.mktemp("db") / "test.db") as engine:
        yield engine


@pytest.fixture
def own_database(tmp_path):
    with _database(tmp_path / "own.db") as engine:
        yield engine


@pytest.fixture
def db_session(test_engine):
    TestingSessionLocal = sessionmaker(
        autocommit=False, autoflush=False, bind=test_engine
    )
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture(autouse=True)
def system_power():
    from app.runtime import keep_awake
    from tests.support.fake_system_power import FakeSystemPower

    fake = FakeSystemPower()
    previous = keep_awake.use(keep_awake.KeepAwake(fake, later=fake.later, every=fake.every))
    yield fake
    keep_awake.use(previous)


@pytest.fixture
def in_process_run_mode(request):
    from app.runtime import run_mode
    from app.runtime.in_process import InProcessRunMode
    from tests.support.run_modes import recording_broadcasts

    mode = recording_broadcasts(InProcessRunMode(concurrency=getattr(request, "param", 1)))
    previous = run_mode.use(mode)
    yield mode
    run_mode.use(previous)
    mode.close()


def _make_override_get_db(test_engine):
    TestingSessionLocal = sessionmaker(
        autocommit=False, autoflush=False, bind=test_engine
    )

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    return override_get_db


@pytest.fixture(scope="module")
def client(test_engine):
    from app.database.session import get_db
    from main import app
    from fastapi.testclient import TestClient

    override_get_db = _make_override_get_db(test_engine)

    @asynccontextmanager
    async def _test_lifespan(app_instance):
        yield

    original_lifespan = app.router.lifespan_context
    app.router.lifespan_context = _test_lifespan
    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as c:
        yield c

    app.router.lifespan_context = original_lifespan
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def local_model_packages_importable():
    from types import ModuleType

    from app.transcription.local import packages

    packages._results.clear()
    for found in packages.MODEL_PACKAGES.values():
        for package in found:
            packages._results[package] = ModuleType(package.module)
    yield
    packages._results.clear()


class _Collector(logging.Handler):
    def __init__(self):
        super().__init__()
        self.entries: list[str] = []

    def emit(self, record):
        self.entries.append(self.format(record))


@pytest.fixture
def app_log():
    """只接得到 fixture 啟動時已經建立的 logger：要看的模組在測試檔開頭 import。"""
    handler = _Collector()
    loggers = [logger for name, logger in logging.Logger.manager.loggerDict.items()
               if (name.startswith("app.") or name == "main")
               and isinstance(logger, logging.Logger)]
    for logger in loggers:
        logger.addHandler(handler)
    yield handler.entries
    for logger in loggers:
        logger.removeHandler(handler)


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    from app.core.config import get_settings

    settings = get_settings()
    folder = tmp_path / "temp_uploads"
    folder.mkdir()
    monkeypatch.setattr(settings, "temp_uploads_dir", str(folder))
    monkeypatch.setattr(settings, "audio_store_dir", str(tmp_path / "audio_store"))
    monkeypatch.setattr(settings, "vad_artifacts_dir", str(tmp_path / "vad_artifacts"))
    return folder


@pytest.fixture
def data_dir(uploads, monkeypatch):
    from app.api import batch, transcription, upload, vad

    for module in (transcription, upload, batch, vad):
        monkeypatch.setattr(module, "TEMP_UPLOADS_DIR", uploads)
    return uploads.parent


@pytest.fixture
def stored_keys(db_session):
    import json

    from app.database.models import ModelConfiguration

    providers = []

    def _store(provider: str, keys: list[str], model: str = "gemini-4-hydrogen"):
        row = db_session.query(ModelConfiguration).filter_by(provider=provider).first()
        if row is None:
            row = ModelConfiguration(provider=provider)
            db_session.add(row)
        row.api_keys = json.dumps(keys)
        row.model = model
        db_session.commit()
        providers.append(provider)

    yield _store

    for provider in providers:
        db_session.query(ModelConfiguration).filter_by(provider=provider).delete()
    db_session.commit()


@pytest.fixture
def google_key(stored_keys):
    stored_keys("Google", ["test-key"])


@pytest.fixture
def task_db(test_engine):
    from app.database.session import SessionLocal, engine

    SessionLocal.configure(bind=test_engine)
    yield
    SessionLocal.configure(bind=engine)


@pytest.fixture
def quick_transient_retries(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "transient_error_initial_wait_seconds", 0.01)


@pytest.fixture
def fake():
    from app.provider import registry
    from tests.support.fake_provider import FakeProvider

    provider = FakeProvider()
    previous = registry.register("fake", provider)
    yield provider
    provider.release_holds()
    registry.register("fake", previous)




@pytest.fixture(autouse=True)
def test_cpu(monkeypatch):
    from tests.support import fake_cpu

    fake_cpu.install(monkeypatch)


@pytest.fixture(autouse=True)
def no_display_adapters(monkeypatch):
    from app.transcription.local import displays

    monkeypatch.setattr(displays, "detect", lambda: ())


@pytest.fixture(autouse=True)
def driver_version_asked_afresh():
    from app.services import environment_manifest

    environment_manifest.forget_driver_version()
    yield
    environment_manifest.forget_driver_version()


@pytest.fixture(autouse=True)
def no_real_embedder():
    from app.transcription import speaker_alignment

    def refuse(report):
        raise RuntimeError("測試不載入真的 CAM++：要對齊說話者的測試請用 embedder fixture")

    previous = speaker_alignment.use_embedder(refuse)
    yield
    speaker_alignment.use_embedder(previous)


@pytest.fixture
def embedder(no_real_embedder):
    from app.transcription import speaker_alignment
    from tests.support.fake_embedder import FakeEmbedder

    fake_embedder = FakeEmbedder()
    previous = speaker_alignment.use_embedder(fake_embedder)
    yield fake_embedder
    speaker_alignment.use_embedder(previous)


@pytest.fixture(autouse=True)
def no_real_language_model(monkeypatch):
    import anyio

    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "language_model_url", "")
    monkeypatch.setattr(settings, "language_model_name", "")
    monkeypatch.delenv("LANGUAGE_MODEL_URL", raising=False)
    attempts: list[tuple[str, int]] = []

    async def refuse(remote_host, remote_port, **_):
        attempts.append((remote_host, remote_port))
        raise OSError("測試不連真的語言模型")

    monkeypatch.setattr(anyio, "connect_tcp", refuse)
    yield attempts
    assert not attempts, (f"測試去連了真的語言模型：{attempts}。改用假的 Strata（tests/support/fake_strata.py）"
                          "或假的語言模型")


@pytest.fixture
def fake_language_model(no_real_language_model, monkeypatch):
    from app import language_model
    from app.core.config import get_settings
    from app.meetings import schedule
    from tests.support.fake_language_model import FakeLanguageModel

    monkeypatch.setattr(get_settings(), "app_mode", "standalone")
    monkeypatch.setattr(get_settings(), "language_model_url", "http://127.0.0.1:8080")
    model = FakeLanguageModel()
    previous = language_model.use(model)
    yield model
    monkeypatch.setattr(get_settings(), "language_model_url", "")
    if model.hold is not None:
        model.hold.set()
    schedule.stop()
    language_model.use(previous)
