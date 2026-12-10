"""`crawl_source`: bounded, deterministic breadth-first crawl of one approved host.

The frontier is processed level by level. Within a level up to `concurrency` pages are
fetched at once (with a minimum interval between page starts), but results are handled in
the level's order, so the set of pages crawled under a cap does not depend on timing.

Every navigation passes the same scope rules; the egress proxy enforces the network
boundary independently.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlsplit

from app.providers.crawl4ai_fetcher import FetchResult
from app.providers.robots import RobotsPolicy
from app.services.extraction import content_hash, extract_page, meaningful_text, remove_repeated_lines
from app.services.urls import CrawlScope, UrlRejected, normalize_url, start_path_prefix

FAILED_OUTCOMES = {"not_found", "transient_failed", "http_error", "empty", "oversize"}
SKIPPED_OUTCOMES = {"skipped", "blocked"}
MAX_TRUNCATED_RECORDS = 200
MAX_RETRY_AFTER_SECONDS = 30.0


class Fetcher(Protocol):
    async def fetch(self, url: str) -> FetchResult: ...


class CrawlStopped(Exception):
    """Raised when the job was cancelled, the source deleted, or the lease lost."""


@dataclass
class PageRecord:
    canonical_url: str
    original_url: str
    depth: int
    outcome: str
    final_url: str | None = None
    title: str | None = None
    headings: list[dict[str, Any]] = field(default_factory=list)
    markdown: str | None = None
    content_hash: str | None = None
    http_status: int | None = None
    fetched_at: datetime | None = None
    error_code: str | None = None
    error_detail: str | None = None
    flags: list[str] = field(default_factory=list)
    page_id: Any = None


class PageSink(Protocol):
    def add(self, record: PageRecord) -> Any: ...

    def update_content(self, record: PageRecord) -> None: ...


@dataclass
class CrawlConfig:
    seed_url: str
    hostname: str
    scope: str
    excluded_paths: list[str]
    max_pages: int
    max_depth: int
    concurrency: int
    min_interval_seconds: float
    max_attempts: int
    job_timeout_seconds: float
    max_html_bytes: int
    max_text_chars: int
    query_variant_cap: int
    robots_token: str
    recheck: list[tuple[str, int]] = field(default_factory=list)  # (canonical_url, depth) of active pages
    # When the start page redirects between "example.org" and "www.example.org", crawl the final
    # host instead of failing. Only enabled together with CRAWL_ALLOW_ANY_PUBLIC_HOST.
    allow_www_sibling_redirect: bool = False
    # Only follow links under the start URL's path (site scope). Follows a start-page redirect.
    stay_under_start_path: bool = False


@dataclass
class CrawlSummary:
    seed_url: str
    records: list[PageRecord]
    counters: dict[str, int]
    coverage: dict[str, Any]
    warnings: list[dict[str, Any]]

    @property
    def seed_record(self) -> PageRecord | None:
        for record in self.records:
            if record.depth == 0 and record.original_url == self.seed_url:
                return record
        return None

    def imported(self) -> list[PageRecord]:
        return [record for record in self.records if record.outcome == "imported"]


@dataclass
class FetchVerdict:
    outcome: str  # candidate | not_found | transient_failed | http_error | blocked | skipped | oversize
    error_code: str | None = None
    detail: str | None = None
    retryable: bool = False
    retry_after: float | None = None
    final_url: str | None = None


def _retry_after(headers: dict[str, str]) -> float | None:
    value = headers.get("retry-after")
    if not value:
        return None
    try:
        return min(MAX_RETRY_AFTER_SECONDS, max(0.0, float(value)))
    except ValueError:
        return None


def classify_fetch(result: FetchResult, scope: CrawlScope, max_html_bytes: int) -> FetchVerdict:
    """Map a raw fetch to a page outcome. Status codes win over Crawl4AI's own block heuristics."""
    status = result.status_code
    if status == 407 or result.egress_denied:
        return FetchVerdict("blocked", "EGRESS_DENIED", "The egress proxy refused this destination.")

    final_url = None
    if result.final_url:
        try:
            final_url = normalize_url(result.final_url)
        except UrlRejected:
            return FetchVerdict("blocked", "OFF_HOST_REDIRECT", "Redirected to an unsupported URL.")
        if not scope.same_origin(final_url):
            host = urlsplit(final_url).hostname or "?"
            return FetchVerdict(
                "blocked", "OFF_HOST_REDIRECT", f"Redirected to another host ({host}); not followed."
            )

    if status in (404, 410):
        return FetchVerdict("not_found", f"HTTP_{status}", final_url=final_url)
    if status == 429 or (status is not None and 500 <= status <= 599):
        return FetchVerdict(
            "transient_failed",
            f"HTTP_{status}",
            retryable=True,
            retry_after=_retry_after(result.response_headers),
            final_url=final_url,
        )
    if status is None:
        if result.error_kind == "egress_denied":
            return FetchVerdict("blocked", "EGRESS_DENIED", (result.error or "")[:300])
        code = {"timeout": "TIMEOUT", "network": "NETWORK_ERROR"}.get(result.error_kind or "", "FETCH_ERROR")
        return FetchVerdict("transient_failed", code, (result.error or "")[:300], retryable=True)
    if 400 <= status < 500:
        return FetchVerdict("http_error", f"HTTP_{status}", final_url=final_url)
    if 300 <= status < 400:
        return FetchVerdict("http_error", f"HTTP_{status}", "Redirect without a usable target.", final_url=final_url)

    content_type = (result.content_type or "").lower()
    if content_type and "html" not in content_type and "xml" not in content_type:
        return FetchVerdict("skipped", "UNSUPPORTED_TYPE", content_type[:100], final_url=final_url)
    if len(result.html.encode("utf-8", errors="ignore")) > max_html_bytes:
        return FetchVerdict("oversize", "HTML_TOO_LARGE", final_url=final_url)
    return FetchVerdict("candidate", final_url=final_url)


