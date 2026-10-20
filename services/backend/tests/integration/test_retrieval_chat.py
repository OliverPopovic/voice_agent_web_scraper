"""Chunking, offline retrieval and the text chat API against real PostgreSQL."""

import uuid

import pytest
from sqlalchemy import select

from app.config import Settings
from app.db import session_scope
from app.errors import AppError
from app.models import Agent, Chunk, Conversation, Message, Page, RetrievalTrace, Source
from app.seed import DEMO_AGENT_ID
from app.services import jobs as job_service
from app.services import sources as source_service
from app.services.chat import send_message
from app.services.search import lexical_search, search_knowledge, take_snapshot
from app.worker.runner import JobSignals, execute_job
from tests.fakes import BASE, FakeFetcher, allow_all, clinic_site, result

SETTINGS = Settings(
    crawl_allowed_hosts="clinic.fixture.test,other.fixture.test",
    crawl_min_page_interval_seconds=0.2,
    crawl_max_attempts=2,
    egress_proxy_url=None,
)
OTHER_AGENT = uuid.UUID("00000000-0000-4000-8000-000000000002")


def site():
    pages = clinic_site()
    pages.pop(f"{BASE}/broken")
    return pages


async def publish(pages, *, agent_id=DEMO_AGENT_ID, url=f"{BASE}/", name="Northbridge Dental") -> uuid.UUID:
    with session_scope() as session:
        created = source_service.create_source(
            session, SETTINGS, agent_id, name=name, url=url, scope="site", excluded_paths=["/blog"], max_pages=None
        )
        source_id, job_id = created.source.id, created.job.id
    assert job_service.lease_next_job("w", 60) == job_id

    def factory(settings, host):
        return FakeFetcher(pages)

    async def robots(seed, settings):
        return allow_all()

    assert await execute_job(job_id, "w", SETTINGS, JobSignals(), fetcher_factory=factory, robots_loader=robots) == "published"
    return source_id


def other_agent() -> uuid.UUID:
    with session_scope() as session:
        if session.get(Agent, OTHER_AGENT) is None:
            session.add(Agent(id=OTHER_AGENT, name="Isolation test agent"))
    return OTHER_AGENT


OTHER_SITE = {
    "http://other.fixture.test/": result(
        "http://other.fixture.test/", "# Zebra Lounge\nThe zebra lounge opens at 07:00 every day.", title="Zebra"
    )
}


def ask(client, conversation, text, client_id=None, token=None):
    return client.post(
        f"/api/v1/conversations/{conversation['conversation_id']}/messages",
        json={"client_message_id": client_id or uuid.uuid4().hex, "text": text},
        headers={"X-Conversation-Token": token if token is not None else conversation["token"]},
    )


def new_conversation(client, agent_id=DEMO_AGENT_ID):
    response = client.post(f"/api/v1/agents/{agent_id}/conversations")
    assert response.status_code == 201
    return response.json()


async def test_published_version_has_structured_passages(clean_db):
    source_id = await publish(site())
    with session_scope() as session:
        source = session.get(Source, source_id)
        hours = session.scalars(
            select(Page).where(Page.version_id == source.active_version_id, Page.canonical_url == f"{BASE}/hours")
        ).one()
        chunks = session.scalars(select(Chunk).where(Chunk.page_id == hours.id).order_by(Chunk.ordinal)).all()
    assert hours.chunk_count == len(chunks) > 0
    central = next(c for c in chunks if "Central branch" in c.prefix)
    assert central.prefix == "Northbridge Dental > Opening hours > Central branch"
    assert "Saturday: 09:00–13:00, by appointment only" in central.raw_text
    assert central.contextualized_text.startswith(central.prefix + "\n\n")


async def test_known_passages_and_table_units_are_retrieved(clean_db):
    await publish(site())
    with session_scope() as session:
        snapshot = take_snapshot(session, DEMO_AGENT_ID, SETTINGS)
        result_hours = search_knowledge(session, snapshot, "When does Central close on Friday?", SETTINGS)
        result_price = search_knowledge(session, snapshot, "What is the price of cleaning in EUR?", SETTINGS)
    top = result_hours.evidence[0]
    assert top.url == f"{BASE}/hours" and "08:00–20:00" in top.text and top.label == "S1"
    assert any("Price (EUR)" in e.text and "| Cleaning | 80 |" in e.text for e in result_price.evidence)
    assert len(result_hours.evidence) <= SETTINGS.retrieval_max_children
    assert sum(e.tokens for e in result_hours.evidence) <= SETTINGS.retrieval_max_evidence_tokens


