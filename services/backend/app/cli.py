"""Operator commands: python -m app.cli <command>.

Commands
  migrate            apply Alembic migrations
  seed               create the demo agent (idempotent)
  migrate-and-seed   both of the above (used by the compose `migrate` service)
  reset --yes        delete all knowledge, jobs and conversations, then re-seed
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


def main(argv: list[str] | None = None) -> int:
    configure_logging(get_settings().log_level)
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    sub.add_parser("seed")
    sub.add_parser("migrate-and-seed")
    reset_parser = sub.add_parser("reset")
    reset_parser.add_argument("--yes", action="store_true", help="confirm deletion of all demo data")

    args = parser.parse_args(argv)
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
