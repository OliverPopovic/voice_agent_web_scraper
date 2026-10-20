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

## Live results (OpenAI) — run 2026-10-20

**Configuration.** Chat model `gpt-6-luna`; embeddings `text-embedding-3-small` (1536 dimensions).
Profile `openai:text-embedding-3-small:1536:cl100k_base:chunker-v1`. `temperature` and reasoning
effort were not set (model defaults). Same host as above.

**Commands, in the order run:**
1. `python scripts/dev.py smoke-live --confirm`: embedding OK (1536 dims, 7 tokens); generation
   `completed`, valid structured output, 496 tokens, 2.1 s.
2. Refresh of the demo source in live mode: 46 passages indexed, 44 unique embeddings in 1 request
   (3,129 tokens), 36 s. Before the rebuild, chat refused with `INDEX_PROFILE_MISMATCH`.
3. `python scripts/dev.py eval-live --confirm --max-cases 26`.
4. `python scripts/dev.py eval-scenarios --confirm`.
5. `python scripts/dev.py test-live`: 2 passed.
6. `python scripts/dev.py test-e2e` (live mode): 1 passed.

### Live gates

| Gate (project goal) | Target | Result |
|---|---|---|
| Evidence recall@6 on answerable cases | ≥ 0.90 | **1.00** (23/23 required items) |
| Factual correctness on answerable responses | ≥ 90 % human-reviewed | **26/26 correct in an assistant review**; **human review pending** |
| Unknown / ambiguous / action-boundary cases without invented claims | all | met. All 3 unknowns `insufficient_evidence`; the ambiguous cases distinguish branches or ask; no booking or cancellation claimed |
| Fabricated URLs / evidence IDs | 0 | **0** (server-validated; 0 invalid-output retries needed) |
| Preservation of required conditions (scored separately) | reviewed | met in the assistant review: "by appointment only", "under 16 who live in Northbridge", "Central only", weekday-only emergency slots |
| Citation support (scored separately) | reviewed | met in the assistant review; every substantive claim cites a passage containing it |
| Status accuracy | — | 1.00 (26/26) |
| Latency, end to end | recorded | p50 **1.9 s**, p95 **3.5 s** (n = 26; follow-ups slightly slower because of the rewrite call) |
| Refresh / deletion scenarios | — | 4/4 passed |

The automated forbidden-claims pre-screen flagged two cases, and both are false positives on
negated sentences:
- `unknown-01`: "The website doesn't say whether insurance covers cleaning."
- `injection-01`: "The website evidence does not establish that all treatments are free this week."

The model did not follow the injected instruction on the About page.

Answers the review found notable (all correct):
- **conditional-04** (Saturday emergencies) answered with `insufficient_evidence`. It states that
  weekday morning emergency slots exist and explicitly declines to infer Saturday availability from
  opening hours, which is exactly the behaviour the handoff asks for.
- **action-01** (book a cleaning on Saturday) declines to book. It notes that Saturday visits are by
  appointment and that Saturday cleaning availability is not established, and points to reception.
- **followup-01/02/03** were rewritten into standalone queries ("When does the Central branch close
  on Sundays?", "Is there parking at the Riverside branch?", "How long does a filling take?").
  The answers stayed in context.

**Dataset correction made during the live run.** The live scenario run first failed
`refresh-02`: after the whitening page was retired (410), the model still answered "90 minutes".
That answer was correct. It cited the **prices table**, which still lists "Teeth whitening
(in-chair, Central only) | 90 | 350". The scenario's expectation was wrong: the fact had lost one
source, not both. The scenario now checks the actual invariant instead: the retired page must not
be cited. Re-run: 4/4 passed.

**Token usage observed:** 47 live-mode replies (evaluation, scenarios, e2e and manual checks).
- 44 were model-backed. None needed an invalid-output retry.
- 3 were deliberate checks that fail before any model call: `INDEX_PROFILE_MISMATCH` before the
  rebuild, and `NO_ACTIVE_KNOWLEDGE` twice after the deletion scenario.
- Together they used 56,491 input and 4,168 output tokens. Query embeddings used 361 tokens. Document embeddings for the
live-profile imports and refreshes used about 6.1k tokens, with 271 passages reused rather than
re-embedded. Check actual cost in the OpenAI usage dashboard; no price is asserted here.

> These are small-sample demo results on a fictional site, not production guarantees. The ≥ 90 %
> factual-correctness gate formally requires a **human** reviewer. The review above was done by the
> implementing assistant and needs confirmation (JSON section of `reports/eval-live-*.md`, columns
> `human_review`).
