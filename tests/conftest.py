import os
from collections.abc import Callable, Generator
from typing import Any

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import Settings
from app.database import get_engine, reset_engine
from app.main import create_app

DEFAULT_TEST_DB_URL = (
    "postgresql+psycopg://memory_engine:memory_engine@127.0.0.1:5432/memory_engine"
)

TRUNCATE_SQL = (
    "TRUNCATE TABLE change_events, user_change_cursors, idempotency_keys, "
    "tasks, commitment_fields, commitments, candidate_fields, candidates, notes "
    "RESTART IDENTITY CASCADE"
)


def get_test_database_url() -> str:
    return os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DB_URL)


def _psycopg_dsn(sqlalchemy_url: str) -> str:
    return sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://", 1)


def postgres_is_available(sqlalchemy_url: str) -> bool:
    try:
        with psycopg.connect(_psycopg_dsn(sqlalchemy_url), connect_timeout=2) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = get_test_database_url()
    return url


@pytest.fixture(scope="session")
def ensure_postgres_schema(test_database_url: str) -> Generator[str, None, None]:
    if not postgres_is_available(test_database_url):
        msg = f"PostgreSQL is not reachable at {test_database_url}"
        if os.environ.get("REQUIRE_POSTGRES") == "1":
            pytest.fail(msg)
        pytest.skip(msg)
    os.environ["DATABASE_URL"] = test_database_url
    from alembic import command
    from alembic.config import Config

    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", test_database_url)
    command.upgrade(alembic_cfg, "head")
    yield test_database_url
    reset_engine()


@pytest.fixture
def db_settings(ensure_postgres_schema: str) -> Settings:
    return Settings(
        database_url=ensure_postgres_schema,
        database_pool_size=20,
        database_max_overflow=30,
        database_pool_timeout=15,
        app_timezone="UTC",
        extraction_mode="adaptive",
        ollama_enabled=False,
        cursor_secret="test-cursor-secret-value",
        include_overdue_in_brief=True,
    )


@pytest.fixture
def clean_app_factory(
    db_settings: Settings,
) -> Generator[Callable[..., tuple[Any, TestClient]], None, None]:
    def _build(
        *,
        settings_override: dict[str, Any] | None = None,
        ollama_transport: httpx.BaseTransport | None = None,
    ) -> tuple[Any, TestClient]:
        cfg = db_settings.model_copy(update=settings_override or {})
        application = create_app(settings=cfg, ollama_transport=ollama_transport)
        with get_engine().begin() as conn:
            conn.execute(text(TRUNCATE_SQL))
        client = TestClient(application)
        return application, client

    yield _build
    reset_engine()


@pytest.fixture
def client(
    clean_app_factory: Callable[..., tuple[Any, TestClient]],
) -> Generator[TestClient, None, None]:
    _, test_client = clean_app_factory()
    with test_client as active_client:
        yield active_client


@pytest.fixture
def app_and_client(
    clean_app_factory: Callable[..., tuple[Any, TestClient]],
) -> Generator[tuple[Any, TestClient], None, None]:
    application, test_client = clean_app_factory()
    with test_client as active_client:
        yield application, active_client


def user_headers(user_id: str, **extra: str) -> dict[str, str]:
    headers = {"X-User-ID": user_id}
    headers.update(extra)
    return headers


def extract_and_confirm(
    client: TestClient,
    user_id: str,
    content: str,
    idempotency_key: str,
    mode: str = "rules",
) -> dict[str, Any]:
    note_resp = client.post("/notes", json={"content": content}, headers=user_headers(user_id))
    assert note_resp.status_code == 201, note_resp.text
    note = note_resp.json()

    ext_resp = client.post(
        f"/notes/{note['id']}/extract",
        json={"mode": mode},
        headers=user_headers(user_id),
    )
    assert ext_resp.status_code == 200, ext_resp.text
    extracted = ext_resp.json()
    assert extracted["candidates"], f"No candidates extracted from: {content}"
    candidate = extracted["candidates"][0]

    confirm_resp = client.post(
        f"/candidates/{candidate['id']}/confirm",
        json={},
        headers=user_headers(user_id, **{"Idempotency-Key": idempotency_key}),
    )
    assert confirm_resp.status_code == 201, confirm_resp.text
    return {
        "note": note,
        "candidate": candidate,
        "confirm": confirm_resp.json(),
        "etag": confirm_resp.headers["etag"],
    }
