import traceback
from pathlib import Path

from sqlalchemy import create_engine, event, select, text, inspect as sa_inspect
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import sessionmaker
from .models import Base, ModelConfiguration
from app.core.config import get_settings
from app.exceptions import TaskDatabaseError
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

settings = get_settings()


def _create_engine(url: str):
    # SQLAlchemy 的例外文字預設附上 SQL 參數，裡面有明文 API 金鑰、轉錄結果與檔名
    if url.startswith("sqlite"):
        db_path = make_url(url).database
        if db_path and db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        sqlite_engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 30},
            hide_parameters=True,
        )

        @event.listens_for(sqlite_engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()

        return sqlite_engine

    return create_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        hide_parameters=True,
    )


engine = _create_engine(settings.sync_database_url)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def describe_db_error(error: Exception) -> str:
    """Postgres 在第一行之後附上的 DETAIL 可能是寫不進去的整列資料
    （例如 ``Failing row contains (…)``），裡面有金鑰或轉錄結果。pydantic 的 ValidationError 附上輸入值。
    """
    if not isinstance(error, DBAPIError) or error.orig is None:
        return type(error).__name__
    cause = error.orig
    reason = next(iter(str(cause).splitlines()), "").strip()
    return f"{type(error).__name__}: ({type(cause).__module__}.{type(cause).__name__}) {reason}"


def without_db_details(error: Exception) -> Exception:
    """資料庫例外的訊息與它的成因（DBAPI 的原始例外）都帶著 SQL 原文。
    往上拋的例外連同 traceback 記進 log（Docker 模式的 Celery worker），還存進 Celery 的結果後端。
    """
    if not isinstance(error, SQLAlchemyError):
        return error
    return TaskDatabaseError(describe_db_error(error)).with_traceback(error.__traceback__)


def traceback_without_db_details(error: Exception) -> str:
    return "".join(traceback.format_exception(without_db_details(error)))


def _migrate_add_missing_columns():
    inspector = sa_inspect(engine)
    for table_name, table in Base.metadata.tables.items():
        if not inspector.has_table(table_name):
            continue
        existing_columns = {col["name"] for col in inspector.get_columns(table_name)}
        for column in table.columns:
            if column.name not in existing_columns:
                col_type = column.type.compile(engine.dialect)
                sql = f'ALTER TABLE {table_name} ADD COLUMN {column.name} {col_type}'
                logger.info(f"Auto-migrate column: {sql}")
                with engine.begin() as conn:
                    conn.execute(text(sql))


def _migrate_add_missing_indexes():
    inspector = sa_inspect(engine)
    for table_name, table in Base.metadata.tables.items():
        if not inspector.has_table(table_name):
            continue
        existing = {idx.get("name") for idx in inspector.get_indexes(table_name)}
        for index in table.indexes:
            if index.name in existing:
                continue
            columns = ", ".join(col.name for col in index.columns)
            sql = f'CREATE INDEX IF NOT EXISTS {index.name} ON {table_name} ({columns})'
            logger.info(f"Auto-migrate index: {sql}")
            with engine.begin() as conn:
                conn.execute(text(sql))


def init_db():
    logger.info("Initializing database...")
    Base.metadata.create_all(bind=engine)

    _migrate_add_missing_columns()
    _migrate_add_missing_indexes()

    db = SessionLocal()
    try:
        result = db.execute(select(ModelConfiguration).limit(1)).first()
        if result is None:
            default_providers = ['Google', 'Local']
            for provider in default_providers:
                db.add(ModelConfiguration(provider=provider))
            db.commit()
            logger.info(
                f"Inserted default records {default_providers} into 'model_configurations' table."
            )
        logger.info("Database initialization complete.")
    finally:
        db.close()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
