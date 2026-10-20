"""Version publication (`publish_version`) and the partial-failure policy.

Published versions are immutable. A refresh builds a separate staging version and only a
successful transaction replaces `sources.active_version_id`. Deletion/cancellation is
re-checked inside that transaction (row lock on the source), so a deleted source can never be
republished.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import IngestionJob, Source, SourceVersion
from app.services.ingestion import CrawlSummary, PageRecord
from app.services.jobs import finish_job


@dataclass
class PublicationDecision:
    publish: bool
    final_stage: str  # succeeded | succeeded_with_warnings | failed
    error_code: str | None = None
    error_summary: str | None = None
    warnings: list[dict[str, Any]] = field(default_factory=list)
    retired_urls: list[str] = field(default_factory=list)


def _fail(code: str, summary: str, warnings: list[dict[str, Any]]) -> PublicationDecision:
    return PublicationDecision(False, "failed", code, summary, warnings)


def _success(warnings: list[dict[str, Any]], retired: list[str] | None = None) -> PublicationDecision:
    return PublicationDecision(
        True, "succeeded_with_warnings" if warnings else "succeeded", warnings=warnings, retired_urls=retired or []
    )


def evaluate_publication(summary: CrawlSummary, previous_pages: dict[str, int] | None) -> PublicationDecision:
    """Decide whether the staging version may replace the active one.

    `previous_pages` maps canonical URL -> depth for the imported pages of the currently active
    version, or is None for an initial import.
    """
    warnings = list(summary.warnings)
    seed = summary.seed_record
    imported = summary.imported()

    if previous_pages is None:
        if seed is None or seed.outcome != "imported":
            reason = (seed.error_code or seed.outcome) if seed else "NOT_FETCHED"
            return _fail("SEED_FAILED", f"The start page could not be imported ({reason}).", warnings)
        if not imported:
            return _fail("NO_USABLE_PAGES", "No usable pages were imported.", warnings)
        return _success(warnings)

    if seed is None or seed.outcome != "imported":
        reason = (seed.error_code or seed.outcome) if seed else "NOT_FETCHED"
        return _fail(
            "REFRESH_SEED_FAILED",
            f"The start page could not be refreshed ({reason}); the previous version stays active.",
            warnings,
        )

    by_canonical: dict[str, PageRecord] = {record.canonical_url: record for record in summary.records}
    by_original: dict[str, PageRecord] = {record.original_url: record for record in summary.records}
    unreconciled: list[dict[str, str]] = []
    retired: list[str] = []
    for url in sorted(previous_pages):
        record = by_canonical.get(url) or by_original.get(url)
        if record is None:
            unreconciled.append({"url": url, "reason": "NOT_RECHECKED"})
        elif record.outcome == "imported" or (record.outcome == "skipped" and record.error_code == "DUPLICATE"):
            continue
        elif record.outcome == "not_found":
            retired.append(url)
        else:
            unreconciled.append({"url": url, "reason": record.error_code or record.outcome})

    if unreconciled:
        warnings.append({"code": "COVERAGE_UNRECONCILED", "count": len(unreconciled), "pages": unreconciled[:20]})
        return _fail(
            "REFRESH_INCOMPLETE",
            f"{len(unreconciled)} previously indexed page(s) could not be rechecked; "
            "the previous version stays active.",
            warnings,
        )
    if retired:
        warnings.append({"code": "PAGES_RETIRED", "count": len(retired), "urls": retired[:20]})
    if not imported:
        return _fail("NO_USABLE_PAGES", "No usable pages were imported.", warnings)
    return _success(warnings, retired)


def abandon_version(session: Session, version_id: uuid.UUID | None) -> None:
    if version_id is None:
        return
    version = session.get(SourceVersion, version_id)
    if version is not None and version.status == "staging":
        version.status = "abandoned"


def publish_version(
    session: Session,
    job_id: uuid.UUID,
    version_id: uuid.UUID,
    decision: PublicationDecision,
    *,
    coverage: dict[str, Any],
    counters: dict[str, int],
) -> str:
    """Atomically activate the staging version. Returns published | cancelled | already_published."""
    job = session.execute(select(IngestionJob).where(IngestionJob.id == job_id).with_for_update()).scalar_one()
    source = session.execute(select(Source).where(Source.id == job.source_id).with_for_update()).scalar_one()
    version = session.execute(
        select(SourceVersion).where(SourceVersion.id == version_id).with_for_update()
    ).scalar_one()
    job.counters = dict(counters)
    job.warnings = list(decision.warnings)

    if source.deleted_at is not None or job.cancel_requested:
        abandon_version(session, version.id)
        finish_job(session, job, "cancelled", error_code="CANCELLED", error_summary="The source was deleted or the job cancelled.")
        return "cancelled"
    if version.status == "published" and source.active_version_id == version.id:
        finish_job(session, job, decision.final_stage)
        return "already_published"
    if version.status != "staging":
        finish_job(session, job, "failed", error_code="VERSION_NOT_STAGING", error_summary="Version is no longer staging.")
        return "cancelled"

    now = datetime.now(UTC)
    version.status = "published"
    version.published_at = now
    version.coverage = dict(coverage)
    version.warnings = list(decision.warnings)
    source.active_version_id = version.id
    source.last_successful_import_at = now
    finish_job(session, job, decision.final_stage)
    return "published"
