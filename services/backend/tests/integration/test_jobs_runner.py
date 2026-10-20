"""Durable jobs and the worker runner against real PostgreSQL (fake fetcher, no browser)."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from app.config import Settings
from app.db import session_scope
from app.models import IngestionJob, Page, Source, SourceVersion
from app.seed import DEMO_AGENT_ID
from app.services import jobs as job_service
from app.services import sources as source_service
from app.services.publishing import PublicationDecision, publish_version
from app.worker.runner import JobSignals, execute_job
from tests.fakes import BASE, FakeFetcher, allow_all, clinic_site, result

SETTINGS = Settings(
    crawl_allowed_hosts="clinic.fixture.test",
    crawl_min_page_interval_seconds=0.2,
    crawl_max_attempts=2,
    egress_proxy_url=None,
)


def fast_site(**kwargs):
    pages = clinic_site(**kwargs)
    pages.pop(f"{BASE}/broken")  # avoid retry backoff in these tests
    return pages


def new_source(url: str = f"{BASE}/", scope: str = "site") -> tuple[uuid.UUID, uuid.UUID]:
    with session_scope() as session:
        created = source_service.create_source(
            session, SETTINGS, DEMO_AGENT_ID, name="Clinic", url=url, scope=scope, excluded_paths=["/blog"], max_pages=None
        )
        return created.source.id, created.job.id


async def run_job(job_id: uuid.UUID, pages, worker: str = "worker-a", signals: JobSignals | None = None) -> str:
    leased = job_service.lease_next_job(worker, 60)
    assert leased == job_id

    def factory(settings, host):
        return FakeFetcher(pages)

    async def robots_loader(seed, settings):
        return allow_all()

    return await execute_job(
        job_id, worker, SETTINGS, signals or JobSignals(), fetcher_factory=factory, robots_loader=robots_loader
    )


def job_row(job_id) -> IngestionJob:
    with session_scope() as session:
        return session.get(IngestionJob, job_id)


def source_row(source_id) -> Source:
    with session_scope() as session:
        return session.get(Source, source_id)


def test_lease_hands_each_job_to_one_worker(clean_db):
    _, job_a = new_source()
    _, job_b = new_source(url=f"{BASE}/hours", scope="page")
    first = job_service.lease_next_job("worker-a", 60)
    second = job_service.lease_next_job("worker-b", 60)
    assert {first, second} == {job_a, job_b}
    assert job_service.lease_next_job("worker-c", 60) is None


def test_expired_lease_is_recovered_by_another_worker(clean_db):
    _, job_id = new_source()
    assert job_service.lease_next_job("worker-a", 60) == job_id
    with session_scope() as session:
        job = session.get(IngestionJob, job_id)
        job.stage = "fetching"
        job.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert job_service.lease_next_job("worker-b", 60) == job_id
    job = job_row(job_id)
    assert job.lease_owner == "worker-b" and job.attempts == 2


def test_restarted_worker_reclaims_its_own_lease_immediately(clean_db):
    _, job_id = new_source()
    assert job_service.lease_next_job("worker-a", 60) == job_id
    with session_scope() as session:
        session.get(IngestionJob, job_id).stage = "fetching"
    assert job_service.lease_next_job("worker-b", 60) is None  # lease still valid for others
    assert job_service.lease_next_job("worker-a", 60) == job_id  # same hostname after restart


def test_jobs_never_stay_stuck_after_exhausting_attempts(clean_db):
    _, job_id = new_source()
    with session_scope() as session:
        job = session.get(IngestionJob, job_id)
        job.stage = "fetching"
        job.attempts = job.max_attempts
        job.lease_owner = "dead-worker"
        job.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
    assert job_service.lease_next_job("worker-b", 60) is None
    assert job_service.fail_exhausted_jobs() == 1
    job = job_row(job_id)
    assert job.stage == "failed" and job.error_code == "ATTEMPTS_EXHAUSTED"


def test_heartbeat_extends_lease_and_reports_deletion(clean_db):
    source_id, job_id = new_source()
    job_service.lease_next_job("worker-a", 15)
    before = job_row(job_id).lease_expires_at
    beat = job_service.heartbeat(job_id, "worker-a", 120)
    assert beat.lease_held and not beat.cancel_requested
    assert job_row(job_id).lease_expires_at > before
    assert not job_service.heartbeat(job_id, "worker-b", 120).lease_held
    with session_scope() as session:
        source_service.delete_source(session, source_id)
    assert job_service.heartbeat(job_id, "worker-a", 120).cancel_requested


async def test_initial_import_publishes_a_version(clean_db):
    source_id, job_id = new_source()
    outcome = await run_job(job_id, fast_site())
    assert outcome == "published"
    job = job_row(job_id)
    assert job.stage == "succeeded_with_warnings"  # skips/blocked pages are reported
    source = source_row(source_id)
    assert source.active_version_id == job.target_version_id
    assert source.last_successful_import_at is not None
    with session_scope() as session:
        version = session.get(SourceVersion, source.active_version_id)
        assert version.status == "published" and version.sequence == 1
        pages = {p.canonical_url: p for p in session.scalars(select(Page).where(Page.version_id == version.id))}
    assert pages[f"{BASE}/hours"].outcome == "imported"
    assert "09:00–13:00" in pages[f"{BASE}/hours"].normalized_markdown
    # Site-wide footer kept on the seed page only.
    assert "Emergency line" in pages[f"{BASE}/"].normalized_markdown
    assert "Emergency line" not in pages[f"{BASE}/hours"].normalized_markdown
    assert job.counters["imported"] == sum(1 for p in pages.values() if p.outcome == "imported")


async def test_refresh_replaces_facts_and_retires_gone_pages(clean_db):
    source_id, job_id = new_source()
    assert await run_job(job_id, fast_site()) == "published"
    first_version = source_row(source_id).active_version_id

    with session_scope() as session:
        refresh = source_service.refresh_source(session, SETTINGS, source_id)
    assert await run_job(refresh.id, fast_site(saturday="10:00–14:00", whitening_status=410)) == "published"
    source = source_row(source_id)
    assert source.active_version_id != first_version
    with session_scope() as session:
        old = session.get(SourceVersion, first_version)
        assert old.status == "published"  # immutable, just no longer active
        pages = {p.canonical_url: p for p in session.scalars(select(Page).where(Page.version_id == source.active_version_id))}
        warnings = session.get(SourceVersion, source.active_version_id).warnings
    assert "10:00–14:00" in pages[f"{BASE}/hours"].normalized_markdown
    assert pages[f"{BASE}/services/whitening"].outcome == "not_found"
    assert any(w["code"] == "PAGES_RETIRED" for w in warnings)


async def test_failed_refresh_keeps_previous_version_active(clean_db):
    source_id, job_id = new_source()
    assert await run_job(job_id, fast_site()) == "published"
    active = source_row(source_id).active_version_id

    with session_scope() as session:
        refresh = source_service.refresh_source(session, SETTINGS, source_id)
    assert await run_job(refresh.id, fast_site(hours_status=503)) == "failed"
    job = job_row(refresh.id)
    assert job.error_code == "REFRESH_INCOMPLETE"
    assert source_row(source_id).active_version_id == active
    with session_scope() as session:
        assert session.get(SourceVersion, job.target_version_id).status == "abandoned"


async def test_crash_after_publication_is_reconciled_not_republished(clean_db):
    source_id, job_id = new_source()
    assert await run_job(job_id, fast_site()) == "published"
    with session_scope() as session:
        job = session.get(IngestionJob, job_id)
        # Simulate: the worker died after the publish transaction but before marking the job.
        job.stage = "publishing"
        job.lease_owner = "dead-worker"
        job.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)
        versions_before = session.scalar(select(func.count()).select_from(SourceVersion))
    assert await run_job(job_id, fast_site(), worker="worker-b") == "skipped"
    assert job_row(job_id).stage == "succeeded"
    with session_scope() as session:
        assert session.scalar(select(func.count()).select_from(SourceVersion)) == versions_before


async def test_deleted_source_cannot_publish(clean_db):
    source_id, job_id = new_source()
    job_service.lease_next_job("worker-a", 60)
    with session_scope() as session:
        version = SourceVersion(
            source_id=source_id, sequence=1, status="staging", index_profile_id=session.get(IngestionJob, job_id).index_profile_id,
            extraction_version="extract-v1", chunker_version="chunker-v1", coverage={}, warnings=[],
        )
        session.add(version)
        session.flush()
        version_id = version.id
    with session_scope() as session:
        source_service.delete_source(session, source_id)
    with session_scope() as session:
        outcome = publish_version(
            session, job_id, version_id, PublicationDecision(True, "succeeded"), coverage={}, counters={}
        )
    assert outcome == "cancelled"
    assert source_row(source_id).active_version_id is None
    assert job_row(job_id).stage == "cancelled"


async def test_cancellation_during_crawl_abandons_the_attempt(clean_db):
    source_id, job_id = new_source()
    signals = JobSignals()
    pages = fast_site()

    def hours(call_index):
        signals.cancel.set()  # e.g. the heartbeat saw a delete request
        return result(f"{BASE}/hours", "# Opening hours\nMon 8-20")

    pages[f"{BASE}/hours"] = hours
    assert await run_job(job_id, pages, signals=signals) == "cancelled"
    job = job_row(job_id)
    assert job.stage == "cancelled"
    assert source_row(source_id).active_version_id is None
    with session_scope() as session:
        assert session.get(SourceVersion, job.target_version_id).status == "abandoned"


async def test_failed_initial_import_has_no_active_version_and_can_be_retried(clean_db):
    source_id, job_id = new_source()
    pages = {f"{BASE}/": result(f"{BASE}/", "", status=503)}
    assert await run_job(job_id, pages) == "failed"
    job = job_row(job_id)
    assert job.error_code == "SEED_FAILED"
    assert source_row(source_id).active_version_id is None
    with session_scope() as session:
        retry = source_service.retry_source(session, SETTINGS, source_id)
    assert retry.kind == "retry"
    assert await run_job(retry.id, fast_site()) == "published"
    with session_scope() as session:
        sequences = sorted(v.sequence for v in session.scalars(select(SourceVersion).where(SourceVersion.source_id == source_id)))
    assert sequences == [1, 2]
