"""Operator commands: python -m app.cli <command>.

Commands
  migrate            apply Alembic migrations
  seed               create the demo agent (idempotent)
  migrate-and-seed   both of the above (used by the compose `migrate` service)
  reset --yes        delete all knowledge, jobs and conversations, then re-seed
  eval --mode offline|live [--max-cases N] [--confirm]
                     run the evaluation dataset through the chat pipeline
  smoke-live --confirm
                     one embedding + one short generation against OpenAI (bounded live check)
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.config import get_settings
from app.db import get_engine, session_scope
from app.logging_setup import configure_logging
from app.seed import seed_demo_agent

logger = logging.getLogger("app.cli")

BACKEND_ROOT = Path(__file__).resolve().parent.parent

DATA_TABLES = [
    "retrieval_traces",
    "messages",
    "conversations",
    "chunk_embeddings",
    "chunks",
    "parent_sections",
    "pages",
    "ingestion_jobs",
    "source_versions",
    "sources",
    "worker_heartbeats",
    "index_profiles",
    "agents",
]


def alembic_config(database_url: str | None = None) -> Config:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    if database_url:
        cfg.attributes["database_url"] = database_url
    return cfg


def migrate(database_url: str | None = None) -> None:
    command.upgrade(alembic_config(database_url), "head")


def seed() -> None:
    with session_scope() as session:
        agent_id = seed_demo_agent(session)
    logger.info("seeded demo agent", extra={"agent_id": str(agent_id)})


def reset() -> None:
    with get_engine().begin() as connection:
        connection.execute(text(f"TRUNCATE {', '.join(DATA_TABLES)} CASCADE"))
    seed()
    logger.info("demo data reset")


def _live_guard(settings, confirm: bool) -> str | None:
    """Live checks need explicit opt-in; a key being present is not authorization."""
    if settings.ai_mode != "openai":
        return "AI_MODE must be 'openai' for live checks."
    if not settings.key_configured:
        return "OPENAI_API_KEY is not configured on the server (see README: Enabling live OpenAI mode)."
    if not settings.live_tests_enabled:
        return "Set LIVE_TESTS_ENABLED=true in .env to allow live checks."
    if not confirm:
        return "Add --confirm to make paid OpenAI calls."
    return None


def evaluate(mode: str, max_cases: int | None, confirm: bool) -> int:
    import json

    from app.evaluation import markdown_report, run_evaluation

    settings = get_settings()
    if mode == "offline" and settings.ai_mode != "mock":
        print("Offline evaluation requires AI_MODE=mock (the server is in live mode).")
        return 2
    if mode == "live":
        problem = _live_guard(settings, confirm)
        if problem:
            print(problem)
            return 2
        if not max_cases:
            print("Live evaluation requires --max-cases to bound cost.")
            return 2
    import os

    state_dir = Path(os.environ.get("FIXTURE_STATE_DIR", "/fixture-state"))
    summary, results = run_evaluation(settings, mode=mode, max_cases=max_cases, state_dir=state_dir)
    print(markdown_report(summary, results))
    print("<!-- json")
    print(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=1, default=str))
    print("-->")
    return 0


def evaluate_scenarios(confirm: bool) -> int:
    import json
    import os

    from app.evaluation import run_scenarios

    settings = get_settings()
    if settings.ai_mode == "openai":
        problem = _live_guard(settings, confirm)
        if problem:
            print(problem)
            return 2
    results = run_scenarios(settings, Path(os.environ.get("FIXTURE_STATE_DIR", "/fixture-state")))
    print(f"# Refresh and deletion scenarios ({settings.ai_mode} mode)\n")
    print("| Scenario | Category | Passed | Checks | Error |")
    print("|---|---|---|---|---|")
    for r in results:
        checks = ", ".join(f"{k}={'ok' if v else 'FAIL'}" for k, v in r["checks"].items())
        print(f"| {r['id']} | {r['category']} | {'yes' if r['passed'] else 'NO'} | {checks} | {r['error'] or '—'} |")
    print("\n<!-- json")
    print(json.dumps(results, ensure_ascii=False, indent=1, default=str))
    print("-->")
    return 0 if all(r["passed"] for r in results) else 1


def smoke_live(confirm: bool) -> int:
    from app.errors import AppError
    from app.providers.openai_client import build_client
    from app.providers.openai_embeddings import OpenAIEmbedder
    from app.providers.openai_generation import OpenAIResponder
    from app.services.citations import parse_model_answer, validate_answer
    from app.services.search import EvidenceItem

    settings = get_settings()
    problem = _live_guard(settings, confirm)
    if problem:
        print(problem)
        return 2
    try:
        client = build_client(settings)
        batch = OpenAIEmbedder(settings, client).embed(["Website knowledge chat live smoke test."])
        print(f"embedding: model={batch.model} dims={len(batch.vectors[0])} tokens={batch.input_tokens} "
              f"request_id={batch.request_id}")
        evidence = [
            EvidenceItem(
                label="S1", source_id="smoke", source_name="Smoke test", version_id="smoke", version_sequence=1,
                version_published_at=None, page_id="smoke", page_title="Opening hours", url="https://example.invalid/",
                parent_section_id="smoke", chunk_ids=[], heading_path=["Opening hours"],
                text="Smoke test > Opening hours\n\nThe office is open Monday to Friday, 09:00–17:00.", excerpt="",
                tokens=20, expanded=False, score=1.0,
            )
        ]
        call = OpenAIResponder(settings, client).answer("When is the office open?", [], evidence)
        print(f"generation: model={call.model} status={call.status} usage={call.usage} "
              f"request_id={call.request_id} latency_ms={call.latency_ms}")
        if call.refusal:
            print("generation was refused")
            return 1
        answer = parse_model_answer(call.output_text)
        outcome = validate_answer(answer, ["S1"], [evidence[0].text])
        print(f"structured output valid={outcome.ok} problem={outcome.problem} status={answer.status}")
        return 0 if outcome.ok else 1
    except AppError as exc:
        print(f"live smoke check failed: {exc.code}: {exc.message}")
        return 1
    except ValueError as exc:
        print(f"live smoke check failed: malformed structured output ({exc})")
        return 1


REPORT_COMMANDS = ("eval", "eval-scenarios", "smoke-live")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    sub.add_parser("seed")
    sub.add_parser("migrate-and-seed")
    reset_parser = sub.add_parser("reset")
    reset_parser.add_argument("--yes", action="store_true", help="confirm deletion of all demo data")
    eval_parser = sub.add_parser("eval")
    eval_parser.add_argument("--mode", choices=["offline", "live"], required=True)
    eval_parser.add_argument("--max-cases", type=int, default=0)
    eval_parser.add_argument("--confirm", action="store_true")
    smoke_parser = sub.add_parser("smoke-live")
    smoke_parser.add_argument("--confirm", action="store_true")
    scenarios_parser = sub.add_parser("eval-scenarios")
    scenarios_parser.add_argument("--confirm", action="store_true", help="required in live mode")

    args = parser.parse_args(argv)
    # Report commands print Markdown/JSON on stdout; keep routine logs out of the report.
    configure_logging("WARNING" if args.command in REPORT_COMMANDS else get_settings().log_level)
    if args.command == "eval":
        return evaluate(args.mode, args.max_cases or None, args.confirm)
    if args.command == "eval-scenarios":
        return evaluate_scenarios(args.confirm)
    if args.command == "smoke-live":
        return smoke_live(args.confirm)
    if args.command == "migrate":
        migrate()
    elif args.command == "seed":
        seed()
    elif args.command == "migrate-and-seed":
        migrate()
        seed()
    elif args.command == "reset":
        if not args.yes:
            print("Refusing to reset without --yes (this deletes all sources and conversations).")
            return 2
        reset()
    return 0


if __name__ == "__main__":
    sys.exit(main())
