# Implementation status

Honest record of what is implemented and verified. "Passed" means the command was run and
its output was observed; nothing here is claimed without a run.

Environment for all runs below: Windows 11 host, Docker Desktop 29.5.2 (WSL2, 16 CPUs, 14 GB),
Compose v5.1.4, Node 24.18 / npm 11.16 (host), uv 0.11.17. Backend Python runs in containers
(Python 3.12.15); host unit-test runs use uv-managed Python 3.12.13.

---

## Milestone 0 — Foundations (no credentials) — DONE

**Objective:** runnable scaffold, lockfiles, Compose, health/readiness, migrations, seeded agent,
`.env.example`, deterministic fixture site, frontend navigation, network boundary before any
external crawling.

**Changes**
- Backend package `services/backend/app` (settings with hard caps, JSON logging with redaction,
  error envelope, SQLAlchemy models for the full data model, Alembic `0001_initial`, health/ready/
  status/agents routes, worker heartbeat loop, CLI for migrate/seed/reset).
- `uv.lock` (115 packages; crawl4ai 0.9.5 + openai 3.35.1 resolve together) and
  `apps/web/package-lock.json`.
- Compose: `db`, `migrate`, `api`, `worker`, `egress-proxy` (Smokescreen), `web` (nginx).
  Overlay `compose.fixtures.yaml`: `fixture-site`, `canary`, `test`, `e2e`.
- Fixture website for the fictional Northbridge Dental clinic with scenarios `v1`/`v2`/`outage`.
- Frontend shell: Knowledge Sources, Conversations & traces, Chat; status chip; mock banner;
  safe Markdown renderer.
- `scripts/dev.py` task runner, `scripts/check_secrets.py`, `scripts/check_policy.py`.

**Verification (commands run, results observed)**

| Command | Result |
|---|---|
| `uv run alembic upgrade head` / `downgrade base` / `upgrade head` / `alembic check` (temporary pgvector container) | all succeeded; `alembic check`: "No new upgrade operations detected" |
| `uv run pytest tests/unit -q` (host) | 12 passed |
| `npx tsc --noEmit -p tsconfig.json` and `npx vitest run` (host) | typecheck clean; 5 passed |
| `python scripts/dev.py demo` | stack built and ready: `mode=mock worker=True profile=mock:lexical:cl100k_base:chunker-v1` |
| `python scripts/dev.py test-backend` | 26 passed (unit, PostgreSQL integration incl. migration up/down/up on a fresh DB, egress denial tests) |
| `python scripts/dev.py test-web` | typecheck + 5 tests passed in `node:24.22.0` container |
| `python scripts/dev.py down` then `python scripts/dev.py up` (normal mode) | seeded agent still present; `fixture_exception_active=false`, no allowed hosts; proxy log `address exceptions: none` |
| `python scripts/check_secrets.py`, `python scripts/check_policy.py` | both passed |

**Egress evidence (tests/crawler/test_egress.py):** through the proxy, the fixture site returns
200; the canary IP, `rebind.fixture.test` (approved name resolving to a private IP), cloud
metadata IP, `db:5432`, the proxy's loopback and an unapproved public host all get HTTP 407 with
`X-Smokescreen-Error`, and the canary hit count stays 0. A direct (non-proxied) connection from the
worker's networks to the fixture network fails. HTTPS CONNECT to a private IP is refused.

**Limitations:** no ingestion yet; UI pages are placeholders.

**Next:** Milestone 1 — durable ingestion vertical slice.

---

## Milestone 1 — Durable ingestion vertical slice — DONE

**Objective:** source creation, worker leasing, real Crawl4AI crawl of the fixture, page storage,
failures, progress polling and a source inspector.

**Changes**
- `services/urls.py` (normalisation, tracking-parameter removal, exact-host approval, scope,
  exclusions, unsupported extensions, query-variant cap), `providers/robots.py` (RFC 9309
  semantics, fetched through the proxy), `providers/crawl4ai_fetcher.py` (adapter returning our own
  `FetchResult`; proxy-only Chromium; route guard), `services/extraction.py` (cleaning, cookie
  banners, boilerplate lines kept only on the seed page), `services/ingestion.py` (level-ordered
  BFS, rate limiting, retries with Retry-After, page cap with capacity reserved for refresh
  rechecks, depth/deadline truncation, duplicate/canonical handling), `services/jobs.py` (enqueue,
  SKIP LOCKED lease, heartbeat, own-lease reclaim, exhausted-attempt failure),
  `services/publishing.py` (publication policy + locked publish transaction),
  `services/sources.py`, `worker/runner.py`, admin API routes.
- UI: Add Knowledge Sources form (scope, exclusions, bounded page limit, approved hosts shown),
  source cards with honest status labels and live counters (no percentage), actions
  (inspect/enable/disable/refresh/retry/delete with confirm), source inspector (versions, page table
  with outcome/error/HTTP/fetched/passages, requested→final URLs), page view with sanitized Markdown.

**Bug found by tests and fixed:** leasing did not move a job out of `queued`, so a second worker
could lease the same job; the lease now sets the stage atomically.

**Verification (commands run, results observed)**

