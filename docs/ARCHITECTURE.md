# Architecture

A local-only demo of website-backed **text** chat. An administrator adds an approved website,
a background worker reads it with Crawl4AI and builds a versioned, searchable knowledge base, and a
customer asks questions in a text messenger. Answers cite the website passages they rely on.

## Services

```
                         127.0.0.1:8080 (only published port)
                                   │
                              ┌────▼────┐   public network
     browser (admin, chat) ──▶│   web   │──────────────────┐
                              │ (nginx) │                  │
                              └─────────┘             ┌────▼────┐      OpenAI API
                                                      │   api   │────▶ (live mode only)
                                                      │(FastAPI)│
                                                      └────┬────┘
            backend network (internal: no internet)        │
        ┌──────────────────────────────┬───────────────────┘
   ┌────▼─────┐                   ┌────▼────┐
   │    db    │◀──────────────────│ worker  │  Crawl4AI + Chromium, one browser per job
   │PostgreSQL│                   └────┬────┘
   │+pgvector │                        │ crawl network (internal)
   └──────────┘                   ┌────▼──────────┐   egress network
                                  │ egress-proxy  │──────────────────▶ approved public hosts
                                  │ (Smokescreen) │                    (+ api.openai.com)
                                  └────┬──────────┘
                                       │ fixture_net (internal; demo/test overlay only)
                               ┌───────▼──────┐  ┌────────┐
                               │ fixture-site │  │ canary │
                               └──────────────┘  └────────┘
```

| Service | Role |
|---|---|
| `db` | PostgreSQL 18 + pgvector 0.8.7; named volume `pgdata` (data survives restarts) |
| `migrate` | One-shot: `alembic upgrade head` + idempotent seed of the demo agent |
| `api` | FastAPI: admin routes, customer chat, OpenAPI docs. Never crawls. |
| `worker` | Leases ingestion jobs from PostgreSQL; owns the Chromium lifecycle; chunks, embeds (live profile) and publishes versions |
| `egress-proxy` | Smokescreen: the only route out for the worker. Hostname ACL + post-DNS private-range denial |
| `web` | nginx serving the built React app; proxies `/api` to the API |
| `fixture-site`, `canary` | Demo/test overlay only: the fictional clinic website and a request recorder that must never be reached |

There is no Redis, Celery, Kubernetes or separate vector database. FastAPI `BackgroundTasks` is not
used for ingestion; jobs are durable rows.

## Code layout

```
apps/web/                         React + TypeScript (Vite) UI and its unit tests
services/backend/app/api/         HTTP routes, request schemas, error envelope, request IDs
services/backend/app/models/      SQLAlchemy models (agents, sources, versions, pages, chunks, jobs, chat, traces)
services/backend/app/services/    urls, sources, jobs, ingestion (crawl_source), extraction (extract_page),
                                  chunking (chunk_page), indexing, embedding_index (embed_texts),
                                  search (search_knowledge), rewrite, answer (generate_answer),
                                  citations, publishing (publish_version), chat
services/backend/app/providers/   crawl4ai_fetcher, robots, openai_client/generation/embeddings, mock_responder
services/backend/app/worker/      lease loop, heartbeat thread, job runner
services/backend/migrations/      Alembic
services/backend/tests/           unit, integration (PostgreSQL), crawler (Chromium + proxy), e2e, live
fixtures/site/                    deterministic fictional clinic website (scenarios v1 / v2 / outage)
fixtures/evals/                   evaluation dataset and refresh/deletion scenarios
infra/                            Dockerfiles, nginx, egress proxy
scripts/                          dev.py task runner, secret/policy checks, recovery check
```

Interfaces are plain service functions; there is no agent-orchestration framework.

## Ingestion flow

1. `POST /agents/{id}/sources` validates the URL against the exact-host allowlist, stores the
   source and a `queued` job, and returns 202.
