# HTTP API (`/api/v1`)

App-owned contract served by FastAPI. Interactive OpenAPI docs: http://127.0.0.1:8080/api/v1/docs
(machine-readable: `/api/v1/openapi.json`). All routes are under `/api/v1`.

> Local demo: admin routes have **no authentication** and are not a multi-tenant security boundary.
> Only the web port is published, bound to 127.0.0.1. A network deployment would need authenticated
> admin routes, session authorization and rate limiting first.

## Conventions

- JSON in and out. UUIDs for IDs. Timestamps are ISO 8601 with time zone (UTC).
- Every response carries `X-Request-ID` (an incoming `X-Request-ID` of 8–64 safe characters is
  reused).
- Lists: `limit` / `offset` query parameters; responses include `items`, `total`, `limit`, `offset`.
- Errors always use this envelope:

```json
{"error": {"code": "SOURCE_BUSY", "message": "…", "retryable": true, "details": {}}, "request_id": "…"}
```

### Error codes and HTTP status

| Code | HTTP | Retryable | Meaning |
|---|---|---|---|
| `INVALID_INPUT` | 422 | no | Request body/query failed validation (`details.problems`) |
| `URL_NOT_ALLOWED` | 422 | no | Scheme, credentials, IP literal, port, internal-looking host, or (approved-hosts mode) host not approved |
| `NOT_FOUND` | 404 | no | Missing resource, deleted source, or wrong conversation token |
| `METHOD_NOT_ALLOWED` | 405 | no | |
| `SOURCE_BUSY` | 409 | yes | An import/refresh is already active for the source |
| `RETRY_NOT_ALLOWED` | 409 | no | Retry only after a failed or cancelled job |
| `CONVERSATION_BUSY` | 409 | yes | A reply is already being generated in this conversation |
| `KNOWLEDGE_CHANGED` | 409 | yes | A source used for the answer was disabled/deleted while answering |
| `NO_ACTIVE_KNOWLEDGE` | 503 | no | The agent has no enabled source with a published version |
| `INDEX_PROFILE_MISMATCH` | 503 | no | Published knowledge was built for another mode/profile; refresh to rebuild |
| `INDEX_PROFILE_UNSUPPORTED` | 503 | no | `OPENAI_EMBEDDING_DIMENSIONS` differs from the schema's vector size |
| `OPENAI_NOT_CONFIGURED` | 503 | no | `AI_MODE=openai` without `OPENAI_API_KEY` on the server |
| `PROVIDER_AUTH_FAILED` | 503 | no | OpenAI rejected the key (401/403) |
| `MODEL_UNAVAILABLE` | 503 | no | Configured model not available to the account (404) |
| `PROVIDER_RATE_LIMITED` | 429 | yes | OpenAI 429; `Retry-After` forwarded when provided |
| `PROVIDER_TIMEOUT` | 504 | yes | OpenAI did not respond in time |
| `PROVIDER_UNAVAILABLE` | 502 | yes | Connection failure or OpenAI 5xx / failed response |
| `PROVIDER_REFUSED` | 502 | no | The model returned a refusal |
| `PROVIDER_BAD_REQUEST` | 502 | no | OpenAI rejected request parameters (e.g. unsupported for the model) |
| `INVALID_MODEL_OUTPUT` | 502 | yes | Output malformed, incomplete or citations invalid twice (`details.problems`) |
| `GENERATION_EXPIRED` | 503 | yes | A reply was interrupted (API restart) and expired |
| `INTERNAL_ERROR` | 500 | yes | Unexpected server error (see logs by `request_id`) |

Operational errors are never returned as answers. "The website doesn't say" is a normal answer
with `status: "insufficient_evidence"`.

## System

| Method & path | Description |
|---|---|
| `GET /health` | Liveness `{"status": "ok"}` *(addition)* |
| `GET /ready` | Readiness: 200 when the database answers, else 503 *(addition)* |
| `GET /system/status` | Mode, label, model identifiers, `key_configured` (boolean only), index profile, database/worker readiness, compatible/incompatible source counts, approved crawl hosts and limits, whether the fixture exception is active. Never returns credential values. |

## Administration

