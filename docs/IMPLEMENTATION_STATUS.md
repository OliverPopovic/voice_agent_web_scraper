# Implementation status

Honest record of what is implemented and verified. "Passed" means the command was run and
its output was observed; nothing here is claimed without a run.

Environment for all runs below: Windows 11 host, Docker Desktop 29.5.2 (WSL2, 16 CPUs, 14 GB),
Compose v5.1.4, Node 24.18 / npm 11.16 (host), uv 0.11.17. Backend Python runs in containers
(Python 3.12.15); host unit-test runs use uv-managed Python 3.12.13.

## Overall status (2026-10-20)

**Offline implementation complete and verified. Live checks run: the automated live gates are met.
The required human review of the live answers is still pending, so the MVP is not yet declared
fully validated.**

| Milestone | Status |
|---|---|
| 0 Foundations | Done, verified |
| 1 Durable ingestion | Done, verified (incl. worker crash recovery) |
| 2 Chunking + offline retrieval | Done, verified |
| 3 Refresh, conversations, failure handling, OpenAI adapters (stubbed transport) | Done, verified |
| 4 Live OpenAI activation | **Run 2026-10-20.** Smoke check, live rebuild, 26-case live evaluation (recall@6 1.00, status 1.00, 0 fabricated URLs, p50/p95 1.9/3.5 s), 4/4 live scenarios, live tests, live e2e. **Human review pending.** |
| 5 Packaging and handoff | Done, verified (fresh-environment offline run, plus the live runs above) |

Completion checklist (handoff §15):

- [x] Text-only UI and dependencies (`scripts/check_policy.py`).
- [x] Real Crawl4AI fixture ingestion with bounded scope.
- [x] Durable progress and recovery, clear errors, persistent storage.
- [x] Inspectable structure-aware chunks and source metadata.
- [x] Versioned publication, refresh, disable and deletion rules.
- [x] Agent-scoped retrieval and conversation ownership.
- [x] Explicit offline mode and working deterministic tests.
- [x] OpenAI generation/embedding adapters implemented; secrets stay server-side. Contract-tested with a stubbed transport only.
- [ ] Citation provenance validation **plus evaluated factual support**. Provenance is validated, and 26/26 live answers are supported in an assistant review; **human confirmation pending**.
- [x] Live integration tested: smoke, live rebuild, eval, scenarios, live tests and e2e (2026-10-20). Activation instructions are in README "Enabling live OpenAI mode".
- [x] Reproducible setup, test commands, offline evaluation results and limitations.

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

---

## Milestone 3 — Refresh, conversations and failure handling — DONE

**Objective:** conversation ownership and deduplication, enable/disable/delete, versioned refresh,
warning UI, trace view, and real OpenAI adapters verified with a stubbed SDK transport — no paid
calls.

**Changes**
- `tests/openai_stub.py`: programmable `httpx2.MockTransport` stand-in for the Responses and
  Embeddings APIs. Its embeddings are deterministic bag-of-words vectors, so hybrid retrieval can
  be tested on real pgvector.
- Contract tests for generation, rewrite and embeddings (`tests/unit/test_openai_contract.py`).
- Live-profile pipeline tests on PostgreSQL/pgvector (`tests/integration/test_live_pipeline.py`).
- Real-fixture refresh scenarios with Chromium (`tests/crawler/test_crawl_fixture.py`).
- `docs/API.md`: routes, additions and the deliberate error/HTTP mapping.
- Embedding reuse query moved to SQLAlchemy 2.1's `postgresql.distinct_on`.

**Verification (commands run, results observed)**

| Command | Result |
|---|---|
| `uv run pytest tests/unit -q` (host) | 134 passed |
| `python scripts/dev.py test-backend` (fresh image) | 196 passed in 242 s |

**Gate evidence:**
- **Failed refresh retains prior knowledge.** The real fixture's `outage` scenario fails the refresh with `REFRESH_INCOMPLETE`; v2 stays active and the attempt is abandoned.
- **Successful refresh replaces facts.** The `v2` refresh publishes the 10:00–14:00 hours.
- **Deleted pages are retired.** The 410 `/services/whitening` page is retired with a `PAGES_RETIRED` warning; the old version is kept, immutable.
- **Provider failure differs from missing evidence.** An OpenAI 503 returns `PROVIDER_UNAVAILABLE` (502, retryable) and is stored as a failed reply. An unknown fact is a normal 200 `insufficient_evidence`.
- **Injected website text cannot change settings.**
  - It reaches the model only inside the `<evidence>` block of the user turn.
  - `instructions` is the fixed behaviour prompt; no `tools` are sent; `store=false`.
  - Settings and `/system/status` are unchanged afterwards.
