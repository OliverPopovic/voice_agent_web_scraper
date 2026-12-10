import uuid

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import IngestionJob, Source
from app.seed import DEMO_AGENT_ID

AGENT = str(DEMO_AGENT_ID)
URL = "http://clinic.fixture.test/"


def create(client, **overrides):
    body = {"name": "Clinic", "url": URL, "scope": "site", "excluded_paths": ["/blog"]}
    body.update(overrides)
    return client.post(f"/api/v1/agents/{AGENT}/sources", json=body)


def test_create_source_returns_202_with_job_and_queues_it(client):
    response = create(client)
    assert response.status_code == 202
    body = response.json()
    assert body["existing"] is False
    job = client.get(f"/api/v1/jobs/{body['job_id']}").json()
    assert job["stage"] == "queued" and job["kind"] == "initial" and job["active"] is True
    source = client.get(f"/api/v1/sources/{body['source_id']}").json()
    assert source["hostname"] == "clinic.fixture.test"
    assert source["excluded_paths"] == ["/blog"]
    assert source["max_pages"] == 30
    assert source["active_version"] is None
    assert source["latest_job"]["id"] == body["job_id"]


def test_stay_under_start_path_is_stored_and_reported(client):
    default = client.get(f"/api/v1/sources/{create(client).json()['source_id']}").json()
    assert default["stay_under_start_path"] is False
    body = create(client, url="http://clinic.fixture.test/services", stay_under_start_path=True).json()
    assert client.get(f"/api/v1/sources/{body['source_id']}").json()["stay_under_start_path"] is True
    # Meaningless for a single page: stored as off.
    body = create(client, url="http://clinic.fixture.test/hours", scope="page", stay_under_start_path=True).json()
    assert client.get(f"/api/v1/sources/{body['source_id']}").json()["stay_under_start_path"] is False


def test_duplicate_create_returns_existing_source(client):
    first = create(client).json()
    second = create(client, url="http://CLINIC.fixture.test/#top", name="Other name")
    assert second.status_code == 200
    assert second.json() == {"source_id": first["source_id"], "job_id": first["job_id"], "existing": True}
    # A different scope is a different source.
    assert create(client, scope="page").status_code == 202


def test_page_scope_imports_one_page(client):
    body = create(client, url="http://clinic.fixture.test/hours", scope="page").json()
    assert client.get(f"/api/v1/sources/{body['source_id']}").json()["max_pages"] == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://not-approved.example/",
        "http://10.250.37.10/",
        "file:///etc/passwd",
        "http://user:pw@clinic.fixture.test/",
        "http://clinic.fixture.test:8081/",
    ],
)
def test_unapproved_urls_are_rejected(client, url):
    response = create(client, url=url)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "URL_NOT_ALLOWED"


def test_input_validation_uses_envelope(client):
    response = create(client, max_pages=251)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_INPUT"
    response = client.post(f"/api/v1/agents/{uuid.uuid4()}/sources", json={"name": "x", "url": URL, "scope": "site"})
    assert response.status_code == 404


def test_refresh_while_active_is_a_conflict(client):
    body = create(client).json()
    response = client.post(f"/api/v1/sources/{body['source_id']}/refresh")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SOURCE_BUSY"


def test_retry_only_after_failed_or_cancelled(client):
    body = create(client).json()
    assert client.post(f"/api/v1/sources/{body['source_id']}/retry").status_code == 409  # still queued
    with session_scope() as session:
        job = session.get(IngestionJob, uuid.UUID(body["job_id"]))
        job.stage = "failed"
    retry = client.post(f"/api/v1/sources/{body['source_id']}/retry")
    assert retry.status_code == 202
    assert retry.json()["job_id"] != body["job_id"]
    with session_scope() as session:
        job = session.get(IngestionJob, uuid.UUID(retry.json()["job_id"]))
        job.stage = "succeeded"
    response = client.post(f"/api/v1/sources/{body['source_id']}/retry")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "RETRY_NOT_ALLOWED"


def test_patch_name_and_enabled(client):
    body = create(client).json()
    response = client.patch(f"/api/v1/sources/{body['source_id']}", json={"name": "Renamed", "enabled": False})
    assert response.status_code == 200
    assert response.json()["name"] == "Renamed" and response.json()["enabled"] is False
    assert client.patch(f"/api/v1/sources/{body['source_id']}", json={"url": "http://x/"}).status_code == 422


def test_delete_tombstones_cancels_and_is_idempotent(client):
    body = create(client).json()
    assert client.delete(f"/api/v1/sources/{body['source_id']}").status_code == 204
    assert client.delete(f"/api/v1/sources/{body['source_id']}").status_code == 204
    assert client.get(f"/api/v1/sources/{body['source_id']}").status_code == 404
    with session_scope() as session:
        source = session.get(Source, uuid.UUID(body["source_id"]))
        assert source.deleted_at is not None and source.enabled is False
        job = session.get(IngestionJob, uuid.UUID(body["job_id"]))
        assert job.cancel_requested is True
    listing = client.get(f"/api/v1/agents/{AGENT}/sources").json()
    assert listing["total"] == 0
    # The URL can be added again after deletion.
    assert create(client).status_code == 202


def test_list_sources_is_paginated(client):
    create(client)
    create(client, url="http://clinic.fixture.test/hours", scope="page")
    page = client.get(f"/api/v1/agents/{AGENT}/sources?limit=1&offset=0").json()
    assert page["total"] == 2 and len(page["items"]) == 1
    with session_scope() as session:
        assert len(session.scalars(select(Source)).all()) == 2
