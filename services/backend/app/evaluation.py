"""Evaluation runner (`python -m app.cli eval`).

Runs the dataset in fixtures/evals/clinic_eval.jsonl through the real chat pipeline
(`chat.send_message`) for a dedicated evaluation agent whose only source is the fixture site.

Automated scores are a pre-screen, not the pass/fail authority:
- evidence recall@6 over required evidence items (page path + optional heading),
- expected status, required facts present, forbidden claims absent (normalised substring checks),
- citation provenance (server-validated) and fabricated URL count,
- latency p50/p95 with sample size.
Factual correctness and preservation of conditions need human review (columns are emitted).
Offline (mock) results validate infrastructure only; they are not evidence of model quality.
"""

from __future__ import annotations

import json
import os
import platform
import re
import statistics
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select

from app.config import Settings
from app.db import session_scope
from app.errors import AppError
from app.models import Agent, IngestionJob, Message, RetrievalTrace, Source
from app.services import chat as chat_service
from app.services import jobs as job_service
from app.services import sources as source_service
from app.services.profiles import current_profile_spec

EVAL_AGENT_ID = uuid.UUID("00000000-0000-4000-8000-000000000003")
EVAL_SOURCE_URL = "http://clinic.fixture.test/"
_HERE = Path(__file__).resolve()
# In the image the dataset lives at /fixtures/evals; in a source checkout it is <repo>/fixtures/evals.
DATASET_DIRS = [Path("/fixtures/evals")] + (
    [_HERE.parents[3] / "fixtures" / "evals"] if len(_HERE.parents) > 3 else []
)


def dataset_path(name: str = "clinic_eval.jsonl") -> Path:
    for directory in DATASET_DIRS:
        if (directory / name).exists():
            return directory / name
    raise FileNotFoundError(f"evaluation dataset {name} not found in {DATASET_DIRS}")