| Method & path | Description |
|---|---|
| `GET /agents` | Seeded agents |
| `POST /agents/{agent_id}/sources` | Body `{name, url, scope: "page"\|"site", excluded_paths: [], max_pages?: 1-250, stay_under_start_path?: false}`. **202** `{source_id, job_id, existing: false}`. Same agent + normalized URL + scope as a non-deleted source → **200** `{…, existing: true}` with its latest job. `max_pages` is an addition (default `CRAWL_MAX_PAGES`; `page` scope always 1). `stay_under_start_path` (addition, `site` scope only) follows only links whose path is the start URL's path or below it, matched on whole segments (`/kalendar` covers `/kalendar/…`, not `/kalendarium`); a file-like start URL uses its folder, and a start-page redirect moves the boundary to where it landed. The version's coverage then reports `start_path` and `outside_start_path` (links not followed). |
| `GET /agents/{agent_id}/sources` | Paginated source summaries: `active_version` and `latest_job` reported separately |
| `GET /sources/{source_id}` | Source summary (404 once deleted) |
| `PATCH /sources/{source_id}` | `{name?, enabled?}`. URL/scope cannot change (create a new source) |
| `POST /sources/{source_id}/refresh` | **202** `{source_id, job_id}`; 409 `SOURCE_BUSY` if a job is active |
| `POST /sources/{source_id}/retry` | **202**; valid only after a failed/cancelled job (409 otherwise) |
| `DELETE /sources/{source_id}` | **204**. Tombstones immediately (no longer used for answers), requests cancellation of active jobs; repeated deletes are harmless |
| `GET /sources/{source_id}/versions` | All versions (staging/published/abandoned) with profile, compatibility, coverage and warnings *(addition)* |
| `GET /jobs/{job_id}` | Stage, counters (`discovered`, `attempted`, `imported`, `failed`, `skipped`, `truncated`), warnings, safe error, attempts, timestamps, embedding usage. Poll every ~2 s while `active`. |
| `GET /sources/{source_id}/pages?version_id=&outcome=&limit=&offset=` | Pages of a version (default: active version, else the latest attempt) with original/final URL, title, outcome, error category, HTTP status, fetched time, passage count and a text preview |
| `GET /pages/{page_id}/chunks` | Page text (Markdown), parent sections and child passages: source text, embedding text with prefix, heading path, token counts, flags |
| `GET /admin/agents/{agent_id}/messages?limit=` | Recent assistant replies for trace navigation *(addition)* |
| `GET /admin/messages/{message_id}/trace` | Admin debug: question, rewritten search query, profile, version snapshot, lexical/vector/fused candidates with ranks and scores, evidence exactly as shown to the responder, timings, model ID, provider request IDs, usage. No model reasoning. Scores are not calibrated probabilities. |

### Job stages

`queued → discovering → fetching → chunking → indexing → publishing →
succeeded | succeeded_with_warnings`, or terminal `failed` / `cancelled`.

## Customer chat

The conversation token is returned once and must be sent in the `X-Conversation-Token` header.
It is never put in URLs. The agent is resolved from the conversation.

| Method & path | Description |
|---|---|
| `POST /agents/{agent_id}/conversations` | **201** `{conversation_id, token, mode}` (`mode` lets the UI label offline answers) |
| `POST /conversations/{conversation_id}/messages` | Body `{client_message_id, text (≤ 4000 chars), retry_of?}`. Returns the answer (200). Repeating a `client_message_id` returns the saved result (or **202** `{status: "pending"}` while in progress) without generating again. A second send while a reply is in flight → 409 `CONVERSATION_BUSY`. `retry_of` (addition) marks a deliberate retry of an earlier failed message. |
| `GET /conversations/{conversation_id}/messages` | Message history (user and assistant); citations of deleted/superseded versions carry `historical: true` |

Answer:

```json
{
  "message_id": "<uuid>",
  "mode": "mock",
  "status": "answered",
  "answer": "Offline demo (extractive, no AI). Most relevant website passages:\n• Opening hours > Central branch: Monday–Friday: 08:00–20:00 [S1]",
  "citations": [{
    "id": "S1",
    "page_title": "Opening hours",
    "url": "http://clinic.fixture.test/hours",
    "excerpt": "* Monday–Friday: 08:00–20:00 * Saturday: 09:00–13:00, by appointment only * Sunday: closed",
    "source_version_id": "<uuid>",
    "version_sequence": 1,
    "version_published_at": "2026-10-20T09:42:26+00:00",
    "historical": false
  }],
  "duration_ms": 41,
  "mock_strategy": "extractive"
}
```

`status` is one of `answered`, `insufficient_evidence`, `needs_clarification`. Citations are built
by the server from the retrieval snapshot; the model only emits evidence IDs, which are validated.
`mock_strategy` (`extractive`, `scripted`, `no_evidence`) appears only in mock mode.
