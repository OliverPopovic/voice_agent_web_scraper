"""`search_knowledge` — snapshot-scoped hybrid retrieval and evidence building.

Invariants enforced here:
- A query only sees enabled, non-deleted sources of the requesting agent, through the active
  published versions captured in a snapshot taken once per message, built under the current
  index profile. The same filters are applied inside both SQL branches before ranking.
- Lexical retrieval is PostgreSQL full-text search with the `simple` configuration (no stemming,
  Unicode preserved) — not BM25. Vector retrieval (live profile only) is exact cosine distance.
- Results are fused with reciprocal-rank fusion (k=60) with deterministic tie-breaking,
  de-duplicated, capped at N child passages and expanded to parent context within a token budget.
  Evidence labels (S1..Sn) are assigned after expansion, so citations refer to exactly what the
  model saw.
"""

from __future__ import annotations

import time
import uuid
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import index_profile_mismatch, no_active_knowledge
from app.models import Chunk, IndexProfile, Page, ParentSection, Source, SourceVersion
from app.services.chunking import make_prefix
from app.services.profiles import ProfileSpec, current_profile_spec
from app.services.tokens import count_tokens

# Query-side only; documents are indexed without stopword removal. English demo tuning.
QUERY_STOPWORDS = sorted(
    set(
        "a an and are as at be been but by can could do does did doing for from had has have how i if in "
        "into is it its me my of on or our please should so than that the their them then there these they "
        "this those to us was we were what when where which who whom why will with would you your yours "
        "tell know about any also get just like want need".split()
    )
)

EXCERPT_CHARS = 300


@dataclass
class SnapshotEntry:
    source_id: uuid.UUID
    source_name: str
    version_id: uuid.UUID
    sequence: int
    published_at: datetime | None


@dataclass
class KnowledgeSnapshot:
    agent_id: uuid.UUID
    profile: ProfileSpec
    profile_id: uuid.UUID
    entries: list[SnapshotEntry]

    @property
    def version_ids(self) -> list[uuid.UUID]:
        return [entry.version_id for entry in self.entries]

    def to_json(self) -> list[dict[str, Any]]:
        return [
            {
                "source_id": str(e.source_id),
                "source_name": e.source_name,
                "version_id": str(e.version_id),
                "sequence": e.sequence,
                "published_at": e.published_at.isoformat() if e.published_at else None,
            }
            for e in self.entries
        ]


def take_snapshot(session: Session, agent_id: uuid.UUID, settings: Settings) -> KnowledgeSnapshot:
    spec = current_profile_spec(settings)
    rows = session.execute(
        select(Source, SourceVersion, IndexProfile)
        .join(SourceVersion, SourceVersion.id == Source.active_version_id)
        .join(IndexProfile, IndexProfile.id == SourceVersion.index_profile_id)
        .where(
            Source.agent_id == agent_id,
            Source.enabled.is_(True),
            Source.deleted_at.is_(None),
            SourceVersion.status == "published",
        )
        .order_by(Source.created_at, Source.id)
    ).all()
    if not rows:
        raise no_active_knowledge()
    compatible = [(source, version, profile) for source, version, profile in rows if profile.key == spec.key]
    if not compatible:
        raise index_profile_mismatch(spec.key)
    return KnowledgeSnapshot(
        agent_id=agent_id,
        profile=spec,
        profile_id=compatible[0][2].id,
        entries=[
            SnapshotEntry(source.id, source.name, version.id, version.sequence, version.published_at)
            for source, version, _ in compatible
        ],
    )


def changed_sources(session: Session, snapshot: KnowledgeSnapshot) -> list[uuid.UUID]:
    """Snapshot sources that were disabled or deleted since the snapshot was taken."""
    ids = [entry.source_id for entry in snapshot.entries]
    rows = session.execute(select(Source.id, Source.enabled, Source.deleted_at).where(Source.id.in_(ids))).all()
    still_ok = {row.id for row in rows if row.enabled and row.deleted_at is None}
    return [source_id for source_id in ids if source_id not in still_ok]


_FILTERS = """
      AND c.version_id = ANY(:version_ids)
      AND s.agent_id = :agent_id
      AND s.enabled
      AND s.deleted_at IS NULL
      AND v.status = 'published'
      AND v.index_profile_id = :profile_id
"""

LEXICAL_SQL = text(
    f"""
    WITH terms AS (
        SELECT DISTINCT t.lexeme
          FROM unnest(to_tsvector('simple', :query)) AS t(lexeme, positions, weights)
         WHERE NOT (t.lexeme = ANY(:stopwords))
    ), q AS (
        SELECT to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) AS tsq FROM terms
    )
    SELECT c.id AS chunk_id, ts_rank_cd(c.search_vector, q.tsq, 1) AS score
      FROM q
      CROSS JOIN chunks c
      JOIN source_versions v ON v.id = c.version_id
      JOIN sources s ON s.id = v.source_id
     WHERE q.tsq IS NOT NULL
       AND c.search_vector @@ q.tsq
       {_FILTERS}
     ORDER BY score DESC, c.id
     LIMIT :limit
    """
)

