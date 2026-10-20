"""Customer text conversations: ownership, deduplicated sends, grounded answers, traces."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import session_scope
from app.errors import AppError, conversation_busy, knowledge_changed, not_found
from app.models import Agent, Conversation, Message, RetrievalTrace, Source, SourceVersion
from app.providers.openai_client import build_client
from app.providers.openai_generation import HistoryTurn, OpenAIResponder
from app.services.answer import GenerationResult, GenerationTrace, generate_answer
from app.services.rewrite import RewriteResult, expand_plurals, live_rewrite, mock_rewrite
from app.services.search import EvidenceItem, KnowledgeSnapshot, changed_sources, search_knowledge, take_snapshot
from app.services.tokens import count_tokens

logger = logging.getLogger("app.chat")

NO_EVIDENCE_ANSWER = "I could not find information about this on the website."


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_conversation(session: Session, agent_id: uuid.UUID, settings: Settings) -> dict[str, Any]:
    if session.get(Agent, agent_id) is None:
        raise not_found("Agent")
    token = secrets.token_urlsafe(32)
    conversation = Conversation(agent_id=agent_id, token_hash=_hash_token(token))
    session.add(conversation)
    session.commit()
    return {"conversation_id": str(conversation.id), "token": token, "mode": settings.ai_mode}


def authorize(session: Session, conversation_id: uuid.UUID, token: str | None) -> Conversation:
    """Resolve the conversation from its opaque token. Unknown and wrong tokens look identical (404)."""
    conversation = session.get(Conversation, conversation_id)
    if conversation is None or not token or not hmac.compare_digest(conversation.token_hash, _hash_token(token)):
        raise not_found("Conversation")
    return conversation


# ---------------------------------------------------------------------------
# Read model
# ---------------------------------------------------------------------------


def _current_versions(session: Session, version_ids: set[str]) -> set[str]:
    """Version IDs that are still the active version of an enabled, non-deleted source."""
    if not version_ids:
        return set()
    ids = [uuid.UUID(v) for v in version_ids]
    rows = session.execute(
        select(Source.active_version_id).where(
            Source.active_version_id.in_(ids), Source.enabled.is_(True), Source.deleted_at.is_(None)
        )
    ).all()
    return {str(row[0]) for row in rows}


def _with_history_flags(payload: dict[str, Any], current: set[str]) -> dict[str, Any]:
    citations = []
    for citation in payload.get("citations", []):
        citation = dict(citation)
        citation["historical"] = citation.get("source_version_id") not in current
        citations.append(citation)
    return {**payload, "citations": citations}


def message_view(message: Message, current_versions: set[str]) -> dict[str, Any]:
    base = {
        "id": str(message.id),
        "role": message.role,
        "status": message.status,
        "created_at": message.created_at.isoformat() if message.created_at else None,
    }
    if message.role == "user":
        return {
            **base,
            "text": message.text,
            "client_message_id": message.client_message_id,
            "retry_of": message.retry_of_client_message_id,
        }
    payload = message.response_json or {}
    if message.status == "completed":
        return {**base, **_with_history_flags(payload.get("result", {}), current_versions)}
    if message.status == "failed":
        return {**base, "error": payload.get("error"), "reply_to": str(message.reply_to_message_id)}
    return {**base, "reply_to": str(message.reply_to_message_id)}


def list_messages(session: Session, conversation: Conversation) -> dict[str, Any]:
    messages = session.scalars(
        select(Message).where(Message.conversation_id == conversation.id).order_by(Message.created_at, Message.id)
    ).all()
    version_ids = {
        c.get("source_version_id")
        for m in messages
        if m.role == "assistant" and m.response_json
        for c in (m.response_json.get("result", {}) or {}).get("citations", [])
    }
    current = _current_versions(session, {v for v in version_ids if v})
    return {"conversation_id": str(conversation.id), "items": [message_view(m, current) for m in messages]}


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------


@dataclass
class SendOutcome:
    http_status: int
    body: dict[str, Any]


def _saved_outcome(session: Session, user_message: Message) -> SendOutcome:
    reply = session.scalars(select(Message).where(Message.reply_to_message_id == user_message.id)).first()
    if reply is None or reply.status == "pending":
        return SendOutcome(202, {"status": "pending", "message_id": str(reply.id) if reply else None})
    payload = reply.response_json or {}
    if reply.status == "failed":
        error = payload.get("error", {})
        raise AppError(
            error.get("code", "GENERATION_FAILED"),
            error.get("message", "The reply failed."),
            payload.get("http_status", 502),
            retryable=error.get("retryable", False),
        )
    current = _current_versions(
        session, {c.get("source_version_id") for c in payload.get("result", {}).get("citations", [])}
    )
    return SendOutcome(200, _with_history_flags(payload["result"], current))


def _expire_stale(session: Session, conversation_id: uuid.UUID, settings: Settings) -> None:
    """After an API crash, free the in-flight slot and fail replies stuck in 'pending'."""
    cutoff = datetime.now(UTC) - timedelta(seconds=settings.chat_inflight_timeout_seconds)
    session.execute(
        update(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.status == "pending",
            Message.created_at < cutoff,
        )
        .values(
            status="failed",
            error_code="GENERATION_EXPIRED",
            response_json={
                "error": {"code": "GENERATION_EXPIRED", "message": "The reply was interrupted.", "retryable": True},
                "http_status": 503,
            },
        )
    )


def _acquire_slot(session: Session, conversation_id: uuid.UUID, message_id: uuid.UUID, settings: Settings) -> bool:
    row = session.execute(
        text(
            """
            UPDATE conversations
               SET inflight_message_id = :message_id, inflight_started_at = now()
             WHERE id = :id
               AND (inflight_message_id IS NULL
                    OR inflight_started_at < now() - make_interval(secs => :timeout))
         RETURNING id
            """
        ),
        {"id": conversation_id, "message_id": message_id, "timeout": settings.chat_inflight_timeout_seconds},
    ).first()
    return row is not None


def _release_slot(conversation_id: uuid.UUID, message_id: uuid.UUID) -> None:
    with session_scope() as session:
        session.execute(
            update(Conversation)
            .where(Conversation.id == conversation_id, Conversation.inflight_message_id == message_id)
            .values(inflight_message_id=None, inflight_started_at=None)
        )


def _history(session: Session, conversation_id: uuid.UUID, before: datetime, settings: Settings) -> list[HistoryTurn]:
    """Recent completed turns (bounded by turns and tokens). History resolves references only."""
    rows = session.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id, Message.created_at < before)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(settings.chat_max_history_turns * 2 + 4)
    ).all()
    turns: list[HistoryTurn] = []
    budget = settings.chat_history_token_budget
    for message in rows:
        if message.role == "user":
            content = message.text
        elif message.status == "completed" and message.response_json:
            content = message.response_json.get("result", {}).get("answer", "")
        else:
            continue
        cost = count_tokens(content)
        if cost > budget:
            break
        budget -= cost
        turns.append(HistoryTurn(role=message.role, text=content))
        if len(turns) >= settings.chat_max_history_turns:
            break
    return list(reversed(turns))


def _citations(result: GenerationResult, evidence: list[EvidenceItem]) -> list[dict[str, Any]]:
    by_label = {item.label: item for item in evidence}
    return [
        {
            "id": label,
            "page_title": by_label[label].page_title,
            "url": by_label[label].url,
            "excerpt": by_label[label].excerpt,
            "source_version_id": by_label[label].version_id,
            "version_sequence": by_label[label].version_sequence,
            "version_published_at": by_label[label].version_published_at,
            "historical": False,
        }
        for label in result.cited_ids
    ]


def send_message(
    conversation_id: uuid.UUID,
    token: str | None,
    client_message_id: str,
    text_value: str,
    settings: Settings,
    *,
    retry_of: str | None = None,
    responder: OpenAIResponder | None = None,
) -> SendOutcome:
    started = time.perf_counter()
    # 1. Ownership, dedupe and the one-in-flight rule (short transaction).
    with session_scope() as session:
        conversation = authorize(session, conversation_id, token)
        agent_id = conversation.agent_id
        _expire_stale(session, conversation.id, settings)
        existing = session.scalars(
            select(Message).where(
                Message.conversation_id == conversation.id, Message.client_message_id == client_message_id
            )
        ).first()
        if existing is not None:
            return _saved_outcome(session, existing)
        reply_id = uuid.uuid4()
        if not _acquire_slot(session, conversation.id, reply_id, settings):
            raise conversation_busy()
        user_message = Message(
            conversation_id=conversation.id,
            client_message_id=client_message_id,
            role="user",
            text=text_value,
            status="completed",
            retry_of_client_message_id=retry_of,
        )
        session.add(user_message)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            with session_scope() as retry_session:
                existing = retry_session.scalars(
                    select(Message).where(
                        Message.conversation_id == conversation_id, Message.client_message_id == client_message_id
                    )
                ).one()
                return _saved_outcome(retry_session, existing)
        session.add(
            Message(id=reply_id, conversation_id=conversation.id, role="assistant", status="pending",
                    reply_to_message_id=user_message.id)
        )
        user_created = user_message.created_at

    trace = GenerationTrace()
    timings: dict[str, int] = {}
    snapshot: KnowledgeSnapshot | None = None
    rewrite = RewriteResult(search_query=text_value, used=False, strategy="none")
    search = None
    try:
        # Live mode: a missing key is the most actionable configuration error, so check it first.
        if settings.ai_mode == "openai":
            responder = responder or OpenAIResponder(settings, build_client(settings))

        # 2. Snapshot the active versions once; everything below uses this snapshot.
        with session_scope() as session:
            snapshot = take_snapshot(session, agent_id, settings)
            history = _history(session, conversation_id, user_created, settings)

        # 3. Standalone search query for follow-ups (original question is what gets answered).
        if settings.ai_mode == "openai":
            assert responder is not None
            rewrite = live_rewrite(text_value, history, responder)
            trace.request_ids.extend(rewrite.request_ids)
            trace.add_usage(rewrite.usage)
        else:
            rewrite = mock_rewrite(text_value, history)
        timings["rewrite_ms"] = rewrite.latency_ms

        # 4. Retrieval (live mode adds a query embedding).
        query_vector = None
        search_text = expand_plurals(rewrite.search_query)
        if snapshot.profile.uses_vectors:
            from app.providers.openai_embeddings import OpenAIEmbedder

            embed_started = time.perf_counter()
            batch = OpenAIEmbedder(settings, responder.client if responder else build_client(settings)).embed(
                [rewrite.search_query]
            )
            query_vector = batch.vectors[0]
            timings["query_embedding_ms"] = int((time.perf_counter() - embed_started) * 1000)
            if batch.request_id:
                trace.request_ids.append(batch.request_id)
            trace.add_usage({"embedding_tokens": batch.input_tokens})
        with session_scope() as session:
            search = search_knowledge(session, snapshot, search_text, settings, query_vector=query_vector)
        timings["retrieval_ms"] = search.timings_ms["total"]

        # 5. Generation (no transaction held during provider calls).
        generation_started = time.perf_counter()
        if not search.evidence:
            result = GenerationResult("insufficient_evidence", NO_EVIDENCE_ANSWER, [], "no_evidence")
            if settings.ai_mode == "mock":
                result.answer = f"Offline demo (extractive, no AI): {NO_EVIDENCE_ANSWER}"
        else:
            result = generate_answer(
                text_value, history, search.evidence, settings, trace,
                responder=responder, search_query=rewrite.search_query,
            )
        timings["generation_ms"] = int((time.perf_counter() - generation_started) * 1000)

        # 6. Re-check that no snapshot source was disabled or deleted in flight.
        with session_scope() as session:
            if changed_sources(session, snapshot):
                raise knowledge_changed()

        duration_ms = int((time.perf_counter() - started) * 1000)
        timings["total_ms"] = duration_ms
        body = {
            "message_id": str(reply_id),
            "mode": settings.ai_mode,
            "status": result.status,
            "answer": result.answer,
            "citations": _citations(result, search.evidence),
            "duration_ms": duration_ms,
        }
        if settings.ai_mode == "mock":
            body["mock_strategy"] = result.strategy
        _persist(reply_id, agent_id, text_value, rewrite, snapshot, search, trace, timings, settings,
                 status="completed", body=body, outcome=result.status, strategy=result.strategy)
        logger.info(
            "chat reply",
            extra={"message_id": str(reply_id), "status": result.status, "duration_ms": duration_ms,
                   "evidence": len(search.evidence), "provider_request_ids": trace.request_ids},
        )
        return SendOutcome(200, body)
    except AppError as exc:
        timings["total_ms"] = int((time.perf_counter() - started) * 1000)
        _persist(reply_id, agent_id, text_value, rewrite, snapshot, search, trace, timings, settings,
                 status="failed", error=exc, outcome=exc.code, strategy=None)
        logger.info("chat reply failed", extra={"message_id": str(reply_id), "error_code": exc.code,
                                                "provider_request_ids": trace.request_ids})
        raise
    except Exception as exc:
        error = AppError("INTERNAL_ERROR", "Unexpected error while preparing the answer.", 500, retryable=True)
        _persist(reply_id, agent_id, text_value, rewrite, snapshot, search, trace, timings, settings,
                 status="failed", error=error, outcome=error.code, strategy=None)
        logger.exception("chat reply crashed", extra={"message_id": str(reply_id)})
        raise error from exc
    finally:
        _release_slot(conversation_id, reply_id)


def _persist(
    reply_id: uuid.UUID,
    agent_id: uuid.UUID,
    question: str,
    rewrite: RewriteResult,
    snapshot: KnowledgeSnapshot | None,
    search: Any,
    trace: GenerationTrace,
    timings: dict[str, int],
    settings: Settings,
    *,
    status: str,
    outcome: str,
    strategy: str | None,
    body: dict[str, Any] | None = None,
    error: AppError | None = None,
) -> None:
    with session_scope() as session:
        message = session.get(Message, reply_id)
        message.status = status
        message.duration_ms = timings.get("total_ms")
        if status == "completed" and body is not None:
            message.text = body["answer"]
            message.response_json = {"result": body}
        elif error is not None:
            message.error_code = error.code
            message.response_json = {
                "error": {"code": error.code, "message": error.message, "retryable": error.retryable},
                "http_status": error.status_code,
            }
        evidence = search.evidence if search is not None else []
        session.add(
            RetrievalTrace(
                assistant_message_id=reply_id,
                agent_id=agent_id,
                query=question,
                search_query=rewrite.search_query,
                mode=settings.ai_mode,
                profile_key=snapshot.profile.key if snapshot else "",
                snapshot=snapshot.to_json() if snapshot else [],
                lexical_candidates=search.lexical if search is not None else [],
                vector_candidates=search.vector if search is not None else [],
                fused=search.fused if search is not None else [],
                evidence=[
                    {
                        "label": e.label,
                        "chunk_ids": e.chunk_ids,
                        "parent_section_id": e.parent_section_id,
                        "expanded": e.expanded,
                        "tokens": e.tokens,
                        "page_title": e.page_title,
                        "url": e.url,
                        "version_id": e.version_id,
                        "version_sequence": e.version_sequence,
                        "score": round(e.score, 6),
                        "text": e.text,
                    }
                    for e in evidence
                ],
                used_chunk_ids=[cid for e in evidence for cid in e.chunk_ids],
                timings={**timings, **({"rewrite_used": rewrite.used, "rewrite_strategy": rewrite.strategy})},
                model_id=trace.model_id,
                provider_request_ids=trace.request_ids,
                usage={**trace.usage, "attempts": trace.attempts, "problems": trace.problems},
                strategy=strategy,
                outcome=outcome,
            )
        )


# ---------------------------------------------------------------------------
# Admin read models
# ---------------------------------------------------------------------------


def recent_messages(session: Session, agent_id: uuid.UUID, limit: int) -> dict[str, Any]:
    if session.get(Agent, agent_id) is None:
        raise not_found("Agent")
    rows = session.execute(
        select(Message, RetrievalTrace)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .outerjoin(RetrievalTrace, RetrievalTrace.assistant_message_id == Message.id)
        .where(Conversation.agent_id == agent_id, Message.role == "assistant")
        .order_by(Message.created_at.desc(), Message.id)
        .limit(limit)
    ).all()
    items = []
    for message, trace in rows:
        result = (message.response_json or {}).get("result", {})
        items.append(
            {
                "message_id": str(message.id),
                "conversation_id": str(message.conversation_id),
                "created_at": message.created_at.isoformat() if message.created_at else None,
                "status": message.status,
                "outcome": trace.outcome if trace else message.status,
                "question": trace.query if trace else None,
                "answer_status": result.get("status"),
                "error_code": message.error_code,
                "duration_ms": message.duration_ms,
                "has_trace": trace is not None,
            }
        )
    return {"items": items, "total": len(items)}


def get_trace(session: Session, message_id: uuid.UUID) -> dict[str, Any]:
    trace = session.scalars(select(RetrievalTrace).where(RetrievalTrace.assistant_message_id == message_id)).first()
    if trace is None:
        raise not_found("Trace")
    message = session.get(Message, message_id)
    versions = {
        str(v.id): v.sequence
        for v in session.scalars(
            select(SourceVersion).where(SourceVersion.id.in_([uuid.UUID(e["version_id"]) for e in trace.snapshot]))
        )
    } if trace.snapshot else {}
    return {
        "message_id": str(message_id),
        "created_at": trace.created_at.isoformat() if trace.created_at else None,
        "mode": trace.mode,
        "outcome": trace.outcome,
        "strategy": trace.strategy,
        "query": trace.query,
        "search_query": trace.search_query,
        "profile_key": trace.profile_key,
        "snapshot": trace.snapshot,
        "snapshot_versions": versions,
        "lexical_candidates": trace.lexical_candidates,
        "vector_candidates": trace.vector_candidates,
        "fused": trace.fused,
        "evidence": trace.evidence,
        "used_chunk_ids": trace.used_chunk_ids,
        "timings": trace.timings,
        "model_id": trace.model_id,
        "provider_request_ids": trace.provider_request_ids,
        "usage": trace.usage,
        "response": (message.response_json if message else None),
        "note": "Scores are rank-fusion and text-rank values, not calibrated probabilities.",
    }