def load_cases(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def normalise(text: str) -> str:
    text = text.casefold().replace("–", "-").replace("—", "-").replace("’", "'")
    return re.sub(r"\s+", " ", text)


def ensure_eval_source(settings: Settings, timeout_seconds: int = 600) -> uuid.UUID:
    """Create/refresh the evaluation agent's fixture source until it has a compatible active version."""
    profile_key = current_profile_spec(settings).key
    with session_scope() as session:
        if session.get(Agent, EVAL_AGENT_ID) is None:
            session.add(Agent(id=EVAL_AGENT_ID, name="Evaluation agent"))
    with session_scope() as session:
        source = session.scalars(
            select(Source).where(Source.agent_id == EVAL_AGENT_ID, Source.deleted_at.is_(None))
        ).first()
        if source is None:
            created = source_service.create_source(
                session, settings, EVAL_AGENT_ID, name="Northbridge Dental", url=EVAL_SOURCE_URL,
                scope="site", excluded_paths=["/blog"], max_pages=None,
            )
            source_id = created.source.id
        else:
            source_id = source.id
            summary = source_service.source_summary(session, source, settings)
            active = summary["active_version"]
            busy = summary["latest_job"] and summary["latest_job"]["active"]
            if not busy and (active is None or active["index_profile"] != profile_key):
                source_service.refresh_source(session, settings, source_id)
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        with session_scope() as session:
            source = session.get(Source, source_id)
            summary = source_service.source_summary(session, source, settings)
            job = job_service.latest_job(session, source_id)
            active = summary["active_version"]
            if active and active["index_profile"] == profile_key and not (job and job.stage not in (
                "succeeded", "succeeded_with_warnings", "failed", "cancelled")):
                return source_id
            if job and job.stage in ("failed", "cancelled") and not active:
                raise RuntimeError(f"evaluation import failed: {job.error_code} {job.error_summary}")
        time.sleep(2)
    raise RuntimeError("timed out waiting for the evaluation source to be indexed (is the worker running?)")


def _seed_history(conversation_id: uuid.UUID, history: list[dict[str, str]]) -> None:
    start = datetime.now(UTC) - timedelta(minutes=5)
    with session_scope() as session:
        for index, turn in enumerate(history):
            created = start + timedelta(seconds=index)
            if turn["role"] == "user":
                session.add(Message(conversation_id=conversation_id, role="user", text=turn["text"],
                                    status="completed", client_message_id=f"history-{index}", created_at=created))
            else:
                session.add(Message(conversation_id=conversation_id, role="assistant", text=turn["text"],
                                    status="completed", created_at=created,
                                    response_json={"result": {"answer": turn["text"], "citations": []}}))


def _evidence_hits(expected: list[dict[str, str]], evidence: list[dict[str, Any]]) -> list[bool]:
    hits = []
    for item in expected:
        found = False
        for record in evidence[:6]:
            if urlsplit(record["url"]).path.rstrip("/") != item["path"].rstrip("/"):
                continue
            heading = item.get("heading")
            if heading is None or normalise(heading) in normalise(record.get("text", "")):
                found = True
                break
        hits.append(found)
    return hits


def run_case(case: dict[str, Any], settings: Settings) -> dict[str, Any]:
    with session_scope() as session:
        created = chat_service.create_conversation(session, EVAL_AGENT_ID, settings)
    conversation_id = uuid.UUID(created["conversation_id"])
    _seed_history(conversation_id, case.get("conversation_history", []))
    started = time.perf_counter()
    record: dict[str, Any] = {"id": case["id"], "category": case["category"], "question": case["question"]}
    try:
        outcome = chat_service.send_message(
            conversation_id, created["token"], f"eval-{case['id']}-{uuid.uuid4().hex[:8]}", case["question"], settings
        )
        body = outcome.body
        record.update(status=body["status"], answer=body["answer"], citations=body["citations"],
                      duration_ms=body["duration_ms"], error=None)
        message_id = uuid.UUID(body["message_id"])
    except AppError as exc:
        record.update(status=None, answer=None, citations=[], duration_ms=int((time.perf_counter() - started) * 1000),
                      error=exc.code)
        message_id = None
    evidence: list[dict[str, Any]] = []
    search_query = None
    if message_id:
        with session_scope() as session:
            trace = session.scalars(
                select(RetrievalTrace).where(RetrievalTrace.assistant_message_id == message_id)
            ).first()
            if trace:
                evidence = trace.evidence
                search_query = trace.search_query
    expected = case.get("expected_page_paths", [])
    hits = _evidence_hits(expected, evidence)
    answer = normalise(record.get("answer") or "")
    record.update(
        search_query=search_query,
        evidence_urls=[e["url"] for e in evidence],
        required_evidence=len(expected),
        evidence_hits=sum(hits),
        status_ok=record["status"] in case.get("expected_status", []),
        facts_missing=[f for f in case.get("required_facts", []) if normalise(f) not in answer],
        forbidden_found=[f for f in case.get("forbidden_claims", []) if normalise(f) in answer],
        fabricated_urls=[
            c["url"] for c in record["citations"] if not any(c["url"] == e["url"] for e in evidence)
        ],
        human_review={"factually_correct": None, "conditions_preserved": None, "citations_support_claims": None},
    )
    return record


def percentile(values: list[int], q: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[index]


def summarise(results: list[dict[str, Any]], settings: Settings, mode: str) -> dict[str, Any]:
    answerable = [r for r in results if r["required_evidence"] > 0]
    required = sum(r["required_evidence"] for r in answerable)
    hits = sum(r["evidence_hits"] for r in answerable)
    by_category: dict[str, dict[str, int]] = {}
    for r in results:
        cat = by_category.setdefault(r["category"], {"cases": 0, "status_ok": 0, "facts_ok": 0, "forbidden_found": 0})
        cat["cases"] += 1
        cat["status_ok"] += int(r["status_ok"])
        cat["facts_ok"] += int(not r["facts_missing"] and r["error"] is None)
        cat["forbidden_found"] += int(bool(r["forbidden_found"]))
    latencies = [r["duration_ms"] for r in results if r["duration_ms"] is not None and r["error"] is None]
    return {
        "mode": mode,
        "model": settings.openai_chat_model if mode == "live" else "mock (extractive/scripted)",
        "embedding_model": settings.openai_embedding_model if mode == "live" else None,
        "profile": current_profile_spec(settings).key,
        "generated_at": datetime.now(UTC).isoformat(),
        "host": {"platform": platform.platform(), "cpus": os.cpu_count(), "python": platform.python_version()},
        "cases": len(results),
        "errors": sum(1 for r in results if r["error"]),
        "evidence_recall_at_6": round(hits / required, 3) if required else None,
        "evidence_items_required": required,
        "status_accuracy": round(sum(r["status_ok"] for r in results) / len(results), 3) if results else None,
        "required_facts_prescreen_pass": sum(1 for r in results if not r["facts_missing"] and r["error"] is None),
        "forbidden_claims_found": sum(1 for r in results if r["forbidden_found"]),
        "fabricated_urls": sum(len(r["fabricated_urls"]) for r in results),
        "latency_ms": {"p50": percentile(latencies, 0.5), "p95": percentile(latencies, 0.95), "n": len(latencies)},
        "by_category": by_category,
        "disclaimer": (
            "Offline mock results validate infrastructure (retrieval, citations, plumbing) only and are not "
            "evidence of answer quality." if mode == "offline" else
            "Small-sample live results are demo evidence, not production guarantees; human review is required."
        ),
    }


def markdown_report(summary: dict[str, Any], results: list[dict[str, Any]]) -> str:
    lines = [
        f"# Evaluation report — {summary['mode']} mode",
        "",
        f"- Generated: {summary['generated_at']}",
        f"- Model: {summary['model']}; profile `{summary['profile']}`",
        f"- Host: {summary['host']['platform']}, {summary['host']['cpus']} CPUs",
        f"- Cases: {summary['cases']} (errors: {summary['errors']})",
        f"- Evidence recall@6: {summary['evidence_recall_at_6']} over {summary['evidence_items_required']} required items",
        f"- Status accuracy: {summary['status_accuracy']}",
        f"- Required-facts pre-screen passed: {summary['required_facts_prescreen_pass']}/{summary['cases']}",
        f"- Cases with forbidden claims: {summary['forbidden_claims_found']}",
        f"- Fabricated citation URLs: {summary['fabricated_urls']}",
        f"- Latency p50/p95: {summary['latency_ms']['p50']} / {summary['latency_ms']['p95']} ms (n={summary['latency_ms']['n']})",
        "",
        f"> {summary['disclaimer']}",
        "",
        "| Case | Category | Status (ok?) | Evidence hits | Missing facts | Forbidden found | ms |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        status = r["error"] or r["status"]
        lines.append(
            f"| {r['id']} | {r['category']} | {status} ({'yes' if r['status_ok'] else 'no'}) | "
            f"{r['evidence_hits']}/{r['required_evidence']} | {', '.join(r['facts_missing']) or '—'} | "
            f"{', '.join(r['forbidden_found']) or '—'} | {r['duration_ms']} |"
        )
    return "\n".join(lines) + "\n"


def _wait_for_job(job_id: uuid.UUID, timeout_seconds: int = 600) -> IngestionJob:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        with session_scope() as session:
            job = session.get(IngestionJob, job_id)
            if job.stage in ("succeeded", "succeeded_with_warnings", "failed", "cancelled"):
                return job
        time.sleep(2)
    raise RuntimeError(f"timed out waiting for job {job_id}")


def _ask(question: str, settings: Settings) -> tuple[dict[str, Any] | None, str | None]:
    with session_scope() as session:
        created = chat_service.create_conversation(session, EVAL_AGENT_ID, settings)
    try:
        outcome = chat_service.send_message(
            uuid.UUID(created["conversation_id"]), created["token"], f"scenario-{uuid.uuid4().hex[:12]}", question, settings
        )
        return outcome.body, None
    except AppError as exc:
        return None, exc.code


def run_scenarios(settings: Settings, state_dir: Path) -> list[dict[str, Any]]:
    """Refresh/deletion scenarios (fixtures/evals/refresh_scenarios.jsonl) on the evaluation agent."""
    if not state_dir.exists():
        raise RuntimeError(f"fixture state directory {state_dir} is not mounted (demo/test overlay only)")
    scenarios = load_cases(dataset_path("refresh_scenarios.jsonl"))
    (state_dir / "scenario").write_text("v1", encoding="utf-8")
    source_id = ensure_eval_source(settings)
    results = []
    try:
        for scenario in scenarios:
            (state_dir / "scenario").write_text(scenario["fixture_scenario"], encoding="utf-8")
            record: dict[str, Any] = {"id": scenario["id"], "category": scenario["category"], "checks": {}}
            with session_scope() as session:
                version_before = session.get(Source, source_id).active_version_id
            if scenario["action"] == "refresh":
                with session_scope() as session:
                    job = source_service.refresh_source(session, settings, source_id)
                finished = _wait_for_job(job.id)
                record["job"] = {"stage": finished.stage, "error_code": finished.error_code}
                record["checks"]["job_outcome"] = finished.stage == scenario["expect_job"] or (
                    scenario["expect_job"].startswith("succeeded") and finished.stage.startswith("succeeded")
                )
            elif scenario["action"] == "delete":
                with session_scope() as session:
                    source_service.delete_source(session, source_id)
            with session_scope() as session:
                source = session.get(Source, source_id)
                version_after = source.active_version_id if source.deleted_at is None else None
            if "expect_new_version" in scenario:
                record["checks"]["version_changed_as_expected"] = (version_after != version_before) == scenario[
                    "expect_new_version"
                ]
            body, error = _ask(scenario["question"], settings)
            answer = normalise((body or {}).get("answer") or "")
            record["answer"] = (body or {}).get("answer")
            record["citations"] = [
                {"url": c["url"], "version_sequence": c.get("version_sequence")} for c in (body or {}).get("citations", [])
            ]
            record["error"] = error
            if scenario.get("forbidden_citation_paths"):
                cited_paths = {urlsplit(c["url"]).path.rstrip("/") for c in record["citations"]}
                retired = {path.rstrip("/") for path in scenario["forbidden_citation_paths"]}
                record["checks"]["retired_page_not_cited"] = not cited_paths & retired
            if "expect_error" in scenario:
                record["checks"]["expected_error"] = error == scenario["expect_error"]
            else:
                record["checks"]["answered_without_error"] = error is None
            if scenario.get("required_facts"):
                record["checks"]["required_facts"] = all(normalise(f) in answer for f in scenario["required_facts"])
            if scenario.get("forbidden_claims"):
                record["checks"]["no_forbidden_claims"] = not any(
                    normalise(f) in answer for f in scenario["forbidden_claims"]
                )
            if body and "expected_status" in scenario:
                record["checks"]["status"] = body["status"] in scenario["expected_status"]
            record["passed"] = all(record["checks"].values())
            results.append(record)
    finally:
        (state_dir / "scenario").write_text("v1", encoding="utf-8")
    return results


def run_evaluation(
    settings: Settings, *, mode: str, max_cases: int | None, state_dir: Path | None = None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    cases = load_cases(dataset_path())
    if max_cases:
        cases = cases[:max_cases]
    source_id = ensure_eval_source(settings)
    # The dataset's truth data is fixture scenario v1: re-import it so earlier scenario runs never leak in.
    if state_dir is not None and state_dir.exists():
        (state_dir / "scenario").write_text("v1", encoding="utf-8")
    with session_scope() as session:
        job = source_service.refresh_source(session, settings, source_id)
    finished = _wait_for_job(job.id)
    if not finished.stage.startswith("succeeded"):
        raise RuntimeError(f"evaluation refresh failed: {finished.error_code} {finished.error_summary}")
    results = [run_case(case, settings) for case in cases]
    return summarise(results, settings, mode), results
