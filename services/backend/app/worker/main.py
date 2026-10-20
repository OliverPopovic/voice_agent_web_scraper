"""Ingestion worker: leases jobs from PostgreSQL and runs them.

Run with `python -m app.worker.main`. One process; browser lifecycle is owned here (one
Crawl4AI browser per job). A heartbeat thread keeps the worker row and the current job's
lease fresh and relays cancellation (deleted source / cancel request) to the crawler.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import threading
import uuid
from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert

from app.config import Settings, get_settings
from app.db import session_scope
from app.logging_setup import configure_logging
from app.models import WorkerHeartbeat
from app.services import jobs as job_service
from app.worker.runner import JobSignals, execute_job

logger = logging.getLogger("app.worker")

# Variables the browser subprocess must never inherit. Settings are loaded first,
# then these are removed from the process environment before Playwright starts.
SCRUBBED_ENV_VARS = ("OPENAI_API_KEY", "DATABASE_URL")


def scrub_secret_environment() -> None:
    for name in SCRUBBED_ENV_VARS:
        os.environ.pop(name, None)


def worker_id() -> str:
    return socket.gethostname()


def record_heartbeat(worker: str, job_id: uuid.UUID | None = None) -> None:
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
    """Refreshes the worker heartbeat and, while a job runs, its lease."""

    def __init__(self, worker: str, settings: Settings) -> None:
        super().__init__(daemon=True, name="heartbeat")
        self.worker = worker
        self.settings = settings
        self._lock = threading.Lock()
        self._job_id: uuid.UUID | None = None
        self._signals: JobSignals | None = None
        self._stop_event = threading.Event()
        self._wake = threading.Event()

    def track(self, job_id: uuid.UUID | None, signals: JobSignals | None) -> None:
        with self._lock:
            self._job_id = job_id
            self._signals = signals
        self._wake.set()

    def beat_once(self) -> None:
        with self._lock:
            job_id, signals = self._job_id, self._signals
        record_heartbeat(self.worker, job_id)
        if job_id is not None and signals is not None:
            result = job_service.heartbeat(job_id, self.worker, self.settings.worker_lease_seconds)
            if not result.lease_held:
                signals.lease_lost.set()
            elif result.cancel_requested:
                signals.cancel.set()

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.beat_once()
            except Exception:
                logger.exception("heartbeat failed", extra={"worker_id": self.worker})
            self._wake.wait(self.settings.worker_heartbeat_seconds)
            self._wake.clear()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()


async def run_worker(stop: asyncio.Event, settings: Settings) -> None:
    worker = worker_id()
    heartbeat = HeartbeatThread(worker, settings)
    heartbeat.start()
    logger.info("worker started", extra={"worker_id": worker, "mode": settings.ai_mode})
    try:
        while not stop.is_set():
            exhausted = await asyncio.to_thread(job_service.fail_exhausted_jobs)
            if exhausted:
                logger.warning("jobs failed after exhausting attempts", extra={"count": exhausted})
            job_id = await asyncio.to_thread(job_service.lease_next_job, worker, settings.worker_lease_seconds)
            if job_id is None:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_seconds)
                except TimeoutError:
                    pass
                continue
            signals = JobSignals()
            heartbeat.track(job_id, signals)
            try:
                await execute_job(job_id, worker, settings, signals)
            finally:
                heartbeat.track(None, None)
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
        await run_worker(stop, settings)

    asyncio.run(runner())


if __name__ == "__main__":
    main()