async def test_two_agents_are_isolated(clean_db):
    await publish(site())
    agent_b = other_agent()
    await publish(OTHER_SITE, agent_id=agent_b, url="http://other.fixture.test/", name="Zebra")
    with session_scope() as session:
        snap_a = take_snapshot(session, DEMO_AGENT_ID, SETTINGS)
        snap_b = take_snapshot(session, agent_b, SETTINGS)
        assert not search_knowledge(session, snap_a, "zebra lounge", SETTINGS).evidence
        assert search_knowledge(session, snap_b, "zebra lounge", SETTINGS).evidence[0].url == "http://other.fixture.test/"
        # Even a forged snapshot that names agent B's version returns nothing for agent A (SQL filter).
        snap_a.version_ids  # noqa: B018 - property access for clarity
        snap_a.entries.extend(snap_b.entries)
        assert lexical_search(session, snap_a, "zebra lounge", 12) == []


async def test_disabled_and_deleted_sources_are_excluded(clean_db, client):
    source_id = await publish(site())
    with session_scope() as session:
        snapshot = take_snapshot(session, DEMO_AGENT_ID, SETTINGS)
    client.patch(f"/api/v1/sources/{source_id}", json={"enabled": False})
    with session_scope() as session:
        # The stale snapshot still names the version, but the SQL filter drops disabled sources.
        assert lexical_search(session, snapshot, "Central Friday", 12) == []
        with pytest.raises(AppError) as info:
            take_snapshot(session, DEMO_AGENT_ID, SETTINGS)
        assert info.value.code == "NO_ACTIVE_KNOWLEDGE"
    client.patch(f"/api/v1/sources/{source_id}", json={"enabled": True})
    client.delete(f"/api/v1/sources/{source_id}")
    with session_scope() as session:
        assert lexical_search(session, snapshot, "Central Friday", 12) == []


async def test_chat_answers_with_server_resolved_citations(clean_db, client):
    source_id = await publish(site())
    conversation = new_conversation(client)
    assert conversation["mode"] == "mock"
    response = ask(client, conversation, "When does Central close on Friday?")
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "mock" and body["mock_strategy"] == "extractive"
    assert body["status"] == "answered"
    assert body["answer"].startswith("Offline demo (extractive, no AI)")
    citation = body["citations"][0]
    assert citation["id"] == "S1" and citation["url"] == f"{BASE}/hours"
    assert citation["page_title"] == "Opening hours" and citation["excerpt"]
    with session_scope() as session:
        source = session.get(Source, source_id)
        assert citation["source_version_id"] == str(source.active_version_id)
        trace = session.scalars(
            select(RetrievalTrace).where(RetrievalTrace.assistant_message_id == uuid.UUID(body["message_id"]))
        ).one()
        evidence = {item["label"]: item for item in trace.evidence}
        stored = session.scalars(
            select(Chunk).where(Chunk.id.in_([uuid.UUID(c) for c in evidence["S1"]["chunk_ids"]]))
        ).all()
        assert stored and all(chunk.version_id == source.active_version_id for chunk in stored)
    listing = client.get(
        f"/api/v1/conversations/{conversation['conversation_id']}/messages",
        headers={"X-Conversation-Token": conversation["token"]},
    ).json()
    assert [m["role"] for m in listing["items"]] == ["user", "assistant"]
    assert listing["items"][1]["citations"][0]["historical"] is False
    trace_view = client.get(f"/api/v1/admin/messages/{body['message_id']}/trace").json()
    assert trace_view["evidence"][0]["label"] == "S1" and trace_view["lexical_candidates"]


async def test_conversation_token_is_required(clean_db, client):
    await publish(site())
    conversation = new_conversation(client)
    assert ask(client, conversation, "Hours?", token="wrong-token").status_code == 404
    assert ask(client, conversation, "Hours?", token="").status_code == 404
    url = f"/api/v1/conversations/{conversation['conversation_id']}/messages"
    assert client.get(url).status_code == 404
    assert client.get(url, headers={"X-Conversation-Token": "nope"}).status_code == 404


