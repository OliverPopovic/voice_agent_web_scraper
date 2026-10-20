"""Readiness and configuration status (never includes credential values)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import HARD_MAX_PAGES, Settings
from app.db import database_ready
from app.errors import AppError
from app.models import IndexProfile, Source, SourceVersion, WorkerHeartbeat
from app.services.profiles import current_profile_spec

WORKER_STALE_AFTER = timedelta(seconds=30)


def worker_status(session: Session) -> dict[str, Any]:
    last_seen = session.scalar(select(func.max(WorkerHeartbeat.last_seen_at)))
    ready = last_seen is not None and datetime.now(UTC) - last_seen < WORKER_STALE_AFTER
    return {"ready": ready, "last_seen_at": last_seen.isoformat() if last_seen else None}


def source_compatibility(session: Session, profile_key: str | None) -> dict[str, int]:
    rows = session.execute(
        select(Source.id, IndexProfile.key)
        .outerjoin(SourceVersion, SourceVersion.id == Source.active_version_id)
        .outerjoin(IndexProfile, IndexProfile.id == SourceVersion.index_profile_id)
        .where(Source.deleted_at.is_(None))
    ).all()
    counts = {"total": len(rows), "compatible": 0, "incompatible": 0, "without_active_version": 0}
    for _, key in rows:
        if key is None:
            counts["without_active_version"] += 1
        elif key == profile_key:
            counts["compatible"] += 1
        else:
            counts["incompatible"] += 1
    return counts


def system_status(session: Session, settings: Settings) -> dict[str, Any]:
    profile_key: str | None
    profile_error: str | None = None
    try:
        profile_key = current_profile_spec(settings).key
    except AppError as exc:
        profile_key = None
        profile_error = exc.message

    db_ok = database_ready()
    status: dict[str, Any] = {
        "mode": settings.ai_mode,
        "mode_label": (
            "Offline demo — scripted/extractive responses; no OpenAI calls."
            if settings.ai_mode == "mock"
            else "Live OpenAI mode"
        ),
        "chat_model": settings.openai_chat_model,
        "embedding_model": settings.openai_embedding_model,
        "embedding_dimensions": settings.openai_embedding_dimensions,
        "key_configured": settings.key_configured,
        "index_profile": profile_key,
        "index_profile_error": profile_error,
        "database": {"ready": db_ok},
        "worker": {"ready": False, "last_seen_at": None},
        "sources": None,
        "crawl": {
            "allowed_hosts": sorted(settings.allowed_hosts),
            "allow_any_public_host": settings.crawl_allow_any_public_host,
            "max_pages_default": settings.crawl_max_pages,
            "max_pages_hard_limit": HARD_MAX_PAGES,
            "max_depth": settings.crawl_max_depth,
            "concurrency": settings.crawl_concurrency,
        },
        "fixture_exception_active": settings.fixture_exception_active,
        "live_tests_enabled": settings.live_tests_enabled,
    }
    if settings.ai_mode == "openai" and not settings.key_configured:
        status["configuration_error"] = "OPENAI_NOT_CONFIGURED"
    if db_ok:
        status["worker"] = worker_status(session)
        status["sources"] = source_compatibility(session, profile_key)
    return status
