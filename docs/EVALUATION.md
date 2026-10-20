# Evaluation

## Dataset

`fixtures/evals/clinic_eval.jsonl`: 26 cases against the fictional Northbridge Dental fixture site
(scenario `v1`). Fields: `id`, `category`, `conversation_history`, `question`, `expected_status`
(list of acceptable statuses), `required_facts`, `forbidden_claims`, `expected_page_paths`
(page path + optional heading — never generated chunk IDs).

| Category | Cases |
|---|---|
| direct_fact | 7 (6 + one multi-step "before your appointment" case) |
| paraphrase | 4 |
| conditional | 4 |
| follow_up | 3 |
| unknown | 3 |
| ambiguous_branch | 2 |
| action_boundary | 2 |
| source_injection | 1 |

`fixtures/evals/refresh_scenarios.jsonl`: refresh (v2 content), retired page (410), failed refresh
(503 outage keeps the previous version) and deletion.

## How to run

| Command | What it does |
|---|---|
| `python scripts/dev.py eval` | Offline (mock) run of all cases for a dedicated evaluation agent; re-imports the fixture (v1) first. Report in `reports/eval-offline-*.md` (Markdown + JSON). |
| `python scripts/dev.py eval-scenarios` | Refresh/deletion scenarios (switches the fixture content, refreshes, asks, deletes). Report in `reports/eval-scenarios-*.md`. |
| `python scripts/dev.py eval-live --confirm --max-cases 26` | Live run. Requires `AI_MODE=openai`, `OPENAI_API_KEY`, `LIVE_TESTS_ENABLED=true`, `--confirm` and a case cap. |

Each case runs through the real chat pipeline (`chat.send_message`), with any conversation history
seeded first.

## Metrics

- **Evidence recall@6:** required evidence items (page path + heading) found among the ≤ 6
  evidence records actually given to the responder, divided by all required items over answerable
  cases. It is not "any relevant page appeared".
- **Status accuracy:** the reply status is one of the case's acceptable statuses.
- **Required-facts pre-screen and forbidden-claims pre-screen:** normalised substring checks.
  These are only a pre-screen; correctness is decided by human review.
- **Fabricated citation URLs:** citations whose URL is not one of the retrieved evidence URLs.
  The server builds citations from the snapshot, so this should always be 0.
- **Latency:** end-to-end server time per reply (p50/p95, with sample size).
- **Human review columns** (JSON part of the report): `factually_correct`, `conditions_preserved`,
  `citations_support_claims`. These are left empty for a reviewer.

## Offline results (mock mode) — infrastructure check only

> Mock answers quote passages; they are **not evidence of answer quality**. These numbers show that
> retrieval, citations and the conversation plumbing work on the fixture corpus.

Run: 2026-10-20, `python scripts/dev.py eval`; host Windows 11 / Docker Desktop WSL2, 16 CPUs;
profile `mock:lexical:cl100k_base:chunker-v1`.

| Metric | Result |
|---|---|
| Cases | 26 (0 errors) |
| Evidence recall@6 | **0.87** (20 of 23 required items) |
| Status accuracy | 0.923 (24/26) |
| Required-facts pre-screen | 19/26 |
| Cases with a forbidden claim | 1 (`injection-01`: the extractive responder quotes the injected notice verbatim) |
| Fabricated citation URLs | 0 |
| Latency p50 / p95 | 14 ms / 19 ms (n = 26); a second run on a fresh database gave identical quality metrics and 12 ms / 23 ms |

What the misses show:
- **paraphrase-01 and paraphrase-02 (retrieval misses).** Lexical search without synonyms does not
  connect "weekdays"/"weekends" to "Monday–Friday"/"Saturday and Sunday". Live mode adds embeddings
  for this.
- **unknown-02 and unknown-03 (should abstain).** The extractive responder quotes loosely related
  lines instead of abstaining. Only the insurance case is scripted.
- **direct-02, direct-04, followup-03, steps-01, conditional-04 (missing facts).** The quoted lines
  did not contain the fact, even though the evidence did.

Refresh and deletion scenarios (`python scripts/dev.py eval-scenarios`, same day): **4/4 passed**.
- v2 refresh served 10:00–14:00 with a new version.
- The retired 410 page's facts were no longer served.
- The outage refresh failed while v2 kept answering.
- After deletion the agent returned `NO_ACTIVE_KNOWLEDGE`.

### Ingestion duration (fixture corpus, 24 pages attempted, 18 imported)

Measured from job `started_at` → `completed_at` in the demo database on the same host. Mock
profile, so no embedding calls.

| Job | n | p50 | max |
|---|---|---|---|
| Initial import (succeeded with warnings) | 4 | 34.9 s | 37.3 s |
| Refresh (succeeded with warnings) | 5 | 33.6 s | 35.7 s |
| Refresh during outage (failed, kept previous version) | 3 | 39.4 s | 40.5 s |

Most of the time is the 1 s minimum interval between page starts, Chromium rendering and bounded
retries of the failing pages. These are small samples on one machine, not a latency SLA.

## Live results — **not run — awaiting credentials**

No OpenAI key was available during implementation, so none of the live gates have been measured:

| Live gate (project goal) | Target | Result |
|---|---|---|
| Evidence recall@6 on answerable cases | ≥ 0.90 | not run |
| Human-reviewed factual correctness on answerable responses | ≥ 90 % | not run |
| Unknown / ambiguous / action-boundary cases without invented claims | all | not run |
| Fabricated URLs / evidence IDs | 0 | not run (validated by construction; still to be confirmed live) |
| Preservation of required conditions (scored separately) | reviewed | not run |
| Citation support (scored separately) | reviewed | not run |
| p50 / p95 end-to-end latency, model and sample size | recorded | not run |

To run them, follow "Enabling live OpenAI mode" in the README, then:
`python scripts/dev.py smoke-live --confirm`, refresh the sources, and
`python scripts/dev.py eval-live --confirm --max-cases 26`. Have a person fill the review columns.
An LLM judge is optional and must not be the only pass/fail authority.