VECTOR_SQL = text(
    f"""
    SELECT c.id AS chunk_id, (e.embedding <=> CAST(:query_vector AS vector)) AS distance
      FROM chunk_embeddings e
      JOIN chunks c ON c.id = e.chunk_id
      JOIN source_versions v ON v.id = c.version_id
      JOIN sources s ON s.id = v.source_id
     WHERE e.profile_id = :profile_id
       {_FILTERS}
     ORDER BY distance, c.id
     LIMIT :limit
    """
)


def _params(snapshot: KnowledgeSnapshot, limit: int) -> dict[str, Any]:
    return {
        "version_ids": snapshot.version_ids,
        "agent_id": snapshot.agent_id,
        "profile_id": snapshot.profile_id,
        "limit": limit,
    }


def lexical_search(session: Session, snapshot: KnowledgeSnapshot, query: str, limit: int) -> list[tuple[uuid.UUID, float]]:
    rows = session.execute(
        LEXICAL_SQL, {**_params(snapshot, limit), "query": query, "stopwords": QUERY_STOPWORDS}
    ).all()
    return [(row.chunk_id, float(row.score)) for row in rows]


def vector_search(
    session: Session, snapshot: KnowledgeSnapshot, query_vector: list[float], limit: int
) -> list[tuple[uuid.UUID, float]]:
    literal = "[" + ",".join(f"{value:.8f}" for value in query_vector) + "]"
    rows = session.execute(VECTOR_SQL, {**_params(snapshot, limit), "query_vector": literal}).all()
    return [(row.chunk_id, float(row.distance)) for row in rows]


def reciprocal_rank_fusion(ranked_lists: list[list[uuid.UUID]], k: int = 60) -> list[tuple[uuid.UUID, float]]:
    scores: dict[uuid.UUID, float] = defaultdict(float)
    best_rank: dict[uuid.UUID, int] = {}
    for ranked in ranked_lists:
        for rank, chunk_id in enumerate(ranked, start=1):
            scores[chunk_id] += 1.0 / (k + rank)
            best_rank[chunk_id] = min(best_rank.get(chunk_id, rank), rank)
    # Deterministic: higher score, then better single-list rank, then chunk id.
    return sorted(scores.items(), key=lambda item: (-item[1], best_rank[item[0]], str(item[0])))


@dataclass
class EvidenceItem:
    label: str
    source_id: str
    source_name: str
    version_id: str
    version_sequence: int
    version_published_at: str | None
    page_id: str
    page_title: str
    url: str
    parent_section_id: str
    chunk_ids: list[str]
    heading_path: list[str]
    text: str
    excerpt: str
    tokens: int
    expanded: bool
    score: float

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SearchResult:
    evidence: list[EvidenceItem]
    lexical: list[dict[str, Any]] = field(default_factory=list)
    vector: list[dict[str, Any]] = field(default_factory=list)
    fused: list[dict[str, Any]] = field(default_factory=list)
    timings_ms: dict[str, int] = field(default_factory=dict)


def _excerpt(raw: str) -> str:
    collapsed = " ".join(raw.split())
    return collapsed if len(collapsed) <= EXCERPT_CHARS else collapsed[: EXCERPT_CHARS - 1].rstrip() + "…"


