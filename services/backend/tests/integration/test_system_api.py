import os
import uuid

import psycopg
import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.cli import alembic_config
from app.db import session_scope
from app.seed import DEMO_AGENT_ID, seed_demo_agent


def test_health_and_ready(client):
    assert client.get("/api/v1/health").json() == {"status": "ok"}
    assert client.get("/api/v1/ready").json() == {"status": "ready"}


def test_status_reports_mock_mode_without_credentials(client):
    response = client.get("/api/v1/system/status")
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "mock"
    assert body["key_configured"] is False
    assert body["mode_label"] == "Offline demo — scripted/extractive responses; no OpenAI calls."
    assert body["index_profile"].startswith("mock:lexical:cl100k_base:")
    assert body["database"]["ready"] is True
    assert body["sources"] == {"total": 0, "compatible": 0, "incompatible": 0, "without_active_version": 0}
    # Never a credential value, only the boolean.
    assert "openai_api_key" not in response.text.lower()


def test_seeded_agent_is_listed_and_seed_is_idempotent(client):
    with session_scope() as session:
        seed_demo_agent(session)
        seed_demo_agent(session)
    body = client.get("/api/v1/agents").json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == str(DEMO_AGENT_ID)


def test_unknown_route_uses_error_envelope_with_request_id(client):
    response = client.get("/api/v1/does-not-exist", headers={"X-Request-ID": "test-request-0001"})
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "NOT_FOUND"
    assert body["error"]["retryable"] is False
    assert body["request_id"] == "test-request-0001"
    assert response.headers["X-Request-ID"] == "test-request-0001"


def test_migrations_upgrade_downgrade_upgrade_on_fresh_database(migrated_database):
    admin_url = os.environ.get("TEST_ADMIN_DATABASE_URL")
    if not admin_url:
        pytest.skip("needs TEST_ADMIN_DATABASE_URL")
    admin = make_url(admin_url)
    scratch = f"migration_check_{uuid.uuid4().hex[:8]}"
    conninfo = (
        f"host={admin.host} port={admin.port or 5432} user={admin.username} "
        f"password={admin.password} dbname={admin.database}"
    )
    with psycopg.connect(conninfo, autocommit=True) as connection:
        connection.execute(f'CREATE DATABASE "{scratch}"')
    scratch_url = make_url(os.environ["DATABASE_URL"]).set(database=scratch).render_as_string(hide_password=False)
    try:
        cfg = alembic_config(scratch_url)
        command.upgrade(cfg, "head")
        command.downgrade(cfg, "base")
        command.upgrade(cfg, "head")
        engine = create_engine(scratch_url)
        with engine.connect() as connection:
            tables = set(inspect(connection).get_table_names())
            generated = connection.execute(
                text(
                    "SELECT is_generated FROM information_schema.columns "
                    "WHERE table_name = 'chunks' AND column_name = 'search_vector'"
                )
            ).scalar_one()
        engine.dispose()
        assert {"agents", "sources", "source_versions", "pages", "chunks", "chunk_embeddings"} <= tables
        assert generated == "ALWAYS"
    finally:
        with psycopg.connect(conninfo, autocommit=True) as connection:
            connection.execute(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)')
