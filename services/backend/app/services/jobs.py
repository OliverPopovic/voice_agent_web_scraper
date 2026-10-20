"""Durable ingestion jobs: enqueue, lease (SKIP LOCKED), heartbeat, recovery, completion.

The API only inserts jobs; the worker leases them from PostgreSQL. A crashed worker's lease
expires and the job is picked up again (bounded by max_attempts). A worker restarting with
the same hostname reclaims its own leases immediately.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import session_scope
from app.errors import source_busy
from app.models import ACTIVE_STAGES, TERMINAL_STAGES, IngestionJob, Source, empty_counters

_ACTIVE_SQL = ", ".join(f"'{stage}'" for stage in ACTIVE_STAGES if stage != "queued")


def enqueue_job(session: Session, source: Source, kind: str, profile_id: uuid.UUID, max_attempts: int) -> IngestionJob:
    """Insert a queued job; the partial unique index rejects a second active job (SOURCE_BUSY)."""
    job = IngestionJob(
        source_id=source.id,
        kind=kind,
        stage="queued",
        index_profile_id=profile_id,
        counters=empty_counters(),
        warnings=[],
        usage={},
        max_attempts=max_attempts,
    )
    try:
        with session.begin_nested():
            session.add(job)
            session.flush()
    except IntegrityError as exc:
        raise source_busy() from exc
    return job


def latest_job(session: Session, source_id: uuid.UUID) -> IngestionJob | None:
    return session.scalars(
        select(IngestionJob)
        .where(IngestionJob.source_id == source_id)
        .order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc())
        .limit(1)
    ).first()


def active_job(session: Session, source_id: uuid.UUID) -> IngestionJob | None:
    return session.scalars(
        select(IngestionJob).where(
            IngestionJob.source_id == source_id, IngestionJob.stage.not_in(TERMINAL_STAGES)
        )
    ).first()


def lease_next_job(worker_id: str, lease_seconds: int) -> uuid.UUID | None:
    """Atomically lease the oldest runnable job (queued, or active with an expired/own lease)."""
    with session_scope() as session:
        row = session.execute(
            text(
                f"""
                UPDATE ingestion_jobs
                   SET lease_owner = :owner,
                       lease_expires_at = now() + make_interval(secs => :lease),
                       heartbeat_at = now(),
                       attempts = attempts + 1,
                       -- Leaving 'queued' is part of the lease, so no other worker can take it.
                       stage = CASE WHEN stage = 'queued' THEN 'discovering' ELSE stage END,
                       started_at = COALESCE(started_at, now())
                 WHERE id = (
                       SELECT id FROM ingestion_jobs
                        WHERE attempts < max_attempts
                          AND (stage = 'queued'
                               OR (stage IN ({_ACTIVE_SQL})
                                   AND (lease_expires_at < now() OR lease_owner = :owner)))
                        ORDER BY created_at, id
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1)
             RETURNING id
                """
            ),
            {"owner": worker_id, "lease": lease_seconds},
        ).first()
        return row[0] if row else None


def fail_exhausted_jobs() -> int:
    """Jobs whose lease expired after the last allowed attempt become failed (never stuck)."""
    with session_scope() as session:
        result = session.execute(
            text(
                f"""
                UPDATE ingestion_jobs
                   SET stage = 'failed',
                       error_code = 'ATTEMPTS_EXHAUSTED',
                       error_summary = 'The worker stopped responding during every allowed attempt.',
                       completed_at = now(),
                       lease_owner = NULL
                 WHERE stage IN ('queued', {_ACTIVE_SQL})
                   AND attempts >= max_attempts
                   AND (lease_expires_at IS NULL OR lease_expires_at < now())
                """
            )
        )
        return result.rowcount or 0


@dataclass
class HeartbeatResult:
    lease_held: bool
    cancel_requested: bool


def heartbeat(job_id: uuid.UUID, worker_id: str, lease_seconds: int) -> HeartbeatResult:
    with session_scope() as session:
        row = session.execute(
            text(
                """
                UPDATE ingestion_jobs j
                   SET heartbeat_at = now(),
                       lease_expires_at = now() + make_interval(secs => :lease)
                  FROM sources s
                 WHERE j.id = :job_id AND j.lease_owner = :owner AND s.id = j.source_id
             RETURNING j.cancel_requested OR s.deleted_at IS NOT NULL
                """
            ),
            {"job_id": job_id, "owner": worker_id, "lease": lease_seconds},
        ).first()
        if row is None:
            return HeartbeatResult(lease_held=False, cancel_requested=False)
        return HeartbeatResult(lease_held=True, cancel_requested=bool(row[0]))


def update_progress(
    job_id: uuid.UUID,
    worker_id: str,
    *,
    stage: str | None = None,
    counters: dict[str, int] | None = None,
    warnings: list[dict[str, Any]] | None = None,
    target_version_id: uuid.UUID | None = None,
    usage: dict[str, Any] | None = None,
) -> bool:
    values: dict[str, Any] = {}
    if stage is not None:
        values["stage"] = stage
    if counters is not None:
        values["counters"] = dict(counters)
    if warnings is not None:
        values["warnings"] = list(warnings)
    if target_version_id is not None:
        values["target_version_id"] = target_version_id
    if usage is not None:
        values["usage"] = dict(usage)
    if not values:
        return True
    with session_scope() as session:
        result = session.execute(
            update(IngestionJob)
            .where(IngestionJob.id == job_id, IngestionJob.lease_owner == worker_id)
            .values(**values)
        )
        return bool(result.rowcount)


def finish_job(
    session: Session,
    job: IngestionJob,
    stage: str,
    *,
    error_code: str | None = None,
    error_summary: str | None = None,
) -> None:
    assert stage in TERMINAL_STAGES
    job.stage = stage
    job.error_code = error_code
    job.error_summary = (error_summary or None) and error_summary[:500]
    job.completed_at = datetime.now(UTC)
    job.lease_owner = None
    job.lease_expires_at = None


def job_to_dict(job: IngestionJob) -> dict[str, Any]:
    return {
        "id": str(job.id),
        "source_id": str(job.source_id),
        "kind": job.kind,
        "stage": job.stage,
        "active": job.stage not in TERMINAL_STAGES,
        "counters": job.counters or empty_counters(),
        "warnings": job.warnings or [],
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "target_version_id": str(job.target_version_id) if job.target_version_id else None,
        "cancel_requested": job.cancel_requested,
        "error": (
            {"code": job.error_code, "message": job.error_summary} if job.error_code or job.error_summary else None
        ),
        "usage": job.usage or {},
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "heartbeat_at": job.heartbeat_at.isoformat() if job.heartbeat_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
    }
