"""Knowledge source lifecycle: create, list, inspect, enable/disable, refresh, retry, delete."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import AppError, not_found, retry_not_allowed, source_busy, url_not_allowed
from app.models import (
    TERMINAL_STAGES,
    Agent,
    IndexProfile,
    IngestionJob,
    Page,
    Source,
    SourceVersion,
)
from app.services import jobs as job_service
from app.services.profiles import current_profile_spec, get_or_create_profile
from app.services.urls import UrlRejected, approve_source_url, normalize_excluded_paths


@dataclass
class CreateResult:
    source: Source
    job: IngestionJob | None
    existing: bool


def get_agent(session: Session, agent_id: uuid.UUID) -> Agent:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise not_found("Agent")
    return agent


def get_source(session: Session, source_id: uuid.UUID, *, include_deleted: bool = False) -> Source:
    source = session.get(Source, source_id)
    if source is None or (source.deleted_at is not None and not include_deleted):
        raise not_found("Source")
    return source


def _current_profile(session: Session, settings: Settings) -> IndexProfile:
    return get_or_create_profile(session, current_profile_spec(settings))


def create_source(
    session: Session,
    settings: Settings,
    agent_id: uuid.UUID,
    *,
    name: str,
    url: str,
    scope: str,
    excluded_paths: list[str],
    max_pages: int | None,
    stay_under_start_path: bool = False,
) -> CreateResult:
    get_agent(session, agent_id)
    try:
        approved = approve_source_url(url, settings.allowed_hosts, settings.crawl_allow_any_public_host)
    except UrlRejected as exc:
        raise url_not_allowed(exc.message) from exc

    existing = session.scalars(
        select(Source).where(
            Source.agent_id == agent_id,
            Source.normalized_url == approved.normalized_url,
            Source.scope == scope,
            Source.deleted_at.is_(None),
        )
    ).first()
    if existing is not None:
        return CreateResult(source=existing, job=job_service.latest_job(session, existing.id), existing=True)

    pages = max_pages if max_pages is not None else settings.crawl_max_pages
    if scope == "page":
        pages = 1
    profile = _current_profile(session, settings)
    source = Source(
        agent_id=agent_id,
        name=name.strip(),
        input_url=url.strip(),
        normalized_url=approved.normalized_url,
        hostname=approved.hostname,
        scope=scope,
        excluded_paths=normalize_excluded_paths(excluded_paths),
        max_pages=pages,
        stay_under_start_path=stay_under_start_path and scope == "site",
        enabled=True,
    )
    try:
        with session.begin_nested():
            session.add(source)
            session.flush()
    except IntegrityError:
        # Concurrent duplicate creation: return the winner.
        winner = session.scalars(
            select(Source).where(
                Source.agent_id == agent_id,
                Source.normalized_url == approved.normalized_url,
                Source.scope == scope,
                Source.deleted_at.is_(None),
            )
        ).one()
        return CreateResult(source=winner, job=job_service.latest_job(session, winner.id), existing=True)
    job = job_service.enqueue_job(session, source, "initial", profile.id, settings.job_max_attempts)
    session.commit()
    return CreateResult(source=source, job=job, existing=False)


def update_source(session: Session, source_id: uuid.UUID, *, name: str | None, enabled: bool | None) -> Source:
    source = get_source(session, source_id)
    if name is not None:
        if not name.strip():
            raise AppError("INVALID_INPUT", "Name must not be empty.", 422)
        source.name = name.strip()
    if enabled is not None:
        source.enabled = enabled
    session.commit()
    return source


def refresh_source(session: Session, settings: Settings, source_id: uuid.UUID) -> IngestionJob:
    source = get_source(session, source_id)
    if job_service.active_job(session, source.id) is not None:
        raise source_busy()
    profile = _current_profile(session, settings)
    job = job_service.enqueue_job(session, source, "refresh", profile.id, settings.job_max_attempts)
    session.commit()
    return job


def retry_source(session: Session, settings: Settings, source_id: uuid.UUID) -> IngestionJob:
    source = get_source(session, source_id)
    latest = job_service.latest_job(session, source.id)
    if latest is not None and latest.stage not in TERMINAL_STAGES:
        raise source_busy()
    if latest is None or latest.stage not in ("failed", "cancelled"):
        raise retry_not_allowed()
    profile = _current_profile(session, settings)
    kind = "retry" if source.active_version_id is None else "refresh"
    job = job_service.enqueue_job(session, source, kind, profile.id, settings.job_max_attempts)
    session.commit()
    return job


def delete_source(session: Session, source_id: uuid.UUID) -> None:
    """Tombstone: retrieval stops immediately, active jobs are asked to cancel. Idempotent."""
    source = session.get(Source, source_id)
    if source is None:
        raise not_found("Source")
    if source.deleted_at is None:
        source.deleted_at = datetime.now(UTC)
        source.enabled = False
    session.execute(
        update(IngestionJob)
        .where(IngestionJob.source_id == source.id, IngestionJob.stage.not_in(TERMINAL_STAGES))
        .values(cancel_requested=True)
    )
    session.commit()


# ---------------------------------------------------------------------------
# Read models
# ---------------------------------------------------------------------------


def version_to_dict(version: SourceVersion, profile_key: str | None, current_profile_key: str | None) -> dict[str, Any]:
    return {
        "id": str(version.id),
        "sequence": version.sequence,
        "status": version.status,
        "index_profile": profile_key,
        "compatible": profile_key is not None and profile_key == current_profile_key,
        "extraction_version": version.extraction_version,
        "chunker_version": version.chunker_version,
        "created_at": version.created_at.isoformat() if version.created_at else None,
        "published_at": version.published_at.isoformat() if version.published_at else None,
        "coverage": version.coverage or {},
        "warnings": version.warnings or [],
    }


def _profile_key(session: Session, profile_id: uuid.UUID | None) -> str | None:
    if profile_id is None:
        return None
    profile = session.get(IndexProfile, profile_id)
    return profile.key if profile else None


def source_summary(session: Session, source: Source, settings: Settings) -> dict[str, Any]:
    try:
        current_key = current_profile_spec(settings).key
    except AppError:
        current_key = None
    active = session.get(SourceVersion, source.active_version_id) if source.active_version_id else None
    latest = job_service.latest_job(session, source.id)
    active_dict = None
    if active is not None:
        active_dict = version_to_dict(active, _profile_key(session, active.index_profile_id), current_key)
        active_dict["page_count"] = session.scalar(
            select(func.count()).select_from(Page).where(Page.version_id == active.id, Page.outcome == "imported")
        )
    return {
        "id": str(source.id),
        "agent_id": str(source.agent_id),
        "name": source.name,
        "input_url": source.input_url,
        "normalized_url": source.normalized_url,
        "hostname": source.hostname,
        "scope": source.scope,
        "excluded_paths": source.excluded_paths or [],
        "max_pages": source.max_pages,
        "stay_under_start_path": source.stay_under_start_path,
        "enabled": source.enabled,
        "deleted": source.deleted_at is not None,
        "created_at": source.created_at.isoformat() if source.created_at else None,
        "last_successful_import_at": (
            source.last_successful_import_at.isoformat() if source.last_successful_import_at else None
        ),
        "active_version": active_dict,
        "latest_job": job_service.job_to_dict(latest) if latest else None,
    }


def list_sources(
    session: Session, settings: Settings, agent_id: uuid.UUID, limit: int, offset: int
) -> dict[str, Any]:
    get_agent(session, agent_id)
    base = select(Source).where(Source.agent_id == agent_id, Source.deleted_at.is_(None))
    total = session.scalar(select(func.count()).select_from(base.subquery()))
    rows = session.scalars(base.order_by(Source.created_at.desc(), Source.id).limit(limit).offset(offset)).all()
    return {
        "items": [source_summary(session, source, settings) for source in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def list_versions(session: Session, settings: Settings, source_id: uuid.UUID) -> dict[str, Any]:
    source = get_source(session, source_id)
    try:
        current_key = current_profile_spec(settings).key
    except AppError:
        current_key = None
    versions = session.scalars(
        select(SourceVersion).where(SourceVersion.source_id == source.id).order_by(SourceVersion.sequence.desc())
    ).all()
    items = []
    for version in versions:
        item = version_to_dict(version, _profile_key(session, version.index_profile_id), current_key)
        item["active"] = version.id == source.active_version_id
        items.append(item)
    return {"items": items, "total": len(items)}


def default_version_id(session: Session, source: Source) -> uuid.UUID | None:
    if source.active_version_id:
        return source.active_version_id
    latest = session.scalars(
        select(SourceVersion)
        .where(SourceVersion.source_id == source.id)
        .order_by(SourceVersion.sequence.desc())
        .limit(1)
    ).first()
    return latest.id if latest else None
