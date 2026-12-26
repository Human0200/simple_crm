import atexit
import os
import shutil
import tempfile
from pathlib import Path

# Point module-level DATABASE_URL & STATIC_DIR to a temporary boot directory
# BEFORE importing app.* so `from app.main import app` never touches ./crm.db.
_BOOT_DIR = Path(tempfile.mkdtemp(prefix="simple_crm_test_boot_"))
os.environ["DATABASE_URL"] = f"sqlite:///{_BOOT_DIR / 'boot.db'}"
os.environ.setdefault("STATIC_DIR", str(_BOOT_DIR / "static"))


@atexit.register
def _cleanup_boot_dir() -> None:
    shutil.rmtree(_BOOT_DIR, ignore_errors=True)


import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import automation, database, models, ws  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.database import create_db_engine, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.migrate import migrate  # noqa: E402
from app.seed import DEFAULT_ACCOUNTS  # noqa: E402


@pytest.fixture()
def sqlite_db_path(tmp_path: Path) -> Path:
    return tmp_path / "test_crm.db"


@pytest.fixture()
def db_engine(sqlite_db_path: Path):
    eng = create_db_engine(f"sqlite:///{sqlite_db_path}")
    migrate(eng)
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture()
def session_factory(db_engine):
    return sessionmaker(autocommit=False, autoflush=False, bind=db_engine)


@pytest.fixture()
def db_session(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def seeded_session_factory(session_factory):
    session = session_factory()
    try:
        if session.query(models.User).count() == 0:
            for username, full_name, password in DEFAULT_ACCOUNTS:
                session.add(
                    models.User(
                        username=username,
                        full_name=full_name,
                        password_hash=hash_password(password),
                        is_admin=(username == "user1"),
                        active=True,
                        email="",
                    )
                )
            session.commit()
    finally:
        session.close()
    return session_factory


@pytest.fixture()
def client(seeded_session_factory, monkeypatch):
    def _override_get_db():
        db = seeded_session_factory()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(database, "SessionLocal", seeded_session_factory)
    monkeypatch.setattr(automation, "SessionLocal", seeded_session_factory)
    monkeypatch.setattr(ws, "SessionLocal", seeded_session_factory)
    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
