# Decisions

This file records architecture decisions and deviations from the handoff
(`website-knowledge-mvp-handoff.md`). Versions were checked against PyPI, npm, Docker Hub and
the projects' own documentation and source on 2026-10-19/20; the exact resolved versions are
pinned in `services/backend/uv.lock` and `apps/web/package-lock.json`.

## D1. Stack and pinned versions

| Area | Choice |
|---|---|
| Backend runtime | Python 3.12 (`python:3.12.15-slim-bookworm`). Crawl4AI 0.9.5 declares 3.10–3.13; the host's Python 3.14 is not used for the backend. |
| API | FastAPI 0.148.0, Uvicorn 0.54.0, Pydantic 2.14.1, pydantic-settings 2.16.0 |
| Persistence | PostgreSQL 18 + pgvector 0.8.7 (`pgvector/pgvector:0.8.7-pg18-bookworm`), SQLAlchemy 2.1.5, Alembic 1.20.0, psycopg 3.3.6, pgvector-python 0.5.1 |
| Crawling | Crawl4AI 0.9.5 (exact pin), Playwright 1.64.0 Chromium |
| OpenAI | `openai` 3.35.1 (uses the `httpx2` transport), tiktoken 0.14.0 |
| Frontend | React 19.3.1, React Router 8.5.0, TanStack Query 5.104.5, Vite 8.3.4, TypeScript 7.0.2, react-markdown 10.1.0 + rehype-sanitize 6.0.0 + remark-gfm 4.0.1, Vitest 5.0.5 |
| Images | `node:24.22.0-bookworm-slim` (build), `nginx:1.30.6-alpine` (serve), `debian:bookworm-20261005-slim` (egress proxy) |
| Egress proxy | Stripe Smokescreen v0.1.0, downloaded from the GitHub release and verified against its SHA256SUMS |

`uv lock` resolved Crawl4AI 0.9.5 and openai 3.35.1 together without conflicts. Crawl4AI pulls in
`unclecode-litellm` (its fork of litellm); it is imported lazily and only by LLM extraction
strategies, which this project never uses. `LITELLM_LOCAL_MODEL_COST_MAP=True` prevents any
import-time network fetch.

## D2. Default chat model: `gpt-6-luna` (deviation)

