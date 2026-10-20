"""`embed_texts` / `embed_version` — document embeddings for the live index profile.

Embeddings are reused only when the contextualized-text hash AND the exact profile match, so
unchanged passages are never embedded twice and vectors from different profiles are never mixed.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on

from app.config import Settings
from app.db import session_scope
from app.errors import AppError
from app.models import Chunk, ChunkEmbedding, IndexProfile
from app.providers.openai_client import build_client
from app.providers.openai_embeddings import OpenAIEmbedder


def embed_texts(embedder: OpenAIEmbedder, texts: list[str], batch_size: int) -> tuple[list[list[float]], dict[str, Any]]:
    vectors: list[list[float]] = []
    usage: dict[str, Any] = {"requests": 0, "input_tokens": 0, "request_ids": []}
    for start in range(0, len(texts), batch_size):
        batch = embedder.embed(texts[start : start + batch_size])
        vectors.extend(batch.vectors)
        usage["requests"] += 1
        usage["input_tokens"] += batch.input_tokens
        if batch.request_id:
            usage["request_ids"].append(batch.request_id)
        usage["model"] = batch.model
    return vectors, usage


def embed_version_sync(
    version_id: uuid.UUID,
    profile_key: str,
    settings: Settings,
    should_stop: Callable[[], bool],
    *,
    embedder: OpenAIEmbedder | None = None,
) -> dict[str, Any]:
    with session_scope() as session:
        profile = session.scalars(select(IndexProfile).where(IndexProfile.key == profile_key)).one()
        if profile.provider != "openai":
            raise AppError("INDEX_PROFILE_MISMATCH", "Embeddings are only created for the OpenAI profile.", 500)
        chunks = session.execute(
            select(Chunk.id, Chunk.content_hash, Chunk.contextualized_text)
            .where(Chunk.version_id == version_id)
            .order_by(Chunk.page_id, Chunk.parent_section_id, Chunk.ordinal)
        ).all()
        hashes = sorted({row.content_hash for row in chunks})
        reusable = {
            row.content_hash: row.embedding
            for row in session.execute(
                select(Chunk.content_hash, ChunkEmbedding.embedding)
                .join(ChunkEmbedding, ChunkEmbedding.chunk_id == Chunk.id)
                .where(ChunkEmbedding.profile_id == profile.id, Chunk.content_hash.in_(hashes))
                .ext(distinct_on(Chunk.content_hash))
                .order_by(Chunk.content_hash, ChunkEmbedding.created_at)
            )
        }
        profile_id = profile.id

    to_embed = [row for row in chunks if row.content_hash not in reusable]
    # Identical passages within this version are embedded once.
    unique_texts: dict[str, str] = {}
    for row in to_embed:
        unique_texts.setdefault(row.content_hash, row.contextualized_text)

    usage: dict[str, Any] = {"requests": 0, "input_tokens": 0, "request_ids": []}
    new_vectors: dict[str, Any] = {}
    if unique_texts:
        if should_stop():
            return {**usage, "stopped": True}
        embedder = embedder or OpenAIEmbedder(settings, build_client(settings, proxy=settings.egress_proxy_url))
        ordered_hashes = list(unique_texts)
        vectors, usage = embed_texts(
            embedder, [unique_texts[h] for h in ordered_hashes], settings.openai_embedding_batch_size
        )
        new_vectors = dict(zip(ordered_hashes, vectors, strict=True))

    with session_scope() as session:
        for row in chunks:
            vector = reusable.get(row.content_hash)
            if vector is None:
                vector = new_vectors[row.content_hash]
            session.add(ChunkEmbedding(chunk_id=row.id, profile_id=profile_id, embedding=vector))
    usage.update({"chunks": len(chunks), "reused": len(chunks) - len(to_embed), "embedded": len(unique_texts)})
    return usage


async def embed_version(
    version_id: uuid.UUID, profile_key: str, settings: Settings, should_stop: Callable[[], bool]
) -> dict[str, Any]:
    return await asyncio.to_thread(embed_version_sync, version_id, profile_key, settings, should_stop)