- **Generation contract.** Missing key → `OPENAI_NOT_CONFIGURED` (no mock fallback):
  - 401/403 → `PROVIDER_AUTH_FAILED`; model 404 → `MODEL_UNAVAILABLE`.
  - 429 → `PROVIDER_RATE_LIMITED`, with `Retry-After` forwarded.
  - Timeout → `PROVIDER_TIMEOUT` 504; refusal → `PROVIDER_REFUSED`.
  - Incomplete output, malformed JSON or a fabricated/mismatched citation is retried exactly once, then `INVALID_MODEL_OUTPUT`.
  - URLs not present in the evidence are rejected; a valid abstention is accepted.
- **Embeddings.**
  - Unchanged passages are never re-embedded; only the changed hours passage is embedded on refresh.
  - An embedding 429 fails the refresh and keeps the old version.
  - The vector branch applies the same agent/source/version filters.

**Limitations:** the stub validates the request/response contract, not the real model's
behaviour. Live acceptance is milestone 4.

**Next:** Milestone 4 — live activation (blocked on credentials); Milestone 5 — packaging.

---

## Milestone 4 — Live OpenAI activation — RUN 2026-10-20 (human review pending)

The user provided an API key on 2026-10-20 and asked for live mode. It was pasted into the chat,
which was not requested. The key was stored only in the gitignored `.env`. Logs, reports and
tracked files were checked afterwards and contain no part of it. **Because it appeared in a chat
transcript, it should be rotated.** Live runs were bounded to the activation checklist.

**Results (details in docs/EVALUATION.md):**

| Command | Result |
|---|---|
| `python scripts/dev.py demo` with `AI_MODE=openai` | status: `mode=openai`, `key_configured=true`, existing mock-built source reported incompatible |
| Chat before the rebuild | 503 `INDEX_PROFILE_MISMATCH` (no mock fallback) |
| `python scripts/dev.py smoke-live --confirm` | embedding 1536 dims; `gpt-6-luna` completed, structured output valid, 2.1 s |
| Refresh of the demo source in live mode | published the live profile in 36 s; 44 embeddings in 1 request through the egress proxy (worker → Smokescreen → api.openai.com) |
| `python scripts/dev.py eval-live --confirm --max-cases 26` | 26 cases, 0 errors; recall@6 **1.00**; status accuracy **1.00**; facts pre-screen 26/26; fabricated URLs 0; p50/p95 **1.9 / 3.5 s**; 2 forbidden-claim flags, both false positives on negations |
| `python scripts/dev.py eval-scenarios --confirm` | first run 3/4: `refresh-02` expectation was wrong (fact still on /prices). After correcting the scenario, **4/4** |
| `python scripts/dev.py test-live` | 2 passed |
| `python scripts/dev.py test-e2e` (live mode; test made mode-aware) | 1 passed (117.5 s) |

**Still open:**
- **Human review** of the 26 live answers (gate: ≥ 90 % factual correctness). The assistant's own
  review found 26/26 correct.
- **Key rotation**, since the key appeared in the chat.

**Tooling delivered:**

| Command | What it does |
|---|---|
| `python scripts/dev.py smoke-live --confirm` | One embedding and one short Responses generation. Prints model, usage and request IDs. Refuses to run without `AI_MODE=openai`, a key, `LIVE_TESTS_ENABLED=true` and `--confirm`. |
| `python scripts/dev.py eval-live --confirm --max-cases 26` | Live evaluation through the chat pipeline. Needs the same opt-ins plus a case cap. |
| `python scripts/dev.py eval-scenarios --confirm` | Refresh/deletion scenarios in live mode. Rebuilds the live profile, including embeddings. |
| `python scripts/dev.py test-live` | `tests/live` (2 tiny calls). Skips without a key ("2 skipped"); with the key: 2 passed. |

**Key-activation checklist:** README → "Enabling live OpenAI mode" (steps 1–6).

**Confirmed by the live runs:**
- the account can use `gpt-6-luna` and `text-embedding-3-small`;
- strict structured output works, with no invalid-output retries in 44 model-backed replies;
- the worker's embedding calls go through the egress proxy;
- embeddings for unchanged passages are reused across refreshes.

Cost has not been measured from billing. Token counts are recorded in docs/EVALUATION.md.

---

## Milestone 5 — Demo packaging and handoff — DONE (offline)

**Changes**
- README: prerequisites, Windows notes, plain-Compose equivalents, usage, live activation,
  configuration, crawling real sites, troubleshooting for every case listed in handoff §14.
