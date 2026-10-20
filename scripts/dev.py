#!/usr/bin/env python3
"""Cross-platform task runner (stdlib only). Run `python scripts/dev.py --help`.

Every command is a thin wrapper around `docker compose`; the README lists the raw
equivalents so Docker plus a shell is sufficient.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = ["docker", "compose", "-f", "compose.yaml"]
DEMO = BASE + ["-f", "compose.fixtures.yaml"]
WEB_URL = "http://127.0.0.1:8080"


def run(cmd: list[str], check: bool = True) -> int:
    print("$ " + " ".join(cmd), flush=True)
    result = subprocess.run(cmd, cwd=ROOT)
    if check and result.returncode != 0:
        raise SystemExit(result.returncode)
    return result.returncode


def http_json(path: str, method: str = "GET", body: dict | None = None, timeout: float = 10.0) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"{WEB_URL}/api/v1{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return exc.code, {}


def wait_until_ready(timeout: float = 300.0, need_worker: bool = True) -> dict:
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        try:
            code, status = http_json("/system/status", timeout=5)
            if code == 200 and status.get("database", {}).get("ready"):
                if not need_worker or status.get("worker", {}).get("ready"):
                    print(f"ready: mode={status['mode']} worker={status['worker']['ready']} "
                          f"profile={status.get('index_profile')}")
                    return status
                last_error = "worker not ready yet"
            else:
                last_error = f"status HTTP {code}"
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            last_error = str(exc)
        time.sleep(2)
    raise SystemExit(f"stack did not become ready within {timeout:.0f}s ({last_error})")


def cmd_up(args: argparse.Namespace) -> None:
    run(BASE + ["up", "-d", "--build", "--remove-orphans"])
    wait_until_ready()
    print(f"Normal mode is up: {WEB_URL}  (API docs: {WEB_URL}/api/v1/docs)")


def cmd_demo(args: argparse.Namespace) -> None:
    run(DEMO + ["up", "-d", "--build", "--remove-orphans"])
    status = wait_until_ready()
    label = "Offline demo" if status.get("mode") == "mock" else "Demo (live OpenAI mode)"
    print(f"{label} is up: {WEB_URL}  (API docs: {WEB_URL}/api/v1/docs)")
    print("Add the fixture site in Knowledge Sources: http://clinic.fixture.test/  (exclude /blog)")


def cmd_down(args: argparse.Namespace) -> None:
    run(DEMO + ["down", "--remove-orphans"])
    print("Stopped. Data is kept in the 'pgdata' volume.")


def cmd_reset(args: argparse.Namespace) -> None:
    if not args.yes:
        raise SystemExit("Refusing to delete all demo data without --yes.")
    run(DEMO + ["down", "-v", "--remove-orphans"])
    print("All containers and volumes removed. Run `python scripts/dev.py demo` to start fresh.")


def cmd_migrate(args: argparse.Namespace) -> None:
    run(BASE + ["run", "--rm", "migrate", "python", "-m", "app.cli", "migrate"])


def cmd_seed(args: argparse.Namespace) -> None:
    run(BASE + ["run", "--rm", "migrate", "python", "-m", "app.cli", "seed"])


def cmd_logs(args: argparse.Namespace) -> None:
    run(DEMO + ["logs", "--tail", "200"] + (["-f"] if args.follow else []) + args.services, check=False)


def cmd_status(args: argparse.Namespace) -> None:
    code, status = http_json("/system/status")
    print(json.dumps(status, indent=2))
    if code != 200:
        raise SystemExit(1)


def cmd_test_backend(args: argparse.Namespace) -> None:
    compose = DEMO + ["--profile", "test"]
    run(compose + ["build", "test"])
    extra = args.pytest_args or []
    command = ["pytest", "-q", "-m", "not live and not e2e"] + extra
    run(compose + ["run", "--rm", "test"] + command)


def cmd_test_web(args: argparse.Namespace) -> None:
    # --no-cache-filter: always re-run typecheck + tests instead of reusing a cached passing layer.
    run(["docker", "build", "-f", "infra/web.Dockerfile", "--target", "test", "--no-cache-filter", "test",
         "--progress", "plain", "."])


def cmd_test(args: argparse.Namespace) -> None:
    run([sys.executable, "scripts/check_secrets.py"])
    run([sys.executable, "scripts/check_policy.py"])
    cmd_test_backend(args)
    cmd_test_web(args)


def cmd_test_e2e(args: argparse.Namespace) -> None:
    wait_until_ready(timeout=30)
    # The e2e service reuses the backend test image.
    run(DEMO + ["--profile", "test", "build", "test"])
    run(DEMO + ["--profile", "e2e", "run", "--rm", "e2e"] + (args.pytest_args or []))


def cmd_test_live(args: argparse.Namespace) -> None:
    run(DEMO + ["--profile", "test", "build", "test"])
    run(DEMO + ["--profile", "live", "run", "--rm", "live-test"])


def cmd_test_recovery(args: argparse.Namespace) -> None:
    from recovery_check import run_recovery_check  # noqa: PLC0415 (local helper module)

    run_recovery_check(http_json, run, DEMO, wait_until_ready)


def cmd_fixture_scenario(args: argparse.Namespace) -> None:
    run(DEMO + ["exec", "-T", "fixture-site", "python", "/fixture/server.py", "--state-dir", "/state",
                "--set-scenario", args.scenario])


def run_to_report(cmd: list[str], name: str) -> None:
    """Run a command, echo its output and save it under reports/ (gitignored)."""
    print("$ " + " ".join(cmd), flush=True)
    result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr[-4000:] if result.returncode else "")
    reports = ROOT / "reports"
    reports.mkdir(exist_ok=True)
    path = reports / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    path.write_text(result.stdout, encoding="utf-8")
    print(f"report saved to {path.relative_to(ROOT)}")
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def cmd_eval(args: argparse.Namespace) -> None:
    wait_until_ready(timeout=60)
    command = ["python", "-m", "app.cli", "eval", "--mode", "offline"]
    if args.max_cases:
        command += ["--max-cases", str(args.max_cases)]
    run_to_report(DEMO + ["exec", "-T", "api"] + command, "eval-offline")


def cmd_eval_scenarios(args: argparse.Namespace) -> None:
    wait_until_ready(timeout=60)
    command = ["python", "-m", "app.cli", "eval-scenarios"] + (["--confirm"] if args.confirm else [])
    run_to_report(DEMO + ["exec", "-T", "api"] + command, "eval-scenarios")


def cmd_eval_live(args: argparse.Namespace) -> None:
    wait_until_ready(timeout=60)
    command = ["python", "-m", "app.cli", "eval", "--mode", "live", "--max-cases", str(args.max_cases)]
    if args.confirm:
        command.append("--confirm")
    run_to_report(DEMO + ["exec", "-T", "api"] + command, "eval-live")


def cmd_smoke_live(args: argparse.Namespace) -> None:
    command = ["python", "-m", "app.cli", "smoke-live"] + (["--confirm"] if args.confirm else [])
    run(BASE + ["exec", "-T", "api"] + command)


def cmd_check_secrets(args: argparse.Namespace) -> None:
    run([sys.executable, "scripts/check_secrets.py"])


def main(argv: list[str] | None = None) -> int:
    if shutil.which("docker") is None:
        print("docker was not found on PATH. Install and start Docker Desktop first.", file=sys.stderr)
        return 1
    sys.path.insert(0, str(Path(__file__).resolve().parent))

    parser = argparse.ArgumentParser(prog="dev.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("up", help="build and start in normal mode (no fixture site)").set_defaults(func=cmd_up)
    sub.add_parser("demo", help="build and start with the fixture site (offline demo)").set_defaults(func=cmd_demo)
    sub.add_parser("down", help="stop all containers; data is kept").set_defaults(func=cmd_down)
    p = sub.add_parser("reset", help="stop and DELETE all demo data (volumes)")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_reset)
    sub.add_parser("migrate", help="apply database migrations").set_defaults(func=cmd_migrate)
    sub.add_parser("seed", help="create the demo agent (idempotent)").set_defaults(func=cmd_seed)
    p = sub.add_parser("logs", help="show service logs")
    p.add_argument("services", nargs="*")
    p.add_argument("-f", "--follow", action="store_true")
    p.set_defaults(func=cmd_logs)
    sub.add_parser("status", help="print /api/v1/system/status").set_defaults(func=cmd_status)

    for name, func, help_text in [
        ("test", cmd_test, "backend + frontend tests + secret scan"),
        ("test-backend", cmd_test_backend, "backend unit, PostgreSQL and crawler tests (container)"),
        ("test-e2e", cmd_test_e2e, "browser end-to-end tests against the running demo"),
    ]:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("pytest_args", nargs=argparse.REMAINDER)
        p.set_defaults(func=func)
    sub.add_parser("test-web", help="frontend typecheck + unit tests (container)").set_defaults(func=cmd_test_web)
    sub.add_parser("test-live", help="opt-in live OpenAI checks (paid; needs LIVE_TESTS_ENABLED=true)").set_defaults(
        func=cmd_test_live)
    sub.add_parser("test-recovery", help="restart the worker mid-job and verify recovery").set_defaults(
        func=cmd_test_recovery)

    p = sub.add_parser("fixture-scenario", help="switch the fixture website content")
    p.add_argument("scenario", choices=["v1", "v2", "outage"])
    p.set_defaults(func=cmd_fixture_scenario)

    p = sub.add_parser("eval", help="offline evaluation (mock mode; not evidence of model quality)")
    p.add_argument("--max-cases", type=int, default=0)
    p.set_defaults(func=cmd_eval)
    p = sub.add_parser("eval-scenarios", help="refresh/deletion scenarios on the evaluation agent (demo stack)")
    p.add_argument("--confirm", action="store_true", help="required in live mode (makes paid calls)")
    p.set_defaults(func=cmd_eval_scenarios)
    p = sub.add_parser("eval-live", help="live evaluation (requires AI_MODE=openai, LIVE_TESTS_ENABLED=true)")
    p.add_argument("--max-cases", type=int, required=True)
    p.add_argument("--confirm", action="store_true")
    p.set_defaults(func=cmd_eval_live)
    p = sub.add_parser("smoke-live", help="one embedding + one short generation (requires live flags)")
    p.add_argument("--confirm", action="store_true")
    p.set_defaults(func=cmd_smoke_live)
    sub.add_parser("check-secrets", help="scan tracked files for credentials").set_defaults(func=cmd_check_secrets)

    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
