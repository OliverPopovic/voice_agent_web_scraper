"""Execute one leased ingestion job end to end."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, update

from app.config import CHUNKER_VERSION, EXTRACTION_VERSION, HARD_MAX_PAGES, Settings
from app.db import session_scope
from app.errors import AppError
from app.models import IndexProfile, IngestionJob, Page, Source, SourceVersion, empty_counters
from app.providers.robots import RobotsPolicy, fetch_robots
from app.services import jobs as job_service
from app.services.embedding_index import embed_version
from app.services.indexing import build_chunks, chunk_warnings
from app.services.ingestion import CrawlConfig, CrawlStopped, Fetcher, PageRecord, SiteCrawler
from app.services.publishing import abandon_version, evaluate_publication, publish_version

logger = logging.getLogger("app.worker.runner")

FetcherFactory = Callable[[Settings, str], AbstractAsyncContextManager[Fetcher]]
RobotsLoader = Callable[[str, Settings], Any]


def default_fetcher_factory(settings: Settings, hostname: str):
    from app.providers.crawl4ai_fetcher import Crawl4AIFetcher

    return Crawl4AIFetcher(settings, hostname)


async def default_robots_loader(seed_url: str, settings: Settings) -> RobotsPolicy:
    return await fetch_robots(seed_url, proxy=settings.egress_proxy_url, user_agent=settings.crawl_user_agent)


@dataclass
class JobSignals:
    """Set by the heartbeat thread; read by the crawler between page fetches."""

    cancel: threading.Event = field(default_factory=threading.Event)
    lease_lost: threading.Event = field(default_factory=threading.Event)

    def should_stop(self) -> bool:
        return self.cancel.is_set() or self.lease_lost.is_set()


class DbPageSink:
    def __init__(self, version_id: uuid.UUID) -> None:
        self.version_id = version_id

    def add(self, record: PageRecord) -> uuid.UUID:
        with session_scope() as session:
            page = Page(
                version_id=self.version_id,
                canonical_url=record.canonical_url,
                original_url=record.original_url,
                final_url=record.final_url,
                depth=record.depth,
                title=record.title,
                heading_metadata=record.headings,
                normalized_markdown=record.markdown,
                content_hash=record.content_hash,
                http_status=record.http_status,
                fetched_at=record.fetched_at,
                outcome=record.outcome,
                error_code=record.error_code,
                error_detail=(record.error_detail or None) and record.error_detail[:500],
                flags=record.flags,
            )
            session.add(page)
            session.flush()
            return page.id

    def update_content(self, record: PageRecord) -> None:
        with session_scope() as session:
            session.execute(
                update(Page)
                .where(Page.id == record.page_id)
                .values(
                    normalized_markdown=record.markdown,
                    content_hash=record.content_hash,
                    outcome=record.outcome,
                    error_code=record.error_code,
                )
            )


@dataclass
class PreparedJob:
    job_id: uuid.UUID
    source_id: uuid.UUID
    version_id: uuid.UUID
    profile_key: str
    profile_provider: str
    crawl: CrawlConfig
    previous_pages: dict[str, int] | None
    source_name: str


class ProgressWriter:
    """Writes counters/stage to the job row, throttled to keep the DB quiet."""

    def __init__(self, job_id: uuid.UUID, worker_id: str, min_interval: float = 0.5) -> None:
        self.job_id = job_id
        self.worker_id = worker_id
        self.min_interval = min_interval
        self._last = 0.0
        self.stage = "discovering"

    def __call__(self, counters: dict[str, int]) -> None:
        stage = "fetching" if counters.get("attempted", 0) > 0 else "discovering"
        now = time.monotonic()
        if stage == self.stage and now - self._last < self.min_interval:
            return
        self.stage = stage
        self._last = now
        job_service.update_progress(self.job_id, self.worker_id, stage=stage, counters=counters)

    def flush(self, counters: dict[str, int], stage: str | None = None) -> None:
        if stage:
            self.stage = stage
        job_service.update_progress(self.job_id, self.worker_id, stage=stage, counters=counters)


def _prepare(job_id: uuid.UUID, worker_id: str, settings: Settings) -> PreparedJob | None:
    """Reconcile, cancel or start a fresh staging attempt. Returns None when nothing to run."""
    with session_scope() as session:
        job = session.execute(select(IngestionJob).where(IngestionJob.id == job_id).with_for_update()).scalar_one()
        if job.lease_owner != worker_id:
            return None
        source = session.execute(select(Source).where(Source.id == job.source_id).with_for_update()).scalar_one()

        # Crash after publication: never publish twice, just reconcile the job record.
        if job.target_version_id is not None and source.active_version_id == job.target_version_id:
            job_service.finish_job(session, job, "succeeded")
            logger.info("job reconciled after recovery", extra={"job_id": str(job.id)})
            return None
        if source.deleted_at is not None or job.cancel_requested:
            abandon_version(session, job.target_version_id)
            job_service.finish_job(session, job, "cancelled", error_code="CANCELLED",
                                   error_summary="The source was deleted or the job cancelled.")
            return None

        # A previous attempt's staging version is abandoned; each attempt starts clean.
        abandon_version(session, job.target_version_id)
        profile = session.get(IndexProfile, job.index_profile_id)
        next_sequence = (
            session.scalar(select(func.max(SourceVersion.sequence)).where(SourceVersion.source_id == source.id)) or 0
        ) + 1
        version = SourceVersion(
            source_id=source.id,
            sequence=next_sequence,
            status="staging",
            index_profile_id=job.index_profile_id,
            extraction_version=EXTRACTION_VERSION,
            chunker_version=CHUNKER_VERSION,
            coverage={},
            warnings=[],
        )
        session.add(version)
        session.flush()
        job.target_version_id = version.id
        job.stage = "discovering"
        job.counters = empty_counters()
        job.warnings = []
        job.error_code = None
        job.error_summary = None

        previous_pages: dict[str, int] | None = None
        if source.active_version_id is not None:
            rows = session.execute(
                select(Page.canonical_url, Page.depth).where(
                    Page.version_id == source.active_version_id, Page.outcome == "imported"
                )
            ).all()
            previous_pages = {url: depth for url, depth in rows}

        crawl = CrawlConfig(
            seed_url=source.normalized_url,
            hostname=source.hostname,
            scope=source.scope,
            excluded_paths=list(source.excluded_paths or []),
            max_pages=min(source.max_pages, HARD_MAX_PAGES),
            stay_under_start_path=source.stay_under_start_path,
            max_depth=settings.crawl_max_depth if source.scope == "site" else 0,
            concurrency=settings.crawl_concurrency,
            min_interval_seconds=settings.crawl_min_page_interval_seconds,
            max_attempts=settings.crawl_max_attempts,
            job_timeout_seconds=settings.crawl_job_timeout_seconds,
            max_html_bytes=settings.crawl_max_html_bytes,
            max_text_chars=settings.crawl_max_text_chars,
            query_variant_cap=settings.crawl_query_variant_cap,
            robots_token=settings.crawl_robots_token,
            recheck=sorted((previous_pages or {}).items()),
            allow_www_sibling_redirect=settings.crawl_allow_any_public_host,
        )
        return PreparedJob(
            job_id=job.id,
            source_id=source.id,
            version_id=version.id,
            profile_key=profile.key,
            profile_provider=profile.provider,
            crawl=crawl,
            previous_pages=previous_pages,
            source_name=source.name,
        )


def _finish(job_id: uuid.UUID, stage: str, *, version_id: uuid.UUID | None, error_code: str | None = None,
            error_summary: str | None = None, counters: dict[str, int] | None = None,
            warnings: list[dict[str, Any]] | None = None) -> None:
    with session_scope() as session:
        job = session.execute(select(IngestionJob).where(IngestionJob.id == job_id).with_for_update()).scalar_one()
        abandon_version(session, version_id)
        if counters is not None:
            job.counters = dict(counters)
        if warnings is not None:
            job.warnings = list(warnings)
        job_service.finish_job(session, job, stage, error_code=error_code, error_summary=error_summary)


async def execute_job(
    job_id: uuid.UUID,
    worker_id: str,
    settings: Settings,
    signals: JobSignals,
    *,
    fetcher_factory: FetcherFactory = default_fetcher_factory,
    robots_loader: RobotsLoader = default_robots_loader,
) -> str:
    prepared = _prepare(job_id, worker_id, settings)
    if prepared is None:
        return "skipped"
    log_extra = {"job_id": str(job_id), "source_id": str(prepared.source_id), "version_id": str(prepared.version_id)}
    logger.info("job started", extra=log_extra)
    progress = ProgressWriter(job_id, worker_id)
    counters = empty_counters()
    try:
        robots = await robots_loader(prepared.crawl.seed_url, settings)
        async with fetcher_factory(settings, prepared.crawl.hostname) as fetcher:
            crawler = SiteCrawler(
                prepared.crawl,
                fetcher,
                robots,
                DbPageSink(prepared.version_id),
                should_stop=signals.should_stop,
                on_progress=progress,
            )
            summary = await crawler.run()
        counters = summary.counters
        if signals.should_stop():
            raise CrawlStopped()

        # Decide first: a refresh that cannot be published never pays for chunking/embedding.
        decision = evaluate_publication(summary, prepared.previous_pages)
        if not decision.publish:
            progress.flush(counters)
            _finish(job_id, "failed", version_id=prepared.version_id, error_code=decision.error_code,
                    error_summary=decision.error_summary, counters=counters, warnings=decision.warnings)
            logger.info("job failed", extra={**log_extra, "error_code": decision.error_code})
            return "failed"

        progress.flush(counters, stage="chunking")
        chunk_summary = build_chunks(prepared.version_id, prepared.source_name, settings)
        decision.warnings.extend(chunk_warnings(chunk_summary))
        summary.coverage["chunks"] = chunk_summary["chunks"]
        if signals.should_stop():
            raise CrawlStopped()

        progress.flush(counters, stage="indexing")
        if prepared.profile_provider == "openai":
            usage = await embed_version(prepared.version_id, prepared.profile_key, settings, signals.should_stop)
            job_service.update_progress(job_id, worker_id, usage={"embeddings": usage})
        if signals.should_stop():
            raise CrawlStopped()

        progress.flush(counters, stage="publishing")
        with session_scope() as session:
            outcome = publish_version(
                session, job_id, prepared.version_id, decision, coverage=summary.coverage, counters=counters
            )
        logger.info("job finished", extra={**log_extra, "outcome": outcome, "counters": counters})
        return outcome
    except CrawlStopped:
        if signals.lease_lost.is_set():
            logger.warning("lease lost; leaving job to its new owner", extra=log_extra)
            return "lease_lost"
        _finish(job_id, "cancelled", version_id=prepared.version_id, error_code="CANCELLED",
                error_summary="The source was deleted or the job cancelled.", counters=counters)
        logger.info("job cancelled", extra=log_extra)
        return "cancelled"
    except AppError as exc:
        # Operational failures (e.g. OPENAI_NOT_CONFIGURED, PROVIDER_RATE_LIMITED) keep their code.
        logger.warning("job failed with operational error", extra={**log_extra, "error_code": exc.code})
        _finish(job_id, "failed", version_id=prepared.version_id, error_code=exc.code,
                error_summary=exc.message, counters=counters)
        return "failed"
    except Exception as exc:
        logger.exception("job crashed", extra=log_extra)
        _finish(job_id, "failed", version_id=prepared.version_id, error_code="INTERNAL_ERROR",
                error_summary=f"{type(exc).__name__}: {exc}"[:500], counters=counters)
        return "failed"