- docs: ARCHITECTURE.md, API.md, DECISIONS.md (D1–D14), EVALUATION.md, DEMO_SCRIPT.md.
- Evaluation dataset: 26 cases plus 4 refresh/deletion scenarios. Runner `app/evaluation.py`; CLI
  `eval`, `eval-scenarios`, `smoke-live`; `dev.py` saves reports to `reports/`.
- Browser end-to-end test (`tests/e2e/test_ui_flow.py`): add source → progress → passage → chat
  citation → v2 refresh → updated answer and version → outage refresh keeps serving → trace view.
- Opt-in `live-test` Compose service and `dev.py test-live`.

**Bugs found during packaging and fixed:**
- The evaluation dataset path lookup crashed inside the image (`parents[3]`).
- Report output was mixed with JSON logs; report commands now log at WARNING.
- Two e2e locators were ambiguous (substring matches of "Message"/"Trace").

**Fresh-environment verification (2026-10-20, 13:10–13:21 local).** Each command was run in
sequence. Data volumes were deleted first; images came from the local build cache.

| Command | Result |
|---|---|
| `python scripts/dev.py reset --yes` | volumes removed |
| `python scripts/dev.py demo` | ready: `mode=mock worker=True` |
| `python scripts/dev.py test` | exit 0. Re-run with full output: secret scan and policy check passed; backend **196 passed, 3 deselected** (the e2e and live tests run via their own commands) in 223 s; frontend typecheck + **19 passed**. `test-web` now always re-executes the test stage (`--no-cache-filter test`). |
| `python scripts/dev.py test-e2e` | 1 passed (115.6 s) |
| `python scripts/dev.py test-recovery` | PASS: worker killed mid-import; job re-leased (attempt 2) and published |
| `python scripts/dev.py eval` | 26 cases, 0 errors; recall@6 0.87; status accuracy 0.923; facts pre-screen 19/26; fabricated URLs 0; p50/p95 12/23 ms |
| `python scripts/dev.py eval-scenarios` | 4/4 scenarios passed |
| `python scripts/dev.py test-live` | 2 skipped (no key, live tests disabled) |
| `python scripts/dev.py down` then `demo` | restarted; both agents and the e2e source with its active version persisted |

**Limitations (honest summary):**
- Offline answers are extractive quotes, labelled as such. They show that infrastructure works, not
  answer quality.
- Lexical retrieval misses synonyms and paraphrases (EVALUATION.md).
- The admin area has no authentication; this is a local demo only.
- Embedding dimensions are fixed at 1536 by the schema.
- Robots.txt redirects are treated as "no robots file".
- Credentials remain readable in the worker container's `/proc/1/environ` (DECISIONS D4).
- Live answer quality is assistant-reviewed only, so human review is pending (milestone 4).

**Next steps:**
1. Rotate the OpenAI key (it appeared in a chat transcript) and put the new one in `.env`.
2. Have a person review the 26 live answers in `reports/eval-live-*.md`.

---

## Change 2026-10-20 — any public website, 250-page limit (DECISIONS D15)

**Requested by the user:** add any website (not only approved hosts), and raise the page limit to 250.

**Changes**
- Opt-in `CRAWL_ALLOW_ANY_PUBLIC_HOST`: the API accepts public hostnames and rejects
  internal-looking ones. The proxy ACL becomes `open` while its IP rules stay in force.
- Seed redirects between a host and its `www.` sibling are followed (this mode only); robots.txt is
  fetched following same-site redirects.
- Hard page limit 250. Job time limit 30 min by default (hard cap 60).
- **Bug found and fixed:** Crawl4AI's `remove_overlay_elements` deleted the whole content of
  combis.hr, which wraps its page in a fixed-position smooth-scroll container. It is now off; cookie
  banners are still removed by consent-popup removal and cookie-line cleaning.

**Verification (commands run, results observed)**

| Command | Result |
|---|---|
| `uv run pytest tests/unit -q` (host) | 148 passed |
| `python scripts/dev.py test` (with `CRAWL_ALLOW_ANY_PUBLIC_HOST=true`) | secret/policy checks passed; backend 209 passed, 1 skipped (the "unapproved public host denied" case does not apply in open mode), 3 deselected; frontend 19 passed |
| Probe of `https://combis.hr/` with overlay removal on/off | on: 0 links, 11 chars; off: 30 links, 7.2k chars |
| API: create source `https://www.combis.hr/` (30 pages), live chat, then delete | seed redirected to `combis.hr` (`SEED_HOST_REDIRECT`); 100 discovered, 30 imported, 38 not read (page limit), 32 skipped (mostly PDFs); live answers cited `/en/about-us/`, `/en/` and the privacy-policy page |
| API: `localhost`, `db`, `169.254.169.254` as sources | all rejected with 422 |
