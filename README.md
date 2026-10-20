# Website Knowledge Chat (local MVP)

An administrator adds an approved website under **Add Knowledge Sources**. A background worker reads
it with [Crawl4AI](https://github.com/unclecode/crawl4ai), splits it into contextualised passages and
indexes it. A customer then asks questions in a **text** messenger and gets answers that cite the
website passages they rely on. Administrators can inspect pages, passages, failed jobs and retrieval
traces.

- **Offline mode (default, `AI_MODE=mock`):** lexical retrieval and labelled extractive/scripted
  answers. No API key, no external model calls.
- **Live mode (`AI_MODE=openai`):** OpenAI embeddings + hybrid retrieval + Responses API answers with
  server-validated citations. Live checks were run on 2026-10-20 and the automated gates are met;
  human review of the answers is pending (see [docs/EVALUATION.md](docs/EVALUATION.md) and
  [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md)).

> **Local demo only.** The admin area has no authentication and is not a security boundary. Only
> `127.0.0.1:8080` is published. Do not expose it on a network.

Text only: there is no voice, microphone, speech or telephony functionality.

## Contents

- [Prerequisites](#prerequisites)
- [Quick start (offline demo)](#quick-start-offline-demo)
- [Everyday commands](#everyday-commands)
- [Using the app](#using-the-app)
- [Tests and evaluation](#tests-and-evaluation)
- [Enabling live OpenAI mode](#enabling-live-openai-mode)
- [Configuration](#configuration)
- [Crawling real websites](#crawling-real-websites)
- [Troubleshooting](#troubleshooting)
- [Project layout and docs](#project-layout-and-docs)

## Prerequisites

- **Docker Desktop** with Compose v2. On Windows use the WSL2 backend. Give it at least 6 GB RAM;
  the worker's Chromium is capped at 2 GB.
- **Python 3.10+ on the host**, only to run the task runner `scripts/dev.py` (stdlib only, no
  packages). Every command also has a plain `docker compose` equivalent below.
- Internet access for the first build: images, Python/npm packages, Chromium and the egress-proxy
  release.

Nothing else is installed on the host. Backend code, Chromium and tests all run in containers.

## Quick start (offline demo)

```
cp .env.example .env            # Windows PowerShell: Copy-Item .env.example .env
python scripts/dev.py demo      # build + start, including the fictional clinic website
```

The first build takes several minutes, mostly for Chromium. When it prints `Offline demo is up`:

- Admin: http://127.0.0.1:8080/admin/sources
- Customer chat: http://127.0.0.1:8080/chat
- API docs: http://127.0.0.1:8080/api/v1/docs

In **Add Knowledge Sources**, add `http://clinic.fixture.test/` (scope *Whole website*, exclude
`/blog`). After about 35 seconds it is *Ready with warnings*, and you can ask questions in the chat.
A full walk-through is in [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md).

The migrate step runs automatically on `up`/`demo`. It applies migrations and seeds the demo agent.

## Everyday commands

| Task | `scripts/dev.py` | Plain Docker Compose equivalent |
|---|---|---|
| Start with the fixture site (demo/tests) | `python scripts/dev.py demo` | `docker compose -f compose.yaml -f compose.fixtures.yaml up -d --build` |
| Start in normal mode (no fixture site) | `python scripts/dev.py up` | `docker compose up -d --build` |
| Stop (data is kept) | `python scripts/dev.py down` | `docker compose -f compose.yaml -f compose.fixtures.yaml down` |
| Delete all demo data | `python scripts/dev.py reset --yes` | `docker compose -f compose.yaml -f compose.fixtures.yaml down -v` |
| Apply migrations | `python scripts/dev.py migrate` | `docker compose run --rm migrate python -m app.cli migrate` |
| Seed the demo agent | `python scripts/dev.py seed` | `docker compose run --rm migrate python -m app.cli seed` |
| Status (mode, worker, sources) | `python scripts/dev.py status` | `curl http://127.0.0.1:8080/api/v1/system/status` |
| Logs | `python scripts/dev.py logs -f worker` | `docker compose logs -f worker` |
| Switch fixture content | `python scripts/dev.py fixture-scenario v1\|v2\|outage` | `docker compose -f compose.yaml -f compose.fixtures.yaml exec fixture-site python /fixture/server.py --state-dir /state --set-scenario v2` |

Data lives in the Docker volume `pgdata` and survives `down`/`up` and container restarts.
`reset --yes` deletes it. To clear knowledge and conversations but keep the containers, run
`docker compose exec api python -m app.cli reset --yes`.

## Using the app

- **Add Knowledge Sources** (admin):
  - Enter a name, the URL (must be on an approved host), the scope (single page or whole site),
    excluded path prefixes, and the maximum pages (default 30, hard limit 250; depth 3; 2 pages at a
    time; at least 1 s between page starts).
  - Progress shows the stage and counters.
  - Labels: *Importing*, *Ready*, *Ready with warnings*, *Failed*, *Serving version N; latest
    refresh failed*, *Disabled*, *Needs rebuild for current mode*.
  - Actions: inspect, enable/disable, refresh, retry, delete.
- **Inspect:**
  - Versions, then every page with its outcome and error category, original → final URL, HTTP
    status, fetch time and passage count.
  - A page view with the sanitized text and each passage: source text, embedding text with prefix,
    heading path, token count and parent section.
- **Ask the knowledge base** (admin panel on the same page): the same pipeline as the customer
  chat, with a link to each reply's retrieval trace.
- **Customer chat** (`/chat`):
  - Text messenger with history, retry on failures and a new-conversation button.
  - Answers cite page title, URL and excerpt, plus the website version.
  - "The website doesn't cover this" and clarifying questions are normal answers; provider or
    configuration failures are shown as errors.
- **Conversations & traces** (admin): question, rewritten search query, version snapshot,
  candidates and ranks, the exact evidence given to the responder, timings, model and provider
  request IDs.

## Tests and evaluation

| Command | What runs |
|---|---|
| `python scripts/dev.py test` | Secret scan + policy check (host), backend tests in the `test` container (unit, PostgreSQL/pgvector integration, real Crawl4AI/Chromium crawls through the egress proxy), frontend typecheck + unit tests in a Node container |
| `python scripts/dev.py test-backend [-- -k chunk]` | Backend only (`docker compose -f compose.yaml -f compose.fixtures.yaml --profile test run --rm test pytest -q -m "not live and not e2e"`) |
| `python scripts/dev.py test-web` | Frontend only (`docker build -f infra/web.Dockerfile --target test --no-cache-filter test .`) |
| `python scripts/dev.py test-e2e` | Browser end-to-end flow against the running demo (requires `demo`) |
| `python scripts/dev.py test-recovery` | Kills the worker mid-import and verifies the job is re-leased and published |
| `python scripts/dev.py eval` / `eval-scenarios` | Offline evaluation / refresh and deletion scenarios. Reports go to `reports/` |
| `python scripts/dev.py test-live` | Opt-in live OpenAI checks (two tiny paid calls); skipped unless `LIVE_TESTS_ENABLED=true` and a key is set |
| `python scripts/check_secrets.py`, `python scripts/check_policy.py` | Credential scan; text-only, normal-mode egress and line-ending policy |

Default tests never call OpenAI. Integration tests use a separate database (`knowledge_test`).
Live tests (`tests/live`) are skipped unless `LIVE_TESTS_ENABLED=true`. Results and their caveats
are in [docs/EVALUATION.md](docs/EVALUATION.md).

## Enabling live OpenAI mode

Never paste the key into chat, code, `VITE_*` variables, screenshots or commits. It belongs only in
the server-side `.env` (gitignored) or a secret manager. Only the `api` and `worker` containers
receive it. The browser and the fixture site do not, and the worker removes it from its environment
before starting Chromium.

1. In `.env`, set the `OPENAI_API_KEY` value to your key (the line is already there, empty).
2. In the same file, set `AI_MODE=openai`. Check `OPENAI_CHAT_MODEL` (default `gpt-6-luna`) and
   `OPENAI_EMBEDDING_MODEL` (`text-embedding-3-small`, 1536 dimensions) against what your account
   can use. If the model is unavailable you get `MODEL_UNAVAILABLE`; choose another model
   explicitly, because nothing switches silently.
3. Restart: `python scripts/dev.py demo` (or `up`). `python scripts/dev.py status` must show
   `"mode": "openai"` and `"key_configured": true`. Only the boolean is ever shown, never the key.
4. Allow bounded live checks: set `LIVE_TESTS_ENABLED=true` in `.env`, restart, then run
   `python scripts/dev.py smoke-live --confirm`. This makes exactly one embedding request and one
   short generation, and prints model, usage and request IDs.
5. Rebuild knowledge for the live profile: click **Rebuild/Refresh** on each source. Sources
   imported in mock mode are *Needs rebuild for current mode* until refreshed. Chat returns
   `INDEX_PROFILE_MISMATCH` until then.
6. Run the live acceptance suite: `python scripts/dev.py eval-live --confirm --max-cases 26`, plus
   `python scripts/dev.py eval-scenarios --confirm`. Then have a person review the answers (see
   docs/EVALUATION.md). Optionally run the live tests: `python scripts/dev.py test-live`.

Costs are bounded by the page cap, embedding batch size (64), `OPENAI_MAX_OUTPUT_TOKENS` (800), one
retry for invalid output, `OPENAI_MAX_RETRIES` (2) and the explicit case cap. These limits are not a
guaranteed spending cap, so set spending limits in your OpenAI account as well. Ordinary test runs
never make live calls.

## Configuration

All settings come from the environment (`.env`, see [.env.example](.env.example)). Notable ones:

| Variable | Default | Notes |
|---|---|---|
| `AI_MODE` | `mock` | `mock` or `openai`; no fallback between them |
| `CRAWL_ALLOWED_HOSTS` | empty | Exact hostnames approved for crawling (empty = external crawling disabled, unless the next setting is on) |
| `CRAWL_ALLOW_ANY_PUBLIC_HOST` | `false` | `true` = accept any public website (see "Crawling real websites") |
| `CRAWL_SUBRESOURCE_ALLOWED_HOSTS` | empty | Extra hosts the browser may load scripts/styles from (e.g. a CDN) |
| `CRAWL_MAX_PAGES` / `CRAWL_MAX_DEPTH` / `CRAWL_CONCURRENCY` | 30 / 3 / 2 | Hard caps 250 / 5 / 4. `CRAWL_MAX_PAGES` is the form's default; each source can be set up to 250 |
| `CRAWL_PAGE_TIMEOUT_SECONDS` / `CRAWL_JOB_TIMEOUT_SECONDS` | 30 / 1800 | Hard caps 60 / 3600 |
| `CHUNK_TARGET_TOKENS` / `CHUNK_MAX_TOKENS` / `CHUNK_OVERLAP_TOKENS` | 350 / 450 / 40 | `cl100k_base` tokens, prefix included |
| `RETRIEVAL_MAX_EVIDENCE_TOKENS` | 4000 | Parent-expansion budget |
| `OPENAI_CHAT_MODEL` / `OPENAI_EMBEDDING_MODEL` | `gpt-6-luna` / `text-embedding-3-small` | See docs/DECISIONS.md D2 |
| `OPENAI_TEMPERATURE` / `OPENAI_REASONING_EFFORT` | empty | Sent only when set |
| `LIVE_TESTS_ENABLED` | `false` | Required (with `--confirm`) for any paid check |

**Browser and resources.** Chromium is installed in the backend image at `/opt/ms-playwright`
(`python -m playwright install --with-deps chromium` during the build), and the tokenizer is cached
at `/opt/tiktoken`. The worker runs one browser per job, with `shm_size: 1g`, `mem_limit: 2g`, 30 s
per page and 30 minutes per job. A 250-page crawl takes roughly 5–8 minutes: at most 2 pages load
at once, with at least 1 s between page starts.

## Crawling real websites

There are two modes, set in `.env`:

- **Any public website:** `CRAWL_ALLOW_ANY_PUBLIC_HOST=true`.
  - Any public hostname can be added in Add Knowledge Sources. The crawl stays on that website's
    own host.
  - If the start page redirects between `example.org` and `www.example.org`, the crawler follows
    and reports `SEED_HOST_REDIRECT`.
  - IP addresses, `localhost`, single-label names (`db`) and `.local`/`.internal` names are
    rejected.
- **Approved hosts only:** the default (`false`). Only the exact hostnames listed in
  `CRAWL_ALLOWED_HOSTS=www.example.org,docs.example.org` can be added. With the list empty,
  external crawling is off.

In both modes:

- The worker reaches the internet only through the Smokescreen egress proxy. The proxy resolves DNS
  itself and refuses private, loopback, link-local and cloud-metadata addresses at connection time.
  This is what keeps the crawler away from your internal network.
- Robots.txt and rate limits apply. Logins, CAPTCHAs and bot protection are not bypassed, so a site
  that blocks bots will show failed or blocked pages.
- Each source reads at most its page limit (default 30, up to **250**) and 3 links deep. Pages not
  read because of these limits are reported as *not read (limits)*, separately from errors.
- PDFs and other files are skipped and reported, not ingested.
- In approved-hosts mode, if a site needs scripts from another host (e.g. a CDN), add that host to
  `CRAWL_SUBRESOURCE_ALLOWED_HOSTS`.

After changing `.env`, restart with `python scripts/dev.py up` (or `demo`).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `OPENAI_NOT_CONFIGURED` in chat or status | `AI_MODE=openai` but no key in the server `.env`. Add it and restart, or set `AI_MODE=mock`. |
| `MODEL_UNAVAILABLE` / `PROVIDER_AUTH_FAILED` | The model is not enabled for the account, or the key was rejected. Check `OPENAI_CHAT_MODEL` / `OPENAI_EMBEDDING_MODEL` and the key; `smoke-live --confirm` shows which call fails. |
| Build fails at `playwright install` (browser installation failure) | Usually network or proxy during the build. Re-run `python scripts/dev.py demo`. Behind a corporate proxy, configure Docker Desktop's proxy settings. |
| `stack did not become ready` / database not ready | Check `python scripts/dev.py logs db migrate`. `migrate` must exit 0. Free disk space and Docker memory help. |
| Pages marked `ROBOTS_DISALLOWED` / `ROBOTS_UNAVAILABLE` | The site's robots.txt forbids the path, or robots.txt was unreachable (5xx/timeout means disallow everything, per RFC 9309). |
| `URL_NOT_ALLOWED` when adding a source | Not http(s), an IP address, a non-default port, embedded credentials, an internal-looking name, or (in approved-hosts mode) a host not in `CRAWL_ALLOWED_HOSTS`. To accept any public website, set `CRAWL_ALLOW_ANY_PUBLIC_HOST=true` and restart. |
| Pages marked `EGRESS_DENIED` / `OFF_HOST_REDIRECT` | The link or redirect went to another host or a private address; the proxy refused it. Approve the host explicitly if it is legitimate. |
| `EMPTY_EXTRACTION` | The page had no readable text after cleaning (e.g. content only in images or behind a login). |
| *Ready with warnings* / partial coverage | Some pages failed, were skipped or hit the page, depth or time limits (shown separately). Inspect the source. To read more pages, delete it and add it again with a higher page limit (≤ 250), or add exclusions. |
| Job stuck, or `ATTEMPTS_EXHAUSTED` after the worker stopped | Leases expire after 60 s and jobs are re-leased; a restarted worker reclaims its own job immediately. After 3 lost attempts the job fails. Check `python scripts/dev.py logs worker`, then **Retry**. |
| `INDEX_PROFILE_MISMATCH` (embedding profile mismatch) | Knowledge was built in the other mode. Click **Refresh/Rebuild** on each source. |
| `PROVIDER_RATE_LIMITED` (429) | OpenAI rate limit. Wait (the reply includes `Retry-After` when OpenAI sends it) and retry; lower the evaluation case count. |
| "Serving version N; latest refresh failed" (stale active version after a failed refresh) | Intentional: a refresh that could not recheck known pages never replaces good knowledge. Inspect the failed attempt's pages and **Retry** when the site is reachable again. |
| The site has the content but the answer says it doesn't (valid content that cannot answer) | Check the trace: was the passage retrieved? Offline (lexical) mode does not match synonyms; live mode adds embeddings. If the passage is not there, check the page's outcome and passages in the inspector. |

## Project layout and docs

```
apps/web/                 React + TypeScript (Vite) UI
services/backend/         FastAPI API, worker, services, providers, Alembic migrations, tests
fixtures/site/            Fictional clinic website (scenarios v1 / v2 / outage)
fixtures/evals/           Evaluation dataset and refresh/deletion scenarios
infra/                    Dockerfiles, nginx config, egress proxy
scripts/                  dev.py task runner, secret/policy checks, recovery check
```

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): services, flows, invariants, security boundary
- [docs/API.md](docs/API.md): HTTP contract and error codes
- [docs/DECISIONS.md](docs/DECISIONS.md): pinned versions, model/profile, crawl security,
  refresh policy, deviations
- [docs/EVALUATION.md](docs/EVALUATION.md): dataset, metrics, results
- [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md): what is done and verified, how,
  and what is not
- [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md): five-minute demo

Crawl4AI is used under its Apache-2.0 license with attribution requirement; see [NOTICE](NOTICE).
