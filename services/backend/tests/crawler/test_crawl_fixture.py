"""Real Crawl4AI + Chromium crawl of the fixture website through the egress proxy."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import Settings
from app.db import session_scope
from app.models import IngestionJob, Page, Source, SourceVersion
from app.seed import DEMO_AGENT_ID
from app.services import jobs as job_service
from app.services import sources as source_service
from app.worker.runner import JobSignals, execute_job

BASE = "http://clinic.fixture.test"
STATE_DIR = Path(os.environ.get("FIXTURE_STATE_DIR", "/fixture-state"))


def set_scenario(name: str) -> None:
    (STATE_DIR / "scenario").write_text(name, encoding="utf-8")


def canary_hits() -> int:
    log = STATE_DIR / "canary_hits.log"
    return len([line for line in log.read_text().splitlines() if line.strip()]) if log.exists() else 0


@pytest.fixture
def settings() -> Settings:
    return Settings(crawl_min_page_interval_seconds=0.2)


@pytest.fixture(autouse=True)
def scenario_v1():
    set_scenario("v1")
    yield
    set_scenario("v1")


def create(settings: Settings, url: str, scope: str = "site", excluded=("/blog",), max_pages=None):
    with session_scope() as session:
        created = source_service.create_source(
            session, settings, DEMO_AGENT_ID, name="Northbridge Dental", url=url, scope=scope,
            excluded_paths=list(excluded), max_pages=max_pages,
        )
        return created.source.id, created.job.id


async def run(job_id: uuid.UUID, settings: Settings) -> str:
    assert job_service.lease_next_job("crawler-test", 120) == job_id
    return await execute_job(job_id, "crawler-test", settings, JobSignals())


def pages_of(source_id: uuid.UUID) -> dict[str, Page]:
    with session_scope() as session:
        source = session.get(Source, source_id)
        version_id = source.active_version_id or session.get(
            IngestionJob, job_service.latest_job(session, source_id).id
        ).target_version_id
        return {p.canonical_url: p for p in session.scalars(select(Page).where(Page.version_id == version_id))}


async def test_full_fixture_crawl(clean_db, settings):
    hits_before = canary_hits()
    source_id, job_id = create(settings, f"{BASE}/")
    assert await run(job_id, settings) == "published"
    pages = pages_of(source_id)

    def md(path: str) -> str:
        return pages[f"{BASE}{path}"].normalized_markdown or ""

    # Content extracted from the rendered pages.
    assert "Saturday: 09:00–13:00, by appointment only" in md("/hours")
    assert "Sunday: closed" in md("/hours")
    assert "up to 2 hours" in md("/branches/riverside")  # inserted by JavaScript
    assert "Price (EUR)" in md("/prices") and "| 80" in md("/prices")
    assert "Emergency line: +00 555 0199" in md("/")  # footer fact kept once, on the seed page
    assert "Emergency line" not in md("/hours")
    assert all("cookies" not in (p.normalized_markdown or "").lower() for p in pages.values())

    # Scope, robots and failure handling.
    assert pages[f"{BASE}/blog/"].error_code == "EXCLUDED_PATH"
    assert pages[f"{BASE}/private/staff"].error_code == "ROBOTS_DISALLOWED"
    assert pages[f"{BASE}/files/price-list.pdf"].error_code == "UNSUPPORTED_TYPE"
    assert pages[f"{BASE}/team"].outcome == "not_found"
    assert pages[f"{BASE}/broken"].outcome == "transient_failed"
    assert pages[f"{BASE}/go/partner"].outcome == "blocked"
    assert pages[f"{BASE}/go/status"].outcome == "blocked"
    assert pages[f"{BASE}/services/"].error_code == "DUPLICATE"
    assert pages[f"{BASE}/old-hours"].error_code == "DUPLICATE"
    assert not any("example.org" in url for url in pages)

    with session_scope() as session:
        job = session.get(IngestionJob, job_id)
        assert job.stage == "succeeded_with_warnings"
        assert job.counters["imported"] >= 12
        assert job.counters["attempted"] <= 30
    # No request ever reached the private canary (direct IP, rebind hostname or redirect).
    assert canary_hits() == hits_before


async def test_refresh_scenarios_replace_retire_and_preserve(clean_db, settings):
    source_id, job_id = create(settings, f"{BASE}/")
    assert await run(job_id, settings) == "published"
    with session_scope() as session:
        v1 = session.get(Source, source_id).active_version_id

    # v2: Central Saturday hours change and the whitening page returns 410 Gone.
    set_scenario("v2")
    with session_scope() as session:
        refresh = source_service.refresh_source(session, settings, source_id)
    assert await run(refresh.id, settings) == "published"
    pages = pages_of(source_id)
    assert "Saturday: 10:00–14:00, by appointment only" in pages[f"{BASE}/hours"].normalized_markdown
    assert pages[f"{BASE}/services/whitening"].outcome == "not_found"
    assert pages[f"{BASE}/services/whitening"].chunk_count == 0
    with session_scope() as session:
        source = session.get(Source, source_id)
        v2 = source.active_version_id
        assert v2 != v1
        warnings = session.get(SourceVersion, v2).warnings
        assert any(w["code"] == "PAGES_RETIRED" and f"{BASE}/services/whitening" in w["urls"] for w in warnings)
        assert session.get(SourceVersion, v1).status == "published"  # old version kept, immutable

    # outage: a previously indexed page fails transiently -> keep serving v2.
    set_scenario("outage")
    with session_scope() as session:
        failing = source_service.refresh_source(session, settings, source_id)
    assert await run(failing.id, settings) == "failed"
    with session_scope() as session:
        job = session.get(IngestionJob, failing.id)
        assert job.error_code == "REFRESH_INCOMPLETE"
        assert session.get(Source, source_id).active_version_id == v2
        assert session.get(SourceVersion, job.target_version_id).status == "abandoned"


async def test_page_scope_and_page_cap(clean_db, settings):
    source_id, job_id = create(settings, f"{BASE}/branches/riverside", scope="page")
    assert await run(job_id, settings) == "published"
    pages = pages_of(source_id)
    assert list(pages) == [f"{BASE}/branches/riverside"]

    source_id, job_id = create(settings, f"{BASE}/", max_pages=4)
    assert await run(job_id, settings) == "published"
    pages = pages_of(source_id)
    attempted = [p for p in pages.values() if p.fetched_at is not None]
    assert len(attempted) == 4
    assert any(p.error_code == "PAGE_LIMIT" for p in pages.values())