The handoff names `gpt-4.1-mini` as the configurable baseline. OpenAI announced its deprecation on
2026-10-14 with API shutdown on 2027-01-14, so the default in `.env.example` is `gpt-6-luna`
(OpenAI's current recommended small model; supports Structured Outputs). The model stays fully
configurable (`OPENAI_CHAT_MODEL`). `temperature` and reasoning effort are sent only when
`OPENAI_TEMPERATURE` / `OPENAI_REASONING_EFFORT` are set, because reasoning models reject or
ignore sampling parameters. Availability on the user's account must be verified at activation;
nothing is switched silently.

## D3. Embedding profile and tokenizer

- Live profile: `openai:text-embedding-3-small:1536:cl100k_base:chunker-v1`.
- Offline profile: `mock:lexical:cl100k_base:chunker-v1` — lexical only; **no vectors are ever
  stored in mock mode**.
- Token counts use tiktoken `cl100k_base` (the tokenizer of `text-embedding-3-small`) in both modes,
  so chunk boundaries are identical across profiles. The encoding file is cached in the image
  (`TIKTOKEN_CACHE_DIR=/opt/tiktoken`) so containers never download it at runtime.
- The `chunk_embeddings.embedding` column is `vector(1536)`. Changing dimensions requires a
  migration and a rebuild; the app refuses other values with `INDEX_PROFILE_UNSUPPORTED`.
- A job records the profile at creation; versions record it; retrieval only uses active versions
  whose profile equals the current one. Switching modes requires refreshing each source.

## D4. Crawl security (connection-time egress control)

- The worker container is attached only to two `internal: true` networks: `backend` (database)
  and `crawl` (egress proxy). It has no route to the internet or the fixture network. Chromium is
  launched with `--proxy-server` pointing at the proxy and `--proxy-bypass-list=<-loopback>` so
  even loopback goes through the proxy.
- Smokescreen resolves DNS itself, refuses private, loopback, link-local, CGNAT and metadata
  ranges, and connects to the address it checked — this is what defeats DNS rebinding. Its
  hostname ACL (`default` rule, `enforce`) allows only `CRAWL_ALLOWED_HOSTS`,
  `CRAWL_SUBRESOURCE_ALLOWED_HOSTS` and `api.openai.com` (worker embeddings in live mode). With
  `CRAWL_ALLOW_ANY_PUBLIC_HOST=true` the ACL is `open`; the IP rules still apply (see D15).
- Requests without a client certificate get the default ACL rule (`allow_missing_role: true`).
- Denials are HTTP 407 with an `X-Smokescreen-Error` header; the crawler classifies them as
  `blocked` and never retries them.
- Normal mode (`compose.yaml`) has **no** private-address exception. The demo/test overlay
  (`compose.fixtures.yaml`) adds exactly one: the fixture site's `IP:80` (`allow_addresses`).
  `scripts/check_policy.py` fails if the base compose file gains such an exception.
- Application-level URL checks (scheme, credentials, IP literals, ports, exact approved host) and a
  Playwright route hook (aborts non-HTTP schemes, off-host navigations, images/media/fonts) are
  defense in depth only; they are not presented as SSRF protection.
- The worker removes `OPENAI_API_KEY` and `DATABASE_URL` from its process environment after
  loading settings and before any browser starts, so Chromium does not inherit them. Residual
  risk: they remain readable in `/proc/1/environ` of the container's init process; a stricter
  setup would run the browser in its own container.
- Crawl4AI adds `--disable-blink-features=AutomationControlled` to Chromium by default. The crawler
  does not use stealth, `magic`, `simulate_user` or `override_navigator`; it identifies itself with
  an honest user agent (`WebsiteKnowledgeDemoBot/0.1`), honours robots.txt and rate limits, and
  never logs in or solves challenges.

## D5. Own BFS frontier instead of Crawl4AI's deep-crawl strategy

Crawl4AI's `BFSDeepCrawlStrategy` cannot plug in our canonicalisation, per-host rate limiting,
query-variant caps or refresh rechecks, rejects dot-less hostnames and skips filters at depth 0.
The worker keeps its own frontier and calls `AsyncWebCrawler.arun` once per URL, so every
navigation passes the same scope checks. Crawl4AI still does all fetching, rendering and
HTML→Markdown conversion (`DefaultMarkdownGenerator`, no pruning filter, no LLM extraction).

## D6. Extraction and boilerplate

Removed: `script`, `style`, `noscript`, `nav` elements, consent popups, and known cookie banner
sentences.

Crawl4AI's `remove_overlay_elements` is deliberately **off**. It deletes fixed-position elements,
and on combis.hr, a real site using a GSAP smooth-scroll wrapper, it removed the whole page: 0 links
and 11 characters of text instead of 30 links and 7.2k characters. Header and footer are kept because they often hold short facts (addresses,
hours, emergency numbers). Lines repeated verbatim on more than half of a version's pages are
removed from every page except the seed page, so site-wide facts survive exactly once.
Empty extraction is a failure (`empty`), never a usable page.

## D7. Partial refresh policy

- Initial import publishes iff the seed page imported and at least one usable page exists.
- Refresh rechecks every page of the active version (within the cap) plus new discoveries.
  If any previously active page fails transiently or cannot be rechecked, publication fails and
  the prior version keeps serving, with a coverage warning. Confirmed 404/410 pages are retired.
  New-page failures are warnings only.
- Published versions are immutable; activation is one transaction that swaps
  `sources.active_version_id`.

## D8. Table parsing and chunking

Tables arrive as GFM pipe tables from Crawl4AI's Markdown. A table that fits the chunk budget stays
whole; larger tables are split into row groups that repeat the header row and any footnote lines
directly after the table. A single row that cannot fit even with the header is kept on its own and
flagged `table_row_oversize` rather than silently dropping columns.

## D9. Lexical retrieval

PostgreSQL full-text search with the `simple` configuration (no stemming, Unicode and diacritics
preserved). Queries are an OR of the distinct query lexemes after removing a small English
stopword list (documented demo tuning), ranked with `ts_rank_cd`. This is not BM25.

## D10. API and HTTP status mapping

App-owned contract under `/api/v1`, error envelope `{error: {code, message, retryable}, request_id}`.
Additions beyond the handoff's route list are documented in `docs/API.md` (`/health`, `/ready`,
source versions, admin message list for trace navigation, `max_pages` on source creation,
`retry_of` on message send).

