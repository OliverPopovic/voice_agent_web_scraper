"""Shared pytest fixtures.

Unit tests (tests/unit) need nothing external. Integration tests (tests/integration) need a
real PostgreSQL with pgvector; crawler tests (tests/crawler) additionally need Chromium, the
egress proxy and the fixture site. Both run inside the compose `test` service
(`python scripts/dev.py test-backend`), which points DATABASE_URL at the `knowledge_test` DB.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

# Tests never talk to OpenAI unless explicitly marked live.
os.environ.setdefault("AI_MODE", "mock")
if os.environ.get("LIVE_TESTS_ENABLED", "").lower() != "true":
    os.environ["OPENAI_API_KEY"] = ""

TESTS_ROOT = Path(__file__).resolve().parent


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        path = Path(str(item.fspath))
        parts = path.relative_to(TESTS_ROOT).parts if path.is_relative_to(TESTS_ROOT) else ()
        if parts and parts[0] == "integration":
            item.add_marker(pytest.mark.integration)
        elif parts and parts[0] == "crawler":
            item.add_marker(pytest.mark.integration)
            item.add_marker(pytest.mark.crawler)
        elif parts and parts[0] == "e2e":
            item.add_marker(pytest.mark.e2e)
        elif parts and parts[0] == "live":
            item.add_marker(pytest.mark.live)


def _ensure_test_database() -> None:
    import psycopg
    from sqlalchemy.engine import make_url

    target = make_url(os.environ["DATABASE_URL"])
    admin_url = os.environ.get("TEST_ADMIN_DATABASE_URL")
    if not admin_url:
        return
    admin = make_url(admin_url)
    conninfo = (
        f"host={admin.host} port={admin.port or 5432} user={admin.username} "
        f"password={admin.password} dbname={admin.database}"
    )
    with psycopg.connect(conninfo, autocommit=True) as connection:
        exists = connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target.database,)).fetchone()
        if not exists:
            connection.execute(f'CREATE DATABASE "{target.database}"')


@pytest.fixture(scope="session")
def migrated_database() -> Iterator[str]:
    """Create (if needed) and migrate the test database once per session."""
    if "DATABASE_URL" not in os.environ or "knowledge_test" not in os.environ["DATABASE_URL"]:
        pytest.skip("integration tests require DATABASE_URL pointing at the knowledge_test database")
    _ensure_test_database()
    from app.cli import migrate

    migrate(os.environ["DATABASE_URL"])
    yield os.environ["DATABASE_URL"]


@pytest.fixture
def clean_db(migrated_database: str) -> Iterator[None]:
    """Empty every table before and after each integration test, then seed the demo agent."""
    from sqlalchemy import text

    from app.cli import DATA_TABLES
    from app.db import get_engine, session_scope
    from app.seed import seed_demo_agent

    def truncate() -> None:
        with get_engine().begin() as connection:
            connection.execute(text(f"TRUNCATE {', '.join(DATA_TABLES)} CASCADE"))

    truncate()
    with session_scope() as session:
        seed_demo_agent(session)
    yield
    truncate()


@pytest.fixture
def db_session(clean_db: None):
    from app.db import get_sessionmaker

    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def client(clean_db: None):
    from fastapi.testclient import TestClient

    from app.api.main import create_app

    with TestClient(create_app()) as test_client:
        yield test_client
