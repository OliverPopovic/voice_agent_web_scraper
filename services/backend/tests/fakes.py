"""Test doubles shared by unit and integration tests (no network, no browser)."""

from __future__ import annotations

from collections.abc import Callable

from app.providers.crawl4ai_fetcher import FetchResult
from app.providers.robots import RobotsPolicy, parse_robots

HOST = "clinic.fixture.test"
BASE = f"http://{HOST}"


def result(
    url: str,
    markdown: str = "",
    *,
    links: tuple[str, ...] | list[str] = (),
    status: int | None = 200,
    final_url: str | None = None,
    title: str | None = None,
    content_type: str | None = "text/html; charset=utf-8",
    canonical: str | None = None,
    headers: dict[str, str] | None = None,
    error: str | None = None,
    error_kind: str | None = None,
    html: str | None = None,
) -> FetchResult:
    return FetchResult(
        requested_url=url,
        final_url=final_url or url,
        status_code=status,
        html=html if html is not None else (f"<html><body>{markdown}</body></html>" if status else ""),
        markdown=markdown,
        title=title,
        links=list(links),
        content_type=content_type,
        response_headers={k.lower(): v for k, v in (headers or {}).items()},
        error=error,
        error_kind=error_kind,
        canonical_href=canonical,
        elapsed_ms=1,
    )


class FakeFetcher:
    """Serves canned results. A value may be a FetchResult or a callable(call_index) -> FetchResult."""

    def __init__(self, pages: dict[str, FetchResult | Callable[[int], FetchResult]]) -> None:
        self.pages = pages
        self.calls: list[str] = []

    async def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        entry = self.pages.get(url)
        if entry is None:
            return result(url, "# Not found", status=404)
        if callable(entry):
            return entry(self.calls.count(url))
        return entry

    async def __aenter__(self) -> "FakeFetcher":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


def allow_all() -> RobotsPolicy:
    return RobotsPolicy(status="allow_all")


def robots(text: str) -> RobotsPolicy:
    return parse_robots(text)


class FakeClock:
    """Deterministic monotonic clock; `sleep` advances time instantly."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class MemorySink:
    def __init__(self) -> None:
        self.rows: dict[int, object] = {}
        self.updated: list[object] = []

    def add(self, record) -> int:
        key = len(self.rows) + 1
        self.rows[key] = record
        return key

    def update_content(self, record) -> None:
        self.updated.append(record)


def clinic_site(saturday: str = "09:00–13:00", whitening_status: int = 200, hours_status: int = 200):
    """A small in-memory version of the fixture clinic used by unit and integration tests."""
    footer = "Emergency line: +00 555 0199 (recorded advice outside opening hours)."
    home_links = [
        f"{BASE}/hours", f"{BASE}/services", f"{BASE}/services/", f"{BASE}/services?utm_source=x",
        f"{BASE}/old-hours", f"{BASE}/prices", f"{BASE}/blog/", f"{BASE}/private/staff",
        f"{BASE}/files/price-list.pdf", f"{BASE}/broken", f"{BASE}/team", f"{BASE}/go/partner",
        "https://example.org/association", "mailto:reception@example.test", f"{BASE}/news?page=1",
    ]
    pages = {
        f"{BASE}/": result(f"{BASE}/", f"# Northbridge Dental\nTwo branches: Central and Riverside.\n{footer}",
                           links=home_links, title="Home"),
        f"{BASE}/hours": (
            result(f"{BASE}/hours", "", status=hours_status, headers={"Retry-After": "1"})
            if hours_status != 200
            else result(
                f"{BASE}/hours",
                "# Opening hours\n## Central branch\n  * Monday–Friday: 08:00–20:00\n"
                f"  * Saturday: {saturday}, by appointment only\n  * Sunday: closed\n"
                f"## Riverside branch\n  * Monday–Friday: 09:00–17:00\n  * Saturday and Sunday: closed\n{footer}",
                title="Opening hours",
            )
        ),
        f"{BASE}/old-hours": result(
            f"{BASE}/old-hours",
            "# Opening hours\nOld link.",
            final_url=f"{BASE}/hours",
            title="Opening hours",
        ),
        f"{BASE}/services": result(
            f"{BASE}/services",
            f"# Services\n  * Cleaning\n  * Teeth whitening\n{footer}",
            links=[f"{BASE}/services/whitening"],
            title="Services",
            canonical="/services",
        ),
        f"{BASE}/services/": result(
            f"{BASE}/services/", f"# Services\n  * Cleaning\n{footer}", title="Services", canonical="/services"
        ),
        f"{BASE}/services/whitening": (
            result(f"{BASE}/services/whitening", "# Gone", status=410)
            if whitening_status == 410
            else result(
                f"{BASE}/services/whitening",
                f"# Teeth whitening\nCentral only, 90 minutes.\n{footer}",
                title="Teeth whitening",
            )
        ),
        f"{BASE}/prices": result(
            f"{BASE}/prices",
            "# Prices\n| Treatment | Price (EUR) |\n| --- | --- |\n| Cleaning | 80 |\n" + footer,
            title="Prices",
        ),
        f"{BASE}/broken": result(f"{BASE}/broken", "# Internal Server Error", status=500),
        f"{BASE}/go/partner": result(
            f"{BASE}/go/partner", "denied", status=407, final_url="http://partner.example.net/offers"
        ),
    }
    for n in range(1, 30):
        pages[f"{BASE}/news?page={n}"] = result(
            f"{BASE}/news?page={n}", f"# News {n}\nArchive notice {n}.", links=[f"{BASE}/news?page={n + 1}"]
        )
    return pages