## D12. Offline responders and follow-ups

- The mock mode's general responder is **extractive**:
  - It quotes up to three evidence lines that share the most terms with the question. Terms of the
    latest message weigh double; terms from the rewritten follow-up query add context.
  - It skips heading lines and prefixes each quote with its section (e.g. `Opening hours > Central
    branch:`).
  - It abstains when no line overlaps. Every answer starts with "Offline demo (extractive, no AI)".
- **Fixture-only scripted replies** are kept in a separate function and enabled only by
  `MOCK_SCRIPTED_FIXTURES=true`, which the fixture overlay sets. They cover insurance (unknown),
  booking (action boundary) and weekend hours without a branch (clarification). They are labelled
  "scripted" in the text, the response (`mock_strategy`) and the trace.
- Mock follow-up rule: if a message is short (≤ 3 words), starts with "and/what about/…", or contains
  a referential word, the search query is the previous user message plus the new one. Live mode
  instead makes one structured rewrite call under the same condition.
- Because the `simple` text configuration does not stem, the search query also contains singular
  forms of plural words ("Sundays" → "Sunday"). This is English demo tuning, applied on the query
  side only.
- Mock results are **not** evidence of answer quality (see EVALUATION.md).

## D13. Evaluation

- The evaluation runs every case through `chat.send_message`, the same code path as the API, for a
  dedicated evaluation agent. It re-imports fixture scenario v1 first, so earlier refresh scenarios
  cannot leak in.
- Automated scores are a pre-screen. Recall counts required evidence items (page path + heading)
  among the ≤ 6 evidence records actually given to the responder.
- Human review decides factual correctness, preservation of conditions and citation support.
- Live runs need `AI_MODE=openai`, a configured key, `LIVE_TESTS_ENABLED=true`, `--confirm` and
  `--max-cases`. A key being present is not authorization.

## D14. Separate admin and customer experiences

`/chat` has its own layout without admin navigation, system status or traces. It learns the AI mode
from the conversation it creates, which is all it needs to show the offline label. The admin area
links to the chat. Neither is protected by authentication in this local demo.

## D15. Any-public-website mode and 250-page limit (deviation, requested 2026-10-20)

The handoff required an operator-approved exact-hostname allowlist and a 50-page hard limit. At the
user's request:

- **New opt-in setting `CRAWL_ALLOW_ANY_PUBLIC_HOST=true`** (default `false`).
  - The API accepts any public hostname, but still rejects IP literals, non-default ports,
    credentials, `localhost`, single-label names and `.local`/`.internal`-style names.
  - The egress proxy's hostname ACL switches from `enforce` to `open`.
  - The connection-time SSRF protection is **unchanged**: Smokescreen's IP rules are independent of
    the hostname ACL. It still refuses private, loopback, link-local, CGNAT and metadata addresses
    after its own DNS resolution, and the worker still has no other route out.
    `tests/crawler/test_egress.py` proves this in open mode, including the rebind case.
    Internal service names the proxy cannot resolve fail with a proxy-generated 502 and are
    classified as blocked.
  - Each crawl still stays on its source's host. In this mode only, a start-page redirect between
    `example.org` and `www.example.org` is followed (`SEED_HOST_REDIRECT` warning). robots.txt is
    fetched following same-site redirects.
- **Hard page limit raised from 50 to 250 per source.**
  - The default for new sources stays 30.
  - The job time limit default rose from 10 to 30 minutes (hard cap 60). At ≥ 1 s between page
    starts and 2 concurrent loads, 250 pages need several minutes.
  - In live mode a 250-page source means proportionally more embedding tokens. Embeddings are still
    batched (64) and reused for unchanged passages.

Residual risk: in open mode the crawler can be pointed at any public site, so whoever can reach the
admin UI can make the server fetch arbitrary public URLs. That is acceptable only because the demo
is bound to `127.0.0.1` without network exposure.

## D11. Tooling

`make` is not installed on the target Windows host, so `scripts/dev.py` (Python stdlib only) is the
task runner. Each command maps to plain `docker compose` invocations listed in the README.
End-to-end browser tests use Playwright for Python in the backend test image (Chromium is already
installed there), instead of a separate Node Playwright image.
