"""Admin routes (local demo: no authentication — see README security notes)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.schemas import SourceCreate, SourcePatch
from app.config import get_settings
from app.db import get_db
from app.errors import not_found
from app.models import Agent, Chunk, IngestionJob, Page, ParentSection, SourceVersion
from app.services import chat as chat_service
from app.services import sources as source_service
from app.services.jobs import job_to_dict

router = APIRouter(tags=["admin"])

PREVIEW_CHARS = 280


@router.get("/agents")
def list_agents(session: Session = Depends(get_db)) -> dict[str, Any]:
    agents = session.scalars(select(Agent).order_by(Agent.created_at, Agent.id)).all()
    return {
        "items": [
            {"id": str(agent.id), "name": agent.name, "created_at": agent.created_at.isoformat()}
            for agent in agents
        ],
        "total": len(agents),
    }


@router.post("/agents/{agent_id}/sources", status_code=202)
def create_source(agent_id: uuid.UUID, body: SourceCreate, session: Session = Depends(get_db)) -> JSONResponse:
    """Create a knowledge source and enqueue its import. Returns immediately (202).

    Creating a source that already exists for this agent (same normalized URL and scope)
    returns the existing source with 200 instead of starting a duplicate.
    """
    settings = get_settings()
    result = source_service.create_source(
        session,
        settings,
        agent_id,
        name=body.name,
        url=body.url,
        scope=body.scope,
        excluded_paths=body.excluded_paths,
        max_pages=body.max_pages,
        stay_under_start_path=body.stay_under_start_path,
    )
    payload = {
        "source_id": str(result.source.id),
        "job_id": str(result.job.id) if result.job else None,
        "existing": result.existing,
    }
    return JSONResponse(payload, status_code=200 if result.existing else 202)


@router.get("/agents/{agent_id}/sources")
def list_sources(
    agent_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> dict[str, Any]:
    return source_service.list_sources(session, get_settings(), agent_id, limit, offset)


@router.get("/sources/{source_id}")
def get_source(source_id: uuid.UUID, session: Session = Depends(get_db)) -> dict[str, Any]:
    source = source_service.get_source(session, source_id)
    return source_service.source_summary(session, source, get_settings())


@router.patch("/sources/{source_id}")
def patch_source(source_id: uuid.UUID, body: SourcePatch, session: Session = Depends(get_db)) -> dict[str, Any]:
    source = source_service.update_source(session, source_id, name=body.name, enabled=body.enabled)
    return source_service.source_summary(session, source, get_settings())


@router.post("/sources/{source_id}/refresh", status_code=202)
def refresh_source(source_id: uuid.UUID, session: Session = Depends(get_db)) -> dict[str, Any]:
    job = source_service.refresh_source(session, get_settings(), source_id)
    return {"source_id": str(source_id), "job_id": str(job.id)}


@router.post("/sources/{source_id}/retry", status_code=202)
def retry_source(source_id: uuid.UUID, session: Session = Depends(get_db)) -> dict[str, Any]:
    job = source_service.retry_source(session, get_settings(), source_id)
    return {"source_id": str(source_id), "job_id": str(job.id)}


@router.delete("/sources/{source_id}", status_code=204)
def delete_source(source_id: uuid.UUID, session: Session = Depends(get_db)) -> Response:
    source_service.delete_source(session, source_id)
    return Response(status_code=204)


@router.get("/sources/{source_id}/versions")
def list_versions(source_id: uuid.UUID, session: Session = Depends(get_db)) -> dict[str, Any]:
    return source_service.list_versions(session, get_settings(), source_id)


@router.get("/jobs/{job_id}")
def get_job(job_id: uuid.UUID, session: Session = Depends(get_db)) -> dict[str, Any]:
    job = session.get(IngestionJob, job_id)
    if job is None:
        raise not_found("Job")
    return job_to_dict(job)


def _page_summary(page: Page) -> dict[str, Any]:
    text = page.normalized_markdown or ""
    return {
        "id": str(page.id),
        "version_id": str(page.version_id),
        "canonical_url": page.canonical_url,
        "original_url": page.original_url,
        "final_url": page.final_url,
        "title": page.title,
        "depth": page.depth,
        "outcome": page.outcome,
        "error_code": page.error_code,
        "error_detail": page.error_detail,
        "http_status": page.http_status,
        "fetched_at": page.fetched_at.isoformat() if page.fetched_at else None,
        "chunk_count": page.chunk_count,
        "flags": page.flags or [],
        "preview": text[:PREVIEW_CHARS] + ("…" if len(text) > PREVIEW_CHARS else ""),
    }


@router.get("/sources/{source_id}/pages")
def list_pages(
    source_id: uuid.UUID,
    version_id: uuid.UUID | None = None,
    outcome: str | None = Query(default=None, max_length=30),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_db),
) -> dict[str, Any]:
    """Pages of a version: the active version by default, else the latest staging/attempt."""
    source = source_service.get_source(session, source_id)
    selected = version_id or source_service.default_version_id(session, source)
    if selected is None:
        return {"version_id": None, "items": [], "total": 0, "limit": limit, "offset": offset}
    version = session.get(SourceVersion, selected)
    if version is None or version.source_id != source.id:
        raise not_found("Version")
    query = select(Page).where(Page.version_id == selected)
    if outcome:
        query = query.where(Page.outcome == outcome)
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    pages = session.scalars(query.order_by(Page.depth, Page.canonical_url).limit(limit).offset(offset)).all()
    return {
        "version_id": str(selected),
        "items": [_page_summary(page) for page in pages],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/admin/agents/{agent_id}/messages")
def recent_messages(
    agent_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_db),
) -> dict[str, Any]:
    """Admin only: recent assistant replies for trace navigation."""
    return chat_service.recent_messages(session, agent_id, limit)


@router.get("/admin/messages/{message_id}/trace")
def message_trace(message_id: uuid.UUID, session: Session = Depends(get_db)) -> dict[str, Any]:
    """Admin only: observable inputs, retrieved evidence, versions, timings and provider metadata.
    Never model reasoning."""
    return chat_service.get_trace(session, message_id)


@router.get("/pages/{page_id}/chunks")
def page_chunks(page_id: uuid.UUID, session: Session = Depends(get_db)) -> dict[str, Any]:
    """Page text plus its parent sections and child passages (source and embedding text)."""
    page = session.get(Page, page_id)
    if page is None:
        raise not_found("Page")
    version = session.get(SourceVersion, page.version_id)
    parents = session.scalars(
        select(ParentSection).where(ParentSection.page_id == page.id).order_by(ParentSection.ordinal)
    ).all()
    chunks = session.scalars(
        select(Chunk).where(Chunk.page_id == page.id).order_by(Chunk.parent_section_id, Chunk.ordinal)
    ).all()
    parent_ordinals = {parent.id: parent.ordinal for parent in parents}
    chunks = sorted(chunks, key=lambda chunk: (parent_ordinals.get(chunk.parent_section_id, 0), chunk.ordinal))
    return {
        "page": {
            **_page_summary(page),
            "source_id": str(version.source_id) if version else None,
            "markdown": page.normalized_markdown,
            "headings": page.heading_metadata or [],
            "content_hash": page.content_hash,
        },
        "parents": [
            {
                "id": str(parent.id),
                "ordinal": parent.ordinal,
                "heading_path": parent.heading_path,
                "token_count": parent.token_count,
                "text": parent.text,
            }
            for parent in parents
        ],
        "chunks": [
            {
                "id": str(chunk.id),
                "parent_section_id": str(chunk.parent_section_id),
                "parent_ordinal": parent_ordinals.get(chunk.parent_section_id),
                "ordinal": chunk.ordinal,
                "prefix": chunk.prefix,
                "raw_text": chunk.raw_text,
                "contextualized_text": chunk.contextualized_text,
                "token_count": chunk.token_count,
                "content_hash": chunk.content_hash,
                "flags": chunk.flags or [],
            }
            for chunk in chunks
        ],
    }
