from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, new_uuid

ACTIVE_STAGES = ("queued", "discovering", "fetching", "chunking", "indexing", "publishing")
TERMINAL_STAGES = ("succeeded", "succeeded_with_warnings", "failed", "cancelled")
JOB_KINDS = ("initial", "refresh", "retry")


def empty_counters() -> dict[str, int]:
    return {"discovered": 0, "attempted": 0, "imported": 0, "failed": 0, "skipped": 0, "truncated": 0}


class IngestionJob(CreatedAtMixin, Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        # At most one non-terminal job per source: duplicates are rejected with 409.
        Index(
            "uq_ingestion_jobs_one_active_per_source",
            "source_id",
            unique=True,
            postgresql_where=text(
                "stage NOT IN ('succeeded', 'succeeded_with_warnings', 'failed', 'cancelled')"
            ),
        ),
        Index("ix_ingestion_jobs_stage_lease", "stage", "lease_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    source_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sources.id"), nullable=False, index=True)
    target_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("source_versions.id"))
    index_profile_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("index_profiles.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    stage: Mapped[str] = mapped_column(String(30), nullable=False, default="queued")
    counters: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False, default=empty_counters)
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    lease_owner: Mapped[str | None] = mapped_column(String(200))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_summary: Mapped[str | None] = mapped_column(String(500))
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    current_job_id: Mapped[uuid.UUID | None] = mapped_column()