class HostRateLimiter:
    """Minimum interval between page starts on the (single) crawled host."""

    def __init__(self, min_interval: float, clock: Callable[[], float], sleep: Callable[[float], Awaitable[None]]):
        self.min_interval = min_interval
        self.clock = clock
        self.sleep = sleep
        self._next_start = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            delay = self._next_start - self.clock()
            if delay > 0:
                await self.sleep(delay)
            self._next_start = self.clock() + self.min_interval


@dataclass
class _Item:
    url: str
    depth: int


class SiteCrawler:
    def __init__(
        self,
        config: CrawlConfig,
        fetcher: Fetcher,
        robots: RobotsPolicy,
        sink: PageSink,
        *,
        should_stop: Callable[[], bool] = lambda: False,
        on_progress: Callable[[dict[str, int]], None] = lambda counters: None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.config = config
        self.fetcher = fetcher
        self.robots = robots
        self.sink = sink
        self.should_stop = should_stop
        self.on_progress = on_progress
        self.clock = clock
        self.sleep = sleep
        self.scope = CrawlScope(
            seed_url=config.seed_url,
            hostname=config.hostname,
            scope=config.scope,
            excluded_paths=config.excluded_paths,
            query_variant_cap=config.query_variant_cap,
            path_prefix=start_path_prefix(config.seed_url) if config.stay_under_start_path else None,
        )
        self.limiter = HostRateLimiter(config.min_interval_seconds, clock, sleep)
        self.counters: dict[str, int] = {
            "discovered": 0, "attempted": 0, "imported": 0, "failed": 0, "skipped": 0, "truncated": 0,
        }
        self.truncation: Counter[str] = Counter()
        self.records: list[PageRecord] = []
        self.seen: set[str] = set()
        self.stored_keys: set[str] = set()
        self.attempted_urls: set[str] = set()
        self.external_hosts: set[str] = set()
        self.outside_start_path: set[str] = set()
        self.truncated_recorded = 0
        self.admitted = 0  # pages admitted for fetching (the page cap counts these)
        self.host_switch: dict[str, str] | None = None
        self.deadline = clock() + config.job_timeout_seconds
        self.pending_rechecks: set[str] = {url for url, _ in config.recheck}

    # ---- bookkeeping -------------------------------------------------------------------

    def _check_stop(self) -> None:
        if self.should_stop():
            raise CrawlStopped()

    def _count(self, outcome: str) -> None:
        if outcome == "imported":
            self.counters["imported"] += 1
        elif outcome in FAILED_OUTCOMES:
            self.counters["failed"] += 1
        elif outcome in SKIPPED_OUTCOMES:
            self.counters["skipped"] += 1
        elif outcome == "truncated":
            self.counters["truncated"] += 1

    def _store(self, record: PageRecord) -> None:
        """Persist a page row (unique per version/canonical URL) and update counters."""
        self._count(record.outcome)
        if record.canonical_url in self.stored_keys:
            self.on_progress(dict(self.counters))
            return
        self.stored_keys.add(record.canonical_url)
        record.page_id = self.sink.add(record)
        self.records.append(record)
        self.on_progress(dict(self.counters))

    def _truncate(self, url: str, depth: int, reason: str) -> None:
        self.truncation[reason] += 1
        if self.truncated_recorded >= MAX_TRUNCATED_RECORDS:
            self.counters["truncated"] += 1
            return
        self.truncated_recorded += 1
        self._store(PageRecord(canonical_url=url, original_url=url, depth=depth, outcome="truncated", error_code=reason))

    def _discover(self, raw: str, depth: int, base: str, next_level: list[_Item]) -> None:
        try:
            url = normalize_url(raw, base=base)
        except UrlRejected:
            return  # mailto:, javascript:, malformed — not part of the website
        decision, reason = self.scope.classify(url)
        if reason == "OUTSIDE_START_PATH":
            self.outside_start_path.add(url)
            return
        if decision == "out_of_scope":
            host = urlsplit(url).hostname
            if host:
                self.external_hosts.add(host)
            return
        if url in self.seen:
            return
        self.seen.add(url)
        self.counters["discovered"] += 1
        if decision == "skip":
            self._store(PageRecord(canonical_url=url, original_url=url, depth=depth, outcome="skipped", error_code=reason))
            return
        if depth > self.config.max_depth:
            self._truncate(url, depth, "DEPTH_LIMIT")
            return
        next_level.append(_Item(url, depth))

    # ---- fetching ----------------------------------------------------------------------

    async def _fetch_with_retries(self, url: str) -> tuple[FetchResult, FetchVerdict, int]:
        attempt = 0
        while True:
            attempt += 1
            self._check_stop()
            await self.limiter.wait()
            self._check_stop()
            if attempt == 1:
                self.counters["attempted"] += 1
                self.on_progress(dict(self.counters))
            result = await self.fetcher.fetch(url)
            verdict = classify_fetch(result, self.scope, self.config.max_html_bytes)
            if not verdict.retryable or attempt >= self.config.max_attempts or self.clock() >= self.deadline:
                return result, verdict, attempt
            backoff = verdict.retry_after if verdict.retry_after is not None else min(8.0, 2.0 ** (attempt - 1))
            await self.sleep(backoff)

    async def _fetch_and_handle(self, items: list[_Item], next_level: list[_Item]) -> None:
        """Fetch concurrently, but handle results strictly in level order as soon as each is ready.

        This keeps link discovery (and therefore cap/depth decisions) deterministic while the
        progress counters still move page by page.
        """
        semaphore = asyncio.Semaphore(self.config.concurrency)

        async def one(item: _Item):
            async with semaphore:
                return await self._fetch_with_retries(item.url)

        tasks = [asyncio.create_task(one(item)) for item in items]
        try:
            for item, task in zip(items, tasks, strict=True):
                result, verdict, attempts = await task
                self._handle(item, result, verdict, attempts, next_level)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def _adopt_sibling_host(self, item: _Item, result: FetchResult, verdict: FetchVerdict) -> FetchVerdict:
        """Seed redirected to the www/apex sibling host: continue on that host (opt-in)."""
        if not (self.config.allow_www_sibling_redirect and item.depth == 0 and verdict.error_code == "OFF_HOST_REDIRECT"):
            return verdict
        final_host = urlsplit(result.final_url or "").hostname or ""
        current = self.scope.hostname
        if final_host.removeprefix("www.") != current.removeprefix("www.") or final_host == current:
            return verdict
        self.scope.hostname = final_host
        if hasattr(self.fetcher, "navigation_host"):
            self.fetcher.navigation_host = final_host
        self.host_switch = {"code": "SEED_HOST_REDIRECT", "from": current, "to": final_host}
        return classify_fetch(result, self.scope, self.config.max_html_bytes)

    def _handle(self, item: _Item, result: FetchResult, verdict: FetchVerdict, attempts: int, next_level: list[_Item]):
        verdict = self._adopt_sibling_host(item, result, verdict)
        now = datetime.now(UTC)
        self.pending_rechecks.discard(item.url)
        base = PageRecord(
            canonical_url=item.url,
            original_url=item.url,
            depth=item.depth,
            outcome=verdict.outcome,
            final_url=result.final_url,
            http_status=result.status_code,
            fetched_at=now,
            error_code=verdict.error_code,
            error_detail=verdict.detail,
            flags=["retried"] if attempts > 1 else [],
        )
        if verdict.outcome != "candidate":
            self._store(base)
            return

        canonical = verdict.final_url or item.url
        if item.depth == 0 and self.scope.path_prefix is not None:
            # The start page redirected (e.g. /events -> /en/events): stay under where it landed.
            self.scope.path_prefix = start_path_prefix(canonical)
        if result.canonical_href:
            try:
                tagged = normalize_url(result.canonical_href, base=canonical)
                if self.scope.same_origin(tagged):
                    canonical = tagged  # same-host canonical only; never cross-domain
            except UrlRejected:
                pass
        self.seen.add(canonical)
        self.pending_rechecks.discard(canonical)

        if canonical in self.stored_keys:
            base.outcome = "skipped"
            base.error_code = "DUPLICATE"
            base.error_detail = f"Same content as {canonical}"
            self._store(base)
            return

        extracted = extract_page(result.markdown, result.title, self.config.max_text_chars)
        base.canonical_url = canonical
        base.title = extracted.title
        if extracted.is_empty:
            base.outcome = "empty"
            base.error_code = "EMPTY_EXTRACTION"
            self._store(base)
            return
        base.outcome = "imported"
        base.markdown = extracted.markdown
        base.content_hash = extracted.content_hash
        base.headings = extracted.headings
        if extracted.truncated:
            base.flags.append("text_truncated")
        self._store(base)

        if self.config.scope == "site":
            for link in result.links:
                self._discover(link, item.depth + 1, canonical, next_level)

    # ---- main loop ---------------------------------------------------------------------

    def _admit(self, item: _Item, batch: list[_Item]) -> bool:
        """Page-cap admission that reserves capacity for refresh rechecks of known pages."""
        used = self.admitted + len(batch)
        if item.url in self.pending_rechecks:
            return used < self.config.max_pages
        reserved = len(self.pending_rechecks - {i.url for i in batch})
        return used + reserved < self.config.max_pages

    async def _run_level(self, level: list[_Item]) -> list[_Item]:
        batch: list[_Item] = []
        for item in level:
            if self.clock() >= self.deadline:
                self._truncate(item.url, item.depth, "DEADLINE")
                continue
            if not self._admit(item, batch):
                self._truncate(item.url, item.depth, "PAGE_LIMIT")
                continue
            if not self.robots.allows(item.url, self.config.robots_token):
                self.pending_rechecks.discard(item.url)
                self._store(
                    PageRecord(
                        canonical_url=item.url,
                        original_url=item.url,
                        depth=item.depth,
                        outcome="skipped",
                        error_code="ROBOTS_DISALLOWED" if self.robots.status != "disallow_all" else "ROBOTS_UNAVAILABLE",
                    )
                )
                continue
            batch.append(item)
        next_level: list[_Item] = []
        if not batch:
            return next_level
        self.admitted += len(batch)
        self.attempted_urls.update(item.url for item in batch)
        await self._fetch_and_handle(batch, next_level)
        return next_level

    async def run(self) -> CrawlSummary:
        started = self.clock()
        seed = _Item(self.config.seed_url, 0)
        self.seen.add(seed.url)
        self.counters["discovered"] += 1
        level = [seed]
        while level:
            self._check_stop()
            level = await self._run_level(level)

        # Refresh: explicitly recheck previously active pages that were not reached.
        rechecks = [
            _Item(url, depth)
            for url, depth in self.config.recheck
            if url in self.pending_rechecks and url not in self.attempted_urls and url not in self.stored_keys
        ]
        for item in rechecks:
            if item.url not in self.seen:
                self.seen.add(item.url)
                self.counters["discovered"] += 1
        while rechecks:
            self._check_stop()
            rechecks = await self._run_level(rechecks)

        self._remove_boilerplate()
        warnings = self._warnings()
        coverage = {
            "external_hosts_linked": sorted(self.external_hosts)[:50],
            **(
                {"start_path": self.scope.path_prefix or "/", "outside_start_path": len(self.outside_start_path)}
                if self.scope.path_prefix is not None
                else {}
            ),
            "robots": self.robots.status,
            "truncated": dict(self.truncation),
            "duration_ms": int((self.clock() - started) * 1000),
        }
        return CrawlSummary(
            seed_url=self.config.seed_url,
            records=self.records,
            counters=dict(self.counters),
            coverage=coverage,
            warnings=warnings,
        )

    def _remove_boilerplate(self) -> None:
        imported = [record for record in self.records if record.outcome == "imported" and record.markdown]
        if not imported:
            return
        by_key = {record.canonical_url: record.markdown or "" for record in imported}
        seed_key = imported[0].canonical_url if imported[0].depth == 0 else None
        cleaned = remove_repeated_lines(by_key, keep_key=seed_key)
        for record in imported:
            new_markdown = cleaned[record.canonical_url]
            if new_markdown == record.markdown:
                continue
            record.markdown = new_markdown
            record.content_hash = content_hash(new_markdown)
            if not meaningful_text(new_markdown):
                record.outcome = "empty"
                record.error_code = "EMPTY_AFTER_BOILERPLATE"
                self.counters["imported"] -= 1
                self.counters["failed"] += 1
            self.sink.update_content(record)
        self.on_progress(dict(self.counters))

    def _warnings(self) -> list[dict[str, Any]]:
        warnings: list[dict[str, Any]] = [dict(self.host_switch)] if self.host_switch else []
        failed = [r for r in self.records if r.outcome in FAILED_OUTCOMES]
        if failed:
            warnings.append({"code": "PAGES_FAILED", "count": len(failed)})
        for reason, count in sorted(self.truncation.items()):
            warnings.append({"code": "TRUNCATED", "reason": reason, "count": count})
        truncated_text = [r.canonical_url for r in self.records if "text_truncated" in r.flags]
        if truncated_text:
            warnings.append({"code": "TEXT_TRUNCATED", "count": len(truncated_text), "urls": truncated_text[:10]})
        blocked = [r for r in self.records if r.outcome == "blocked"]
        if blocked:
            warnings.append({"code": "BLOCKED_DESTINATIONS", "count": len(blocked)})
        return warnings
