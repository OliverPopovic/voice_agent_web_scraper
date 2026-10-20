"""Worker crash-recovery check used by `python scripts/dev.py test-recovery`.

Starts a real import of the fixture site, kills the worker container (SIGKILL, like a crash)
while pages are being read, starts it again and verifies that the job is re-leased and
finishes with a published version. Requires the demo stack (`python scripts/dev.py demo`).
"""

from __future__ import annotations

import time

AGENT_PATH = "/agents"
RECOVERY_URL = "http://clinic.fixture.test/?recovery-check=1"
TERMINAL = {"succeeded", "succeeded_with_warnings", "failed", "cancelled"}


def _poll(http_json, path: str, predicate, timeout: float, what: str) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        code, body = http_json(path)
        if code == 200:
            last = body
            if predicate(body):
                return body
        time.sleep(0.5)
    raise SystemExit(f"FAIL: timed out waiting for {what}; last state: {last}")


def run_recovery_check(http_json, run, compose, wait_until_ready) -> None:
    wait_until_ready(timeout=60)
    _, agents = http_json(AGENT_PATH)
    agent_id = agents["items"][0]["id"]

    code, created = http_json(
        f"/agents/{agent_id}/sources",
        method="POST",
        body={"name": "Recovery check", "url": RECOVERY_URL, "scope": "site", "excluded_paths": ["/blog"]},
    )
    if code not in (200, 202):
        raise SystemExit(f"FAIL: could not create source ({code}): {created}")
    source_id, job_id = created["source_id"], created["job_id"]
    if created.get("existing"):
        raise SystemExit("FAIL: a 'Recovery check' source already exists; delete it first.")
    try:
        job = _poll(
            http_json,
            f"/jobs/{job_id}",
            lambda j: j["stage"] == "fetching" and j["counters"]["attempted"] >= 2,
            90,
            "the job to start reading pages",
        )
        print(f"job {job_id} is {job['stage']} (attempted={job['counters']['attempted']}); killing the worker")
        run(compose + ["kill", "worker"])
        _, after_kill = http_json(f"/jobs/{job_id}")
        print(f"after kill: stage={after_kill['stage']} attempts={after_kill['attempts']}")
        run(compose + ["start", "worker"])
        final = _poll(http_json, f"/jobs/{job_id}", lambda j: j["stage"] in TERMINAL, 240, "the job to finish")
        _, source = http_json(f"/sources/{source_id}")
        print(f"final: stage={final['stage']} attempts={final['attempts']} counters={final['counters']}")
        ok = (
            final["stage"] in ("succeeded", "succeeded_with_warnings")
            and final["attempts"] >= 2
            and source.get("active_version") is not None
        )
        if not ok:
            raise SystemExit("FAIL: the job did not recover and publish after the worker restart")
        print(f"PASS: worker restart recovered job {job_id}; active version v{source['active_version']['sequence']}")
    finally:
        http_json(f"/sources/{source_id}", method="DELETE")
