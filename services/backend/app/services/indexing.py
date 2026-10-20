"""Chunking and indexing stages for a staging version.

`build_chunks` stores parent sections and child passages for every imported page. The lexical
index (tsvector) is a generated column, so it is always in sync. Embeddings are only created for
the live OpenAI profile (see `embed_version`); mock mode never stores vectors.
"""

from __future__ import annotations

import uuid
from collections import Counter
from typing import Any

from sqlalchemy import select

from app.config import Settings
from app.db import session_scope
from app.models import Chunk, Page, ParentSection
from app.services.chunking import ChunkingParams, chunk_page


def chunking_params(settings: Settings) -> ChunkingParams:
    return ChunkingParams(
        target_tokens=settings.chunk_target_tokens,
        max_tokens=settings.chunk_max_tokens,
        overlap_tokens=settings.chunk_overlap_tokens,
        parent_target_tokens=settings.parent_target_tokens,
        parent_max_tokens=settings.parent_max_tokens,
    )


def build_chunks(version_id: uuid.UUID, source_name: str, settings: Settings) -> dict[str, Any]:
    params = chunking_params(settings)
    flags: Counter[str] = Counter()
    total = 0
    with session_scope() as session:
        pages = session.scalars(
            select(Page)
            .where(Page.version_id == version_id, Page.outcome == "imported")
            .order_by(Page.canonical_url)
        ).all()
        for page in pages:
            parents = chunk_page(
                page.normalized_markdown or "", source_name=source_name, page_title=page.title, params=params
            )
            count = 0
            for parent in parents:
                section = ParentSection(
                    page_id=page.id,
                    ordinal=parent.ordinal,
                    heading_path=parent.heading_path,
                    text=parent.text,
                    token_count=parent.token_count,
                )
                session.add(section)
                session.flush()
                for draft in parent.chunks:
                    session.add(
                        Chunk(
                            parent_section_id=section.id,
                            page_id=page.id,
                            version_id=version_id,
                            ordinal=draft.ordinal,
                            prefix=draft.prefix,
                            raw_text=draft.raw_text,
                            contextualized_text=draft.contextualized_text,
                            content_hash=draft.content_hash,
                            token_count=draft.token_count,
                            flags=draft.flags,
                        )
                    )
                    flags.update(draft.flags)
                    count += 1
            page.chunk_count = count
            total += count
    return {"chunks": total, "pages": len(pages), "flags": dict(flags)}


def chunk_warnings(summary: dict[str, Any]) -> list[dict[str, Any]]:
    warnings = []
    flagged = {k: v for k, v in summary.get("flags", {}).items() if k in ("table_row_oversize", "hard_split")}
    if flagged:
        warnings.append({"code": "CHUNK_FLAGS", "flags": flagged})
    return warnings