| Command | Result |
|---|---|
| `uv run pytest tests/unit -q` (host) | 81 passed |
| `python scripts/dev.py test-backend` | 123 passed (incl. real Chromium crawls of the fixture through the proxy) |
| `python scripts/dev.py test-web` | typecheck + 13 tests passed |
| API: create `http://clinic.fixture.test/` (exclude `/blog`) and poll `/jobs/{id}` every 2 s | published v1 in ~34 s: 29 discovered, 24 attempted, 18 imported, 2 failed, 9 skipped; status `succeeded_with_warnings` |
| `python scripts/dev.py test-recovery` | PASS — worker SIGKILLed while `fetching`; restarted worker re-leased the job (attempt 2), abandoned the half-built staging version and published |
| Headless Playwright screenshots of `/admin/sources`, the inspector and a page view (`e2e` container) | rendered with no console errors; every outcome class visible |

**Gate evidence (tests/crawler/test_crawl_fixture.py, tests/integration/test_jobs_runner.py):**
JS-inserted parking text captured; prices table keeps `Price (EUR)`; footer fact kept once (seed
page); cookie banner absent; excluded `/blog/`, robots-disallowed `/private/staff`, `.pdf`,
off-host and private-IP redirects (HTTP 407 from the proxy), 404 and 500 all classified; canary hit
count unchanged; page-scope imports exactly one page; `max_pages=4` reads exactly 4 pages and
records `PAGE_LIMIT`; cancelled/deleted sources cannot publish (row-locked re-check); a crash after
publication is reconciled without publishing twice; failed refresh (503 on a known page) keeps the
previous version; refresh with 410 retires the page.

**Limitations:** no chunks/passages or chat yet (passage counts are 0). Robots redirects are
treated as "no robots file". Per-host rate limiting assumes one host per job (true by design).

**Next:** Milestone 2 — chunking, versions with passages, lexical retrieval and mock chat.

---

## Milestone 2 — Chunking and offline retrieval — DONE

**Objective:** structure-aware passages, versioned publication with passages, lexical index,
inspectable passages, and mock extractive chat with citations.

**Changes**
- `services/chunking.py` (chunker-v1): heading tree, FAQ/question detection, parents grouped by
  H1/H2 and split above 1,200 tokens, children ≤ 450 tokens measured on the final
  `prefix + "\n\n" + body`, sentence overlap ≤ 40 tokens for long prose only, tables split by row
  groups with header/units/footnotes repeated (oversize rows flagged), lists split with the lead-in
  repeated. `services/tokens.py` (cl100k_base).
- Worker stages `chunking` and `indexing` (embeddings only for the live profile) run after the
  publication decision, so failed refreshes never pay for them.
- `services/search.py`: snapshot of active versions per message, lexical search (`simple` config,
  OR of query lexemes, query-side stopwords), exact pgvector branch, RRF k=60, dedupe, ≤ 6
  children, parent expansion within 4,000 tokens, labels after expansion. Both SQL branches filter
  by agent, enabled/non-deleted source, snapshot version, published status and profile.
- `services/citations.py` (server validation), `providers/mock_responder.py` (extractive +
  fixture-only scripted), `services/rewrite.py`, `services/answer.py`, `services/chat.py`,
  chat API (`/agents/{id}/conversations`, `/conversations/{id}/messages`), admin traces.
- Implemented ahead of milestone 3 (tested there): OpenAI generation/rewrite/embedding adapters,
  conversation token ownership, deduplicated sends, in-flight 409, knowledge-changed re-check.
- UI: customer `/chat` (separate layout without admin navigation/status; persistent mock label),
  admin "Ask the knowledge base" panel, chunk inspector, Conversations & traces list and trace view.

**Verification (commands run, results observed)**

| Command | Result |
|---|---|
| `uv run pytest tests/unit -q` (host) | 112 passed |
| `python scripts/dev.py test-backend` | 167 passed |
| `python scripts/dev.py test-web` | typecheck + 19 tests passed |
| `python scripts/dev.py reset --yes`, `demo`, import via API, 9 demo questions via API (scratch script) | import published v1 (18 pages); answers in ~25–200 ms with citations; insurance → `insufficient_evidence` (scripted); booking → no booking claim, cites `/booking`; "weekend hours" → `needs_clarification`; "And Sundays?" after a Central question → `Central branch: Sunday: closed [S1]` |
| Headless Playwright on `/chat`, Ask panel and trace view | rendered, no console errors; chat page shows no admin navigation |

**Gate evidence (tests/unit/test_chunking.py, tests/integration/test_retrieval_chat.py):** known
passages retrieved (Central hours, prices table with `Price (EUR)`); citations resolve to stored
chunks of the snapshot version; headings in prefixes; agent B's content is invisible to agent A
even with a forged snapshot (SQL filter); disabled/deleted sources excluded from SQL; mock label in
every mock answer and `mode: "mock"` in every response.

**Limitations (honest):** mock answers quote passages; they are not evidence of real answer
quality. Lexical retrieval has no synonyms or semantics (e.g. "weekend" does not match
"Saturday"); the scripted fixture replies cover the demo's ambiguous/insurance/booking questions
in mock mode only.

**Next:** Milestone 3 — refresh UX, conversation failure handling, OpenAI adapter contract tests,
hybrid search on real pgvector.
