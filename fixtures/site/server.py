"""Deterministic fixture website for a fictional dental clinic ("Northbridge Dental").

Stdlib only. Two modes:
  site (default)  serves the clinic pages; the active scenario (v1 | v2 | outage)
                  is read from <state-dir>/scenario on every request.
  --canary        answers every request with 200 and appends the request line to
                  <state-dir>/canary_hits.log. Used to prove that private
                  destinations are unreachable from the crawler.

The site is fictional. Facts, phone numbers and addresses are invented.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
PAGES = HERE / "pages"
SCENARIOS = ("v1", "v2", "outage")

# path -> page definition. "template" is a file in pages/; "title" is the <title>.
ROUTES: dict[str, dict] = {
    "/": {"template": "home.html", "title": "Northbridge Dental — Home"},
    "/hours": {"template": "hours.html", "title": "Opening hours"},
    "/branches/central": {"template": "branch_central.html", "title": "Central branch"},
    "/branches/riverside": {"template": "branch_riverside.html", "title": "Riverside branch"},
    "/services": {"template": "services.html", "title": "Services", "canonical": "/services"},
    # Same content under a trailing-slash URL; the canonical tag points at /services.
    "/services/": {"template": "services.html", "title": "Services", "canonical": "/services"},
    "/services/cleaning": {"template": "service_cleaning.html", "title": "Cleaning"},
    "/services/whitening": {"template": "service_whitening.html", "title": "Teeth whitening"},
    "/prices": {"template": "prices.html", "title": "Prices"},
    "/booking": {"template": "booking.html", "title": "How to book"},
    "/booking/request": {"template": "booking_request.html", "title": "Appointment request"},
    "/faq": {"template": "faq.html", "title": "Frequently asked questions"},
    "/policies/privacy": {"template": "privacy.html", "title": "Privacy policy"},
    "/about": {"template": "about.html", "title": "About us"},
    "/blog/": {"template": "blog_index.html", "title": "Blog"},
    "/blog/new-website": {"template": "blog_post.html", "title": "Welcome to our new website"},
    "/private/staff": {"template": "private_staff.html", "title": "Staff rota"},
}

REDIRECTS = {
    "/old-hours": (301, "/hours"),
    "/go/partner": (302, "http://partner.example.net/offers"),
    "/go/status": (302, "http://$canary_host/status"),
}

ROBOTS_TXT = "User-agent: *\nDisallow: /private/\n"

# Minimal valid-looking PDF body; the crawler must classify it as unsupported.
PDF_BYTES = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def read_scenario(state_dir: Path) -> str:
    try:
        value = (state_dir / "scenario").read_text(encoding="utf-8").strip()
    except OSError:
        return "v1"
    return value if value in SCENARIOS else "v1"


def scenario_values(scenario: str, canary_host: str) -> dict[str, str]:
    central_saturday = "10:00–14:00" if scenario == "v2" else "09:00–13:00"
    return {
        "central_saturday": central_saturday,
        "canary_host": canary_host,
        "scenario": scenario,
    }


def render_page(path: str, scenario: str, canary_host: str) -> str:
    route = ROUTES[path]
    values = scenario_values(scenario, canary_host)
    body = Template((PAGES / route["template"]).read_text(encoding="utf-8")).safe_substitute(values)
    layout = Template((PAGES / "_layout.html").read_text(encoding="utf-8"))
    canonical = route.get("canonical")
    head_extra = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    return layout.safe_substitute(title=route["title"], content=body, head_extra=head_extra, **values)


class SiteHandler(BaseHTTPRequestHandler):
    server_version = "NorthbridgeFixture/1.0"
    sys_version = ""

    @property
    def state_dir(self) -> Path:
        return self.server.state_dir  # type: ignore[attr-defined]

    @property
    def canary_host(self) -> str:
        return self.server.canary_host  # type: ignore[attr-defined]

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        sys.stdout.write("fixture %s\n" % (format % args))

    def _send(self, status: int, body: bytes, content_type: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _html(self, status: int, html: str, headers: dict[str, str] | None = None) -> None:
        self._send(status, html.encode("utf-8"), "text/html; charset=utf-8", headers)

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        path = parts.path or "/"
        scenario = read_scenario(self.state_dir)

        if path == "/robots.txt":
            self._send(200, ROBOTS_TXT.encode(), "text/plain; charset=utf-8")
            return
        if path == "/files/price-list.pdf":
            self._send(200, PDF_BYTES, "application/pdf")
            return
        if path == "/broken":
            self._html(500, "<html><body><h1>Internal Server Error</h1></body></html>")
            return
        if path in REDIRECTS:
            status, location = REDIRECTS[path]
            location = Template(location).safe_substitute(canary_host=self.canary_host)
            self._send(status, b"", "text/html", {"Location": location})
            return
        if path == "/news":
            self._news(parse_qs(parts.query))
            return
        if path == "/hours" and scenario == "outage":
            self._html(
                503,
                "<html><body><h1>Service temporarily unavailable</h1></body></html>",
                {"Retry-After": "1"},
            )
            return
        if path == "/services/whitening" and scenario == "v2":
            self._html(410, "<html><body><h1>Gone</h1><p>This service is no longer offered.</p></body></html>")
            return
        if path in ROUTES:
            self._html(200, render_page(path, scenario, self.canary_host))
            return
        self._html(404, "<html><body><h1>Not found</h1></body></html>")

    def _news(self, query: dict[str, list[str]]) -> None:
        """A query-parameter trap: every page links to the next one, forever."""
        try:
            page = max(1, int(query.get("page", ["1"])[0]))
        except ValueError:
            page = 1
        html = (
            "<html><head><title>News archive</title></head><body><main>"
            f"<h1>News archive page {page}</h1>"
            f"<p>Archived notice number {page}. Nothing new here.</p>"
            f'<a href="/news?page={page + 1}">Older news</a> '
            f'<a href="/news?page={page}&amp;sort=asc">Sort ascending</a>'
            "</main></body></html>"
        )
        self._html(200, html)


class CanaryHandler(BaseHTTPRequestHandler):
    server_version = "Canary/1.0"
    sys_version = ""

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        sys.stdout.write("canary %s\n" % (format % args))

    def _record(self) -> None:
        state_dir: Path = self.server.state_dir  # type: ignore[attr-defined]
        record = {"ts": time.time(), "method": self.command, "path": self.path, "host": self.headers.get("Host")}
        with (state_dir / "canary_hits.log").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")

    def _respond(self) -> None:
        self._record()
        body = b"canary"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = _respond
    do_HEAD = _respond
    do_POST = _respond


def set_scenario(state_dir: Path, scenario: str) -> None:
    if scenario not in SCENARIOS:
        raise SystemExit(f"unknown scenario {scenario!r}; expected one of {SCENARIOS}")
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "scenario").write_text(scenario, encoding="utf-8")
    print(f"fixture scenario set to {scenario}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=80)
    parser.add_argument("--state-dir", default=os.environ.get("FIXTURE_STATE_DIR", "/state"))
    parser.add_argument("--canary", action="store_true")
    parser.add_argument("--canary-host", default=os.environ.get("CANARY_HOST", "10.250.37.20"))
    parser.add_argument("--set-scenario", choices=SCENARIOS)
    parser.add_argument("--reset-canary", action="store_true", help="truncate the canary hit log and exit")
    args = parser.parse_args(argv)

    # State files are shared with test runners that use a different UID.
    os.umask(0)
    state_dir = Path(args.state_dir)
    if args.set_scenario:
        set_scenario(state_dir, args.set_scenario)
        return 0
    if args.reset_canary:
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "canary_hits.log").write_text("", encoding="utf-8")
        return 0

    state_dir.mkdir(parents=True, exist_ok=True)
    handler = CanaryHandler if args.canary else SiteHandler
    server = ThreadingHTTPServer((args.host, args.port), handler)
    server.state_dir = state_dir  # type: ignore[attr-defined]
    server.canary_host = args.canary_host  # type: ignore[attr-defined]
    mode = "canary" if args.canary else "site"
    print(f"fixture {mode} listening on {args.host}:{args.port}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
