"""
測試全域 Fixture 設定
- 在所有 app 模組匯入前，先 mock 重量級依賴（torch、torchaudio 等）
- SQLite 檔案資料庫（取代 PostgreSQL），引擎設定與免安裝模式相同
- 輕量 lifespan（略過 Redis / VAD 初始化）
- 收集 app 寫進 log 的內容
- 單檔任務的暫存資料夾、任務用的資料庫與假供應商
- 本機模型的套件當成匯入得了（CI 不裝）
"""
import logging
import sys
import pytest
from contextlib import asynccontextmanager, contextmanager
from unittest.mock import MagicMock
from sqlalchemy.orm import sessionmaker

# ─── 1. 在所有 app 模組被匯入之前，先 mock 重量級依賴 ──────────────────────
# 避免 torch / torchaudio 在測試環境進行緩慢的首次匯入。
# soundfile 用真的：它在 base 依賴裡，測試要用它產生合成音檔（#103）
_HEAVY_MODULES = [
    "torch",
    "torchaudio",
    "torchaudio.transforms",
    "torchaudio.functional",
]
for _mod in _HEAVY_MODULES:
    if _mod not in sys.modules:
        sys.modules[_mod] = MagicMock()

# Silero 在測試環境明確視為無法使用：CI 不裝 ML 依賴，import 直接失敗，
# 切點只來自去靜音找出的靜音邊界；Silero 這條後備路徑由本機的 GPU 驗證涵蓋
sys.modules["silero_vad"] = None


# ─── 2. SQLite 測試資料庫 ───────────────────────────────────────────────────

