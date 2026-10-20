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
