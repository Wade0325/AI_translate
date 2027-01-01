import pytest

from app.database.models import Base
from tests.support.api_client import api_client


@pytest.fixture
def api(test_engine, data_dir, task_db, in_process_run_mode):
    """結束時先等任務跑完、停下會議的檢查，再換回執行模式與資料庫：任務的取消檢查與收尾還會用到它們。"""
    from app.meetings import schedule

    with api_client(test_engine) as client:
        yield client
    in_process_run_mode.close(wait=True)
    schedule.stop()
    with test_engine.begin() as db:
        for table in reversed(Base.metadata.sorted_tables):
            if table.name.startswith(("meeting", "minutes")):
                db.execute(table.delete())


@pytest.fixture
def genai():
    from tests.support.fake_genai import FakeGenaiClient

    return FakeGenaiClient()


@pytest.fixture
def gemini(genai):
    from app.provider import registry
    from tests.support.fake_genai import GeminiWithFakeClient

    provider = GeminiWithFakeClient(genai)
    previous = registry.register("google", provider)
    yield provider
    registry.register("google", previous)


@pytest.fixture
def log_file(tmp_path):
    from app.utils.logger import start_log_file, stop_log_file

    folder = tmp_path / "logs"
    start_log_file(folder)
    yield lambda: "".join(path.read_text(encoding="utf-8") for path in sorted(folder.iterdir()))
    stop_log_file()


@pytest.fixture
def saved_prompt_template(db_session):
    from app.database.models import ModelConfiguration

    saved = []

    def save(provider: str, template: str) -> None:
        row = db_session.get(ModelConfiguration, provider)
        if row is None:
            row = ModelConfiguration(provider=provider)
            db_session.add(row)
            saved.append((row, None, True))
        else:
            saved.append((row, row.prompt, False))
        row.prompt = template
        db_session.commit()

    yield save
    for row, prompt, created in reversed(saved):
        if created:
            db_session.delete(row)
        else:
            row.prompt = prompt
    db_session.commit()