2. The worker leases the job with `UPDATE … WHERE id = (SELECT … FOR UPDATE SKIP LOCKED)`, moving
   it out of `queued` in the same statement. A heartbeat thread renews the lease every 10 s and
   relays cancellation. Expired leases are re-leased (bounded attempts). A restarted worker reclaims
   its own leases immediately. A crash after publication is reconciled, never republished.
3. Each attempt creates a fresh **staging** version. The crawler is a level-ordered BFS:
   - Crawl4AI fetches one URL per call through the proxy.
   - It respects robots.txt (fetched through the proxy), the page cap, depth, the per-host
     interval, query-variant caps and exclusions.
   - Transient failures are retried with Retry-After.
   - Results are handled in level order, so caps are deterministic.
   - Every page outcome is stored, including failures and skips.
4. Boilerplate lines repeated across most pages are removed except on the seed page.
5. The publication policy decides first: seed and ≥1 usable page for an initial import; full
   recheck of known pages for a refresh. Only then are chunks built and (live profile) embeddings
   created or reused.
6. `publish_version` locks the source row, re-checks deletion/cancellation and swaps
   `active_version_id` in one transaction. Published versions are immutable.

## Answer flow

1. `POST /conversations/{id}/messages` checks the conversation token (hash compared in constant
   time), deduplicates on `client_message_id`, and takes the conversation's in-flight slot.
2. It snapshots the active versions of the agent's enabled, non-deleted sources whose profile
   matches the current mode.
3. Follow-ups are rewritten into a standalone search query: a deterministic rule in mock mode, one
   small structured call in live mode, only when the message has referential cues. The original
   question is what gets answered.
4. `search_knowledge` runs lexical search (and vector search in live mode). Both are filtered by
   agent, source state, snapshot version and profile inside SQL. Results are fused with RRF,
   de-duplicated and expanded to parent sections within a 4,000-token budget; labels are assigned
   afterwards.
5. `generate_answer`:
   - **Mock mode** uses the extractive responder or the fixture-only scripted responder, both
     explicitly labelled.
   - **Live mode** uses OpenAI Responses with strict JSON output and `store=false`. Evidence goes in
     the user turn as untrusted data.
   - The server validates every citation. Invalid or malformed output gets one retry, then an
     explicit error.
6. Before delivering, the server re-checks that no snapshot source was disabled or deleted;
   otherwise it returns `KNOWLEDGE_CHANGED`. It then persists the reply, server-built citations
   (title, URL, excerpt, version) and an admin-only trace.

## Data model invariants

1. Queries only see enabled, non-deleted sources of the requesting agent, through active published
   versions built under the current index profile.
2. Published versions are immutable; refresh builds a separate staging version.
3. Active versions are snapshotted once per message; old and new pages are never mixed.
4. Deletion or disablement during an answer discards it (`KNOWLEDGE_CHANGED`). A refresh alone
   does not; the answer exposes its version and timestamp.
5. Deletion tombstones the source immediately and requests cancellation; the publish transaction
   re-checks under a row lock. Earlier answers keep their excerpts, marked historical.
6. Index profile = provider + model + dimensions + tokenizer + chunker version. Vectors from
   different profiles are never compared; switching modes requires a refresh.

## Security boundary (proportional to a local demo)

- Only `127.0.0.1:8080` is published. The admin area has no authentication. This is **not** a
  multi-tenant security boundary.
- Crawling is limited to operator-approved exact hostnames, or any public hostname when
  `CRAWL_ALLOW_ANY_PUBLIC_HOST=true` (DECISIONS.md D15). In both modes the egress proxy plus the
  internal-only networks block private and internal addresses at connection time (DECISIONS.md D4). The worker removes credentials
  from its environment before starting Chromium.
- Scraped HTML is never rendered. Markdown is shown with raw HTML disabled and sanitized; links use
  `rel="noopener noreferrer nofollow"`. nginx sets a strict CSP for the SPA.
- Logs carry IDs, counts, timings, error codes and provider request IDs. They contain no message
  text or credentials, and a redaction filter backs this up.