@contextmanager
def _database(path):
    """在 path 建一個 SQLite 檔案資料庫，引擎與免安裝模式用同一個工廠建立；離開時關掉它的連線。"""
    from app.database.models import Base
    from app.database.session import _create_engine

    engine = _create_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(bind=engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def test_engine(tmp_path_factory):
    """整個測試 session 共用的 SQLite 檔案資料庫。

    每個 session 各用自己的連線，和真的資料庫一樣：背景任務的執行緒與 API 請求不會
    共用交易，一邊收尾的 rollback 不會丟掉另一邊還沒 commit 的寫入。in-memory 資料庫
    得靠 StaticPool 讓所有執行緒共用一條連線，就會出這種事（見
    tests/integration/test_test_database.py）。
    """
    with _database(tmp_path_factory.mktemp("db") / "test.db") as engine:
        yield engine


@pytest.fixture
def own_database(tmp_path):
    """這個測試自己的空資料庫：看的是整個資料庫的清單與數字時，別的測試 commit 的紀錄會混進來。

    整個測試檔都要用自己的，就在檔案裡換掉 ``test_engine``，其他 fixture 跟著用它::

        @pytest.fixture
        def test_engine(own_database):
            return own_database
    """
    with _database(tmp_path / "own.db") as engine:
        yield engine


@pytest.fixture
def db_session(test_engine):
    """
    每個測試函數獨立的 DB session。
    測試結束後自動 rollback，確保測試間資料隔離。
    """
    TestingSessionLocal = sessionmaker(
        autocommit=False, autoflush=False, bind=test_engine
    )
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


# ─── 3. 執行模式 ─────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def system_power():
    """系統的電源要求與寬限時間的計時器換成假的（#411，見 tests/support/fake_system_power.py）：每個測試的
    行程都接上它，測試不會真的向 Windows 提出電源要求，看得到現在有沒有在要求系統不要自動睡眠，寬限時間
    由測試明確結束。"""
    from app.runtime import keep_awake
    from tests.support.fake_system_power import FakeSystemPower

    fake = FakeSystemPower()
    previous = keep_awake.use(keep_awake.KeepAwake(fake, later=fake.later, every=fake.every))
    yield fake
    keep_awake.use(previous)


@pytest.fixture
def in_process_run_mode(request):
    """換上行程內轉接器（免安裝模式），測試結束後還原並關閉。

    一般佇列預設只有一個 worker；要兩個任務同時跑的測試以 indirect 參數給 worker 數，例如
    ``@pytest.mark.parametrize("in_process_run_mode", [2], indirect=True)``。
    """
    from app.runtime import run_mode
    from app.runtime.in_process import InProcessRunMode

    mode = InProcessRunMode(concurrency=getattr(request, "param", 1))
    previous = run_mode.use(mode)
    yield mode
    run_mode.use(previous)
    mode.close()


# ─── 4. FastAPI TestClient ───────────────────────────────────────────────────

def _make_override_get_db(test_engine):
    """建立一個覆蓋 get_db 的 generator，綁定到測試 SQLite engine。"""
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
    """
    提供整合測試用的 FastAPI TestClient。
    - 替換 lifespan：略過 PostgreSQL init_db / Redis 監聽 / VAD 初始化
    - 使用 SQLite 測試資料庫（test_engine）取代 PostgreSQL
    """
    from app.database.session import get_db
    from main import app
    from fastapi.testclient import TestClient

    override_get_db = _make_override_get_db(test_engine)

    # 輕量 lifespan：不做任何外部連線，直接 yield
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


# ─── 4b. 本機模型的套件 ─────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def local_model_packages_importable():
    """本機模型要用的套件（moss-transcribe-diarize、transformers）當成匯入得了。

    CI 不裝這些套件，torch 又換成了假的（上面第 1 節），就緒檢查真的去匯入一定失敗，查顯卡與
    模型權重的測試都會停在套件。所以先替每個模型要用的套件記下一個空模組當成匯入過的結果；要測
    匯入不了的測試用自己的 :class:`~app.transcription.local.packages.Package`，或換掉這裡記的結果
    （tests/unit/test_local_packages.py）。
    """
    from types import ModuleType

    from app.transcription.local import packages

    packages._results.clear()
    for found in packages.MODEL_PACKAGES.values():
        for package in found:
            packages._results[package] = ModuleType(package.module)
    yield
    packages._results.clear()


# ─── 5. app 的 log ───────────────────────────────────────────────────────────

class _Collector(logging.Handler):
    """每筆 log 收成寫出去的樣子：訊息，加上 exc_info 附的 traceback。"""

    def __init__(self):
        super().__init__()
        self.entries: list[str] = []

    def emit(self, record):
        self.entries.append(self.format(record))


@pytest.fixture
def app_log():
    """app 寫進 log 的內容（``app.*`` 與 backend/main.py 的 logger），一筆一個字串。

    app 的 logger 不往上傳（app/utils/logger.py 設了 propagate=False），caplog 收不到，
    所以在每個 app 的 logger 上直接接一個收集的 handler。只接得到 fixture 啟動時已經
    建立的 logger：要看的模組在測試檔開頭 import。
    """
    handler = _Collector()
    loggers = [logger for name, logger in logging.Logger.manager.loggerDict.items()
               if (name.startswith("app.") or name == "main")
               and isinstance(logger, logging.Logger)]
    for logger in loggers:
        logger.addHandler(handler)
    yield handler.entries
    for logger in loggers:
        logger.removeHandler(handler)


# ─── 6. 單檔任務 ─────────────────────────────────────────────────────────────

@pytest.fixture
def uploads(tmp_path, monkeypatch):
    """上傳檔、保留音檔、去靜音產物都寫進暫存資料夾；回傳上傳資料夾。"""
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
    """同 :func:`uploads`，上傳端點也收進同一個上傳資料夾；回傳放這些資料夾的暫存資料夾。"""
    from app.api import batch, transcription, upload, vad

    for module in (transcription, upload, batch, vad):
        monkeypatch.setattr(module, "TEMP_UPLOADS_DIR", uploads)
    return uploads.parent


@pytest.fixture
def stored_keys(db_session):
    """直接寫入資料庫的設定（模擬使用者先前在 Settings 存好的金鑰），測試結束後刪除。

    請求不能帶明文金鑰（#16 Q8b），要用金鑰的任務、批次恢復與 Test Connection 都從這裡取。
    """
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
    """使用者在 Settings 存好的 Gemini 金鑰 ``test-key``：恢復批次時後端從資料庫取。"""
    stored_keys("Google", ["test-key"])


@pytest.fixture
def task_db(test_engine):
    """任務（含在 worker 執行緒裡的）用 SessionLocal 寫紀錄；指到測試資料庫。"""
    from app.database.session import SessionLocal, engine

    SessionLocal.configure(bind=test_engine)
    yield
    SessionLocal.configure(bind=engine)


@pytest.fixture
def quick_transient_retries(monkeypatch):
    """分段轉錄遇到暫時錯誤時，第一次只等 0.01 秒（之後照樣加倍）：測試不必真的等。"""
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "transient_error_initial_wait_seconds", 0.01)