async def test_duplicate_send_returns_saved_result(clean_db, client):
    await publish(site())
    conversation = new_conversation(client)
    first = ask(client, conversation, "When does Central close on Friday?", client_id="client-msg-0001").json()
    second = ask(client, conversation, "When does Central close on Friday?", client_id="client-msg-0001").json()
    assert first == second
    with session_scope() as session:
        replies = session.scalars(select(Message).where(Message.role == "assistant")).all()
    assert len(replies) == 1


async def test_one_reply_in_flight_per_conversation(clean_db, client):
    await publish(site())
    conversation = new_conversation(client)
    with session_scope() as session:
        convo = session.get(Conversation, uuid.UUID(conversation["conversation_id"]))
        convo.inflight_message_id = uuid.uuid4()
        from datetime import UTC, datetime

        convo.inflight_started_at = datetime.now(UTC)
    response = ask(client, conversation, "Hours?")
    assert response.status_code == 409
    assert response.json()["error"] == {
        "code": "CONVERSATION_BUSY",
        "message": "A reply is still being generated for this conversation.",
        "retryable": True,
    }


async def test_no_knowledge_is_an_operational_error_not_an_answer(clean_db, client):
    conversation = new_conversation(client)
    response = ask(client, conversation, "Hours?", client_id="client-msg-0002")
    assert response.status_code == 503 and response.json()["error"]["code"] == "NO_ACTIVE_KNOWLEDGE"
    again = ask(client, conversation, "Hours?", client_id="client-msg-0002")
    assert again.status_code == 503 and again.json()["error"]["code"] == "NO_ACTIVE_KNOWLEDGE"


async def test_unknown_facts_are_insufficient_evidence(clean_db, client):
    await publish(site())
    conversation = new_conversation(client)
    body = ask(client, conversation, "Do you sell bicycles?").json()
    assert body["status"] == "insufficient_evidence" and body["citations"] == []


async def test_knowledge_change_during_answer_is_discarded(clean_db, client, monkeypatch):
    source_id = await publish(site())
    conversation = new_conversation(client)
    import app.services.chat as chat_module

    original = chat_module.generate_answer

    def disable_then_generate(*args, **kwargs):
        with session_scope() as session:
            session.get(Source, source_id).enabled = False
        return original(*args, **kwargs)

    monkeypatch.setattr(chat_module, "generate_answer", disable_then_generate)
    response = ask(client, conversation, "When does Central close on Friday?")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "KNOWLEDGE_CHANGED" and response.json()["error"]["retryable"]


async def test_live_mode_never_falls_back_to_mock(clean_db):
    await publish(site())
    with session_scope() as session:
        conversation = Conversation(agent_id=DEMO_AGENT_ID, token_hash="x" * 64)
        session.add(conversation)
    import hashlib

    token = "test-token"
    with session_scope() as session:
        session.get(Conversation, conversation.id).token_hash = hashlib.sha256(token.encode()).hexdigest()
    live_no_key = Settings(ai_mode="openai", openai_api_key="")
    with pytest.raises(AppError) as info:
        send_message(conversation.id, token, "client-msg-0003", "Hours?", live_no_key)
    assert info.value.code == "OPENAI_NOT_CONFIGURED" and info.value.status_code == 503
    live_with_key = Settings(ai_mode="openai", openai_api_key="test-value-not-used")
    with pytest.raises(AppError) as info:
        send_message(conversation.id, token, "client-msg-0004", "Hours?", live_with_key)
    assert info.value.code == "INDEX_PROFILE_MISMATCH"  # mock-built knowledge is not live-ready


async def test_citations_become_historical_after_source_deletion(clean_db, client):
    source_id = await publish(site())
    conversation = new_conversation(client)
    ask(client, conversation, "When does Central close on Friday?")
    client.delete(f"/api/v1/sources/{source_id}")
    listing = client.get(
        f"/api/v1/conversations/{conversation['conversation_id']}/messages",
        headers={"X-Conversation-Token": conversation["token"]},
    ).json()
    citation = listing["items"][1]["citations"][0]
    assert citation["historical"] is True and citation["excerpt"]
