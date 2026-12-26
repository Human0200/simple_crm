import os
from datetime import datetime, timezone

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, declarative_base

SQLALCHEMY_DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./crm.db")


def utc_now() -> datetime:
    """Naive UTC datetime (consistent with existing DateTime columns)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def create_db_engine(database_url: str = SQLALCHEMY_DATABASE_URL):
    if database_url.startswith("sqlite"):
        eng = create_engine(
            database_url,
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        event.listen(eng, "connect", _configure_sqlite_connection)
        return eng
    return create_engine(database_url, pool_pre_ping=True)


engine = create_db_engine(SQLALCHEMY_DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def is_sqlite(db_or_engine=None) -> bool:
    """Return True if the session, connection, or engine uses the SQLite dialect."""
    target = db_or_engine if db_or_engine is not None else engine
    if hasattr(target, "dialect"):
        return target.dialect.name == "sqlite"
    if hasattr(target, "get_bind"):
        return target.get_bind().dialect.name == "sqlite"
    if hasattr(target, "bind") and target.bind is not None:
        return target.bind.dialect.name == "sqlite"
    return engine.dialect.name == "sqlite"


def lock_for_update(query, db=None, skip_locked: bool = False):
    """Apply SELECT ... FOR UPDATE on PostgreSQL; no-op on SQLite."""
    if is_sqlite(db):
        return query
    return query.with_for_update(skip_locked=skip_locked)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