def build_evidence(
    session: Session,
    snapshot: KnowledgeSnapshot,
    fused: list[tuple[uuid.UUID, float]],
    *,
    max_children: int,
    token_budget: int,
) -> list[EvidenceItem]:
    if not fused:
        return []
    ids = [chunk_id for chunk_id, _ in fused]
    rows = session.execute(
        select(Chunk, ParentSection, Page)
        .join(ParentSection, ParentSection.id == Chunk.parent_section_id)
        .join(Page, Page.id == Chunk.page_id)
        .where(Chunk.id.in_(ids), Chunk.version_id.in_(snapshot.version_ids))
    ).all()
    by_id = {chunk.id: (chunk, parent, page) for chunk, parent, page in rows}
    entries = {entry.version_id: entry for entry in snapshot.entries}

    # 1. Deduplicate (identical passages, e.g. repeated on two pages) and cap the children.
    selected: list[tuple[uuid.UUID, float]] = []
    seen_hashes: set[str] = set()
    for chunk_id, score in fused:
        if chunk_id not in by_id:
            continue
        chunk = by_id[chunk_id][0]
        key = " ".join(chunk.raw_text.split()).casefold()
        if chunk.content_hash in seen_hashes or key in seen_hashes:
            continue
        seen_hashes.update({chunk.content_hash, key})
        selected.append((chunk_id, score))
        if len(selected) >= max_children:
            break

    # 2. Group children that share a parent (keeps rank order of first appearance).
    groups: dict[uuid.UUID, list[tuple[uuid.UUID, float]]] = {}
    for chunk_id, score in selected:
        groups.setdefault(by_id[chunk_id][1].id, []).append((chunk_id, score))

    def children_text(members: list[tuple[uuid.UUID, float]]) -> str:
        chunks = sorted((by_id[cid][0] for cid, _ in members), key=lambda c: c.ordinal)
        prefixes = {c.prefix for c in chunks}
        if len(prefixes) == 1:
            return f"{chunks[0].prefix}\n\n" + "\n".join(c.raw_text for c in chunks)
        return "\n\n".join(c.contextualized_text for c in chunks)

    plans = []
    for parent_id, members in groups.items():
        chunk, parent, page = by_id[members[0][0]]
        entry = entries[chunk.version_id]
        child_text = children_text(members)
        parent_text = f"{make_prefix(entry.source_name, page.title, parent.heading_path)}\n\n{parent.text}"
        plans.append(
            {
                "members": members,
                "parent": parent,
                "page": page,
                "entry": entry,
                "child_text": child_text,
                "child_tokens": count_tokens(child_text),
                "parent_text": parent_text,
                "parent_tokens": count_tokens(parent_text),
            }
        )

    # 3. Expand to parent context in rank order while the total stays within the budget.
    used = sum(plan["child_tokens"] for plan in plans)
    for plan in plans:
        plan["expanded"] = False
        extra = plan["parent_tokens"] - plan["child_tokens"]
        if extra <= 0 or used + extra <= token_budget:
            plan["expanded"] = True
            used += max(0, extra)

    evidence: list[EvidenceItem] = []
    for index, plan in enumerate(plans, start=1):
        members = plan["members"]
        top_chunk = by_id[members[0][0]][0]
        entry: SnapshotEntry = plan["entry"]
        page: Page = plan["page"]
        text_value = plan["parent_text"] if plan["expanded"] else plan["child_text"]
        evidence.append(
            EvidenceItem(
                label=f"S{index}",
                source_id=str(entry.source_id),
                source_name=entry.source_name,
                version_id=str(entry.version_id),
                version_sequence=entry.sequence,
                version_published_at=entry.published_at.isoformat() if entry.published_at else None,
                page_id=str(page.id),
                page_title=page.title or page.canonical_url,
                url=page.canonical_url,
                parent_section_id=str(plan["parent"].id),
                chunk_ids=[str(cid) for cid, _ in members],
                heading_path=list(plan["parent"].heading_path or []),
                text=text_value,
                excerpt=_excerpt(top_chunk.raw_text),
                tokens=plan["parent_tokens"] if plan["expanded"] else plan["child_tokens"],
                expanded=plan["expanded"],
                score=max(score for _, score in members),
            )
        )
    return evidence


def search_knowledge(
    session: Session,
    snapshot: KnowledgeSnapshot,
    query: str,
    settings: Settings,
    *,
    query_vector: list[float] | None = None,
) -> SearchResult:
    started = time.perf_counter()
    lexical = lexical_search(session, snapshot, query, settings.retrieval_candidates)
    lexical_ms = int((time.perf_counter() - started) * 1000)
    vector: list[tuple[uuid.UUID, float]] = []
    vector_ms = 0
    if query_vector is not None:
        vector_started = time.perf_counter()
        vector = vector_search(session, snapshot, query_vector, settings.retrieval_candidates)
        vector_ms = int((time.perf_counter() - vector_started) * 1000)
    fused = reciprocal_rank_fusion(
        [[cid for cid, _ in lexical], [cid for cid, _ in vector]], k=settings.retrieval_rrf_k
    )
    evidence = build_evidence(
        session,
        snapshot,
        fused,
        max_children=settings.retrieval_max_children,
        token_budget=settings.retrieval_max_evidence_tokens,
    )
    lexical_rank = {cid: rank for rank, (cid, _) in enumerate(lexical, start=1)}
    vector_rank = {cid: rank for rank, (cid, _) in enumerate(vector, start=1)}
    return SearchResult(
        evidence=evidence,
        lexical=[{"chunk_id": str(cid), "rank": r, "score": round(s, 6)} for r, (cid, s) in enumerate(lexical, start=1)],
        vector=[{"chunk_id": str(cid), "rank": r, "distance": round(d, 6)} for r, (cid, d) in enumerate(vector, start=1)],
        fused=[
            {
                "chunk_id": str(cid),
                "rrf": round(score, 6),
                "lexical_rank": lexical_rank.get(cid),
                "vector_rank": vector_rank.get(cid),
            }
            for cid, score in fused
        ],
        timings_ms={
            "lexical": lexical_ms,
            "vector": vector_ms,
            "total": int((time.perf_counter() - started) * 1000),
        },
    )