@pytest.fixture
def fake():
    """換上假供應商「fake」，測試結束後換回原本的。"""
    from app.provider import registry
    from tests.support.fake_provider import FakeProvider

    provider = FakeProvider()
    previous = registry.register("fake", provider)
    yield provider
    provider.release_holds()
    registry.register("fake", previous)




@pytest.fixture(autouse=True)
def test_cpu(monkeypatch):
    """測試不看跑測試那台電腦的 CPU 與記憶體（#406）：裝置選單的 CPU 一律是一顆記憶體 32 GB 的「Test CPU」，CI 的
    runner 與開發的電腦結果相同。要別的 CPU（例如記憶體不夠）的測試自己再換 ``cpu.detect``。CPU 的結構也一樣
    （#408）：6 顆效能核心加 4 顆節能核心，見 tests/support/fake_cpu.py。"""
    from tests.support import fake_cpu

    fake_cpu.install(monkeypatch)


@pytest.fixture(autouse=True)
def no_display_adapters(monkeypatch):
    """測試不讀跑測試那台電腦的 Windows 顯示卡清單（#407）：裝置選單沒有 Intel、AMD 顯卡那幾列，CI 的 runner 與開發的
    電腦結果相同。要列出它們的測試自己再換 ``displays.detect``。"""
    from app.transcription.local import displays

    monkeypatch.setattr(displays, "detect", lambda: ())


@pytest.fixture(autouse=True)
def driver_version_asked_afresh():
    """每個測試重新問 NVIDIA 驅動的版本：任務記轉錄環境時，同一個行程只問一次驅動（#343），前一個測試換上的假
    nvidia-smi 問到的版本不留給下一個測試。"""
    from app.services import environment_manifest

    environment_manifest.forget_driver_version()
    yield
    environment_manifest.forget_driver_version()


@pytest.fixture(autouse=True)
def no_real_embedder():
    """測試不載入真的 CAM++：它會匯入（假的）torch，本機沒有權重時還會從 Hugging Face 下載（#335）。要對齊的
    測試用下面的 ``embedder``；漏掉它時，說話者嵌入建立不了，分段轉錄照「嵌入用不了」的退路走。"""
    from app.transcription import speaker_alignment

    def refuse(report):
        raise RuntimeError("測試不載入真的 CAM++：要對齊說話者的測試請用 embedder fixture")

    previous = speaker_alignment.use_embedder(refuse)
    yield
    speaker_alignment.use_embedder(previous)


@pytest.fixture
def embedder(no_real_embedder):
    """換上假的說話者嵌入（見 tests/support/fake_embedder.py），測試結束後換回原本的。"""
    from app.transcription import speaker_alignment
    from tests.support.fake_embedder import FakeEmbedder

    fake_embedder = FakeEmbedder()
    previous = speaker_alignment.use_embedder(fake_embedder)
    yield fake_embedder
    speaker_alignment.use_embedder(previous)


@pytest.fixture(autouse=True)
def no_real_language_model(monkeypatch):
    """測試不連真的語言模型（#442）：開發的電腦上它可能正開著，連過去會讓它載入模型或讓出顯示卡，打斷正在用它的人。

    兩道都擋：``.env`` 與環境變數裡的位址一律當成沒填，測試另外起的伺服器行程也一樣；轉接器真的去連線時當成
    連不上，而且那個測試算失敗。
    回傳試著連過的（主機, 埠）：要看連到哪裡的測試（例如有沒有走代理）看完之後自己清空。
    """
    import anyio

    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "language_model_url", "")
    monkeypatch.setattr(settings, "language_model_name", "")
    # 測試起的伺服器行程（tests/integration/test_restart.py）沿用這裡的環境變數，資料夾裡沒有 .env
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
    """換上假的語言模型（tests/support/fake_language_model.py），會議的功能像使用者設定好了一樣開著：免安裝模式，
    ``.env`` 填了這台電腦上的位址。測試結束後換回原本的。"""
    from app import language_model
    from app.core.config import get_settings
    from tests.support.fake_language_model import FakeLanguageModel

    monkeypatch.setattr(get_settings(), "app_mode", "standalone")
    monkeypatch.setattr(get_settings(), "language_model_url", "http://127.0.0.1:8080")
    model = FakeLanguageModel()
    previous = language_model.use(model)
    yield model
    if model.hold is not None:
        # 放行還停著的請求，worker 執行緒才結束得了
        model.hold.set()
    language_model.use(previous)
