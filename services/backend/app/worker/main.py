"""Ingestion worker: leases jobs from PostgreSQL and runs them.

Run with `python -m app.worker.main`. One process; browser lifecycle is owned
here (one Crawl4AI browser per job).
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import threading
from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert

from app.config import get_settings
from app.db import session_scope
from app.logging_setup import configure_logging
from app.models import WorkerHeartbeat

logger = logging.getLogger("app.worker")

# Variables the browser subprocess must never inherit. Settings are loaded first,
# then these are removed from the process environment before Playwright starts.
SCRUBBED_ENV_VARS = ("OPENAI_API_KEY", "DATABASE_URL")


def scrub_secret_environment() -> None:
    for name in SCRUBBED_ENV_VARS:
        os.environ.pop(name, None)


def worker_id() -> str:
    return socket.gethostname()


def record_heartbeat(worker: str, job_id=None) -> None:
    now = datetime.now(UTC)
    with session_scope() as session:
        session.execute(
            insert(WorkerHeartbeat)
            .values(worker_id=worker, last_seen_at=now, current_job_id=job_id)
            .on_conflict_do_update(
                index_elements=["worker_id"],
                set_={"last_seen_at": now, "current_job_id": job_id},
            )
        )


class HeartbeatThread(threading.Thread):
    """Keeps the worker heartbeat (and, from milestone 1, job leases) fresh."""

    def __init__(self, worker: str, interval: float) -> None:
        super().__init__(daemon=True, name="heartbeat")
        self.worker = worker
        self.interval = interval
        self.current_job_id = None
        self._stop_event = threading.Event()

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                record_heartbeat(self.worker, self.current_job_id)
            except Exception:
                logger.exception("heartbeat failed", extra={"worker_id": self.worker})
            self._stop_event.wait(self.interval)

    def stop(self) -> None:
        self._stop_event.set()


async def run_worker(stop: asyncio.Event) -> None:
    settings = get_settings()
    worker = worker_id()
    heartbeat = HeartbeatThread(worker, settings.worker_heartbeat_seconds)
    heartbeat.start()
    logger.info("worker started", extra={"worker_id": worker, "mode": settings.ai_mode})
    try:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_seconds)
            except TimeoutError:
                pass
    finally:
        heartbeat.stop()
        logger.info("worker stopped", extra={"worker_id": worker})


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    # Prime the DB engine while DATABASE_URL is still present, then scrub secrets.
    from app.db import get_engine

    get_engine()
    scrub_secret_environment()

    stop = asyncio.Event()

    async def runner() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:  # pragma: no cover - Windows dev hosts
                pass
        await run_worker(stop)

    asyncio.run(runner())


if __name__ == "__main__":
    main()
