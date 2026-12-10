"""Crawl4AI adapter.

Wraps AsyncWebCrawler behind a small interface that returns our own `FetchResult`, so
the rest of the application never depends on Crawl4AI's version-specific objects.
Only deterministic extraction is used (DefaultMarkdownGenerator, no LLM strategies).
"""

from __future__ import annotations

import logging
import re
import time
import weakref
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

from app.config import Settings

logger = logging.getLogger("app.crawler")

_CANONICAL_RE = re.compile(
    r"<link\b[^>]*\brel\s*=\s*[\"']?canonical[\"']?[^>]*>", re.IGNORECASE
)
_HREF_RE = re.compile(r"\bhref\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)

# Error strings that mean the egress boundary refused the connection (never retried).
_EGRESS_DENIED_MARKERS = (
    "ERR_TUNNEL_CONNECTION_FAILED",
    "ERR_PROXY_AUTH",
    "ERR_PROXY_CONNECTION_FAILED",
    "ERR_INVALID_AUTH_CREDENTIALS",
    "ERR_BLOCKED_BY_CLIENT",
    "Proxy Authentication Required",
)
_TIMEOUT_MARKERS = ("Timeout", "ERR_TIMED_OUT", "timed out")
_NETWORK_MARKERS = (
    "ERR_CONNECTION",
    "ERR_NAME_NOT_RESOLVED",
    "ERR_ADDRESS_UNREACHABLE",
    "ERR_EMPTY_RESPONSE",
    "ERR_NETWORK",
    "ERR_SOCKET",
)


@dataclass
class FetchResult:
    requested_url: str
    final_url: str | None
    status_code: int | None
    html: str
    markdown: str
    title: str | None
    links: list[str]
    content_type: str | None
    response_headers: dict[str, str]
    error: str | None
    error_kind: str | None  # egress_denied | timeout | network | other
    canonical_href: str | None
    elapsed_ms: int

    @property
    def egress_denied(self) -> bool:
        return self.error_kind == "egress_denied" or bool(self.response_headers.get("x-smokescreen-error")) or (
            self.status_code == 407
        )


def classify_error(message: str | None) -> str | None:
    if not message:
        return None
    if any(marker in message for marker in _EGRESS_DENIED_MARKERS):
        return "egress_denied"
    if any(marker in message for marker in _TIMEOUT_MARKERS):
        return "timeout"
    if any(marker in message for marker in _NETWORK_MARKERS):
        return "network"
    return "other"


def find_canonical(html: str) -> str | None:
    for tag in _CANONICAL_RE.findall(html[:200_000]):
        match = _HREF_RE.search(tag)
        if match:
            return match.group(1).strip()
    return None


def _collect_links(result: Any, base_url: str) -> list[str]:
    links: list[str] = []
    raw = getattr(result, "links", None) or {}
    for bucket in ("internal", "external"):
        for item in raw.get(bucket, []) or []:
            href = item.get("href") if isinstance(item, dict) else None
            if href:
                links.append(urljoin(base_url, href))
    return links


_BODY_RE = re.compile(r"<body[\s>]", re.IGNORECASE)


def needs_bodyless_refetch(result: FetchResult) -> bool:
    """True for a navigation that reached the page but whose HTML snapshot has no <body>.

    Network, timeout and egress failures are never refetched here; non-2xx responses and
    non-HTML content are left to the normal classification.
    """
    if result.error_kind not in (None, "other") or result.egress_denied:
        return False
    if result.status_code is not None and not 200 <= result.status_code < 300:
        return False
    if result.content_type and "html" not in result.content_type.lower():
        return False
    return not _BODY_RE.search(result.html)


MAX_BLOCKED_RECORDS = 100


class Crawl4AIFetcher:
    """One browser per job. Use as an async context manager.

    `blocked_requests` is a job-level diagnostic list of requests the route guard aborted
    (bounded); page classification relies on the proxy's response and the final URL instead.
    """

    def __init__(self, settings: Settings, navigation_host: str) -> None:
        self.settings = settings
        self.navigation_host = navigation_host
        self._crawler = None
        self._routed_contexts: weakref.WeakSet = weakref.WeakSet()
        self.blocked_requests: list[str] = []

    def _note_blocked(self, entry: str) -> None:
        if len(self.blocked_requests) < MAX_BLOCKED_RECORDS:
            self.blocked_requests.append(entry)

    async def __aenter__(self) -> "Crawl4AIFetcher":
        from crawl4ai import AsyncWebCrawler, BrowserConfig

        extra_args = [
            # Send *everything* through the egress proxy, including loopback.
            "--proxy-bypass-list=<-loopback>",
            # No WebRTC/UDP side channel around the proxy.
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            # Do not silently retry plain-HTTP URLs over HTTPS.
            "--disable-features=HttpsUpgrades,HttpsFirstBalancedModeAutoEnable",
            "--mute-audio",
        ]
        browser_config = BrowserConfig(
            browser_type="chromium",
            headless=True,
            proxy_config={"server": self.settings.egress_proxy_url} if self.settings.egress_proxy_url else None,
            ignore_https_errors=False,
            java_script_enabled=True,
            user_agent=self.settings.crawl_user_agent,
            extra_args=extra_args,
            accept_downloads=False,
            enable_stealth=False,
            verbose=False,
        )
        self._crawler = AsyncWebCrawler(config=browser_config)
        await self._crawler.start()
        self._crawler.crawler_strategy.set_hook("on_page_context_created", self._on_page_context_created)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._crawler is not None:
            try:
                await self._crawler.close()
            finally:
                self._crawler = None

    async def _on_page_context_created(self, page, context=None, **kwargs):
        # Contexts are reused across pages; register the route guard once per context.
        if context is not None and context not in self._routed_contexts:
            self._routed_contexts.add(context)
            await context.route("**/*", self._route_guard)
        return page

    async def _route_guard(self, route) -> None:
        """Defense in depth only; the egress proxy is the enforcement point."""
        request = route.request
        url = request.url
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            self._note_blocked(f"scheme:{url[:200]}")
            await route.abort("blockedbyclient")
            return
        if request.resource_type in ("image", "media", "font"):
            await route.abort("blockedbyclient")
            return
        if request.is_navigation_request() and request.frame.parent_frame is None:
            if parts.hostname != self.navigation_host or parts.port is not None:
                self._note_blocked(f"navigation:{url[:200]}")
                await route.abort("blockedbyclient")
                return
        await route.continue_()

    def _run_config(self):
        from crawl4ai import CacheMode, CrawlerRunConfig, DefaultMarkdownGenerator

        return CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS,
            page_timeout=self.settings.crawl_page_timeout_seconds * 1000,
            wait_until="load",
            delay_before_return_html=0.3,
            excluded_tags=["script", "style", "noscript", "nav"],
            # Overlay removal deletes fixed-position elements; sites with smooth-scroll libraries
            # (e.g. GSAP) keep *all* content in a fixed wrapper, so it emptied whole pages.
            # Cookie banners are handled by consent-popup removal plus our own cookie-line cleaning.
            remove_overlay_elements=False,
            remove_consent_popups=True,
            word_count_threshold=1,
            exclude_all_images=True,
            markdown_generator=DefaultMarkdownGenerator(
                content_source="cleaned_html",
                options={"ignore_links": True, "ignore_images": True, "body_width": 0},
            ),
            check_robots_txt=False,  # robots handled by app.providers.robots through the proxy
            magic=False,
            simulate_user=False,
            override_navigator=False,
            max_retries=0,
            verbose=False,
            user_agent=self.settings.crawl_user_agent,
        )

    async def fetch(self, url: str) -> FetchResult:
        result = await self._fetch_once(url)
        if needs_bodyless_refetch(result):
            # Consent-popup removal can make a site reload itself on the first visit (e.g. a
            # CookieScript banner), and the snapshot then catches the half-loaded document
            # without a <body>. The consent cookie is set by then, so one refetch in the same
            # browser returns the real page.
            logger.info("refetching page whose snapshot had no <body>", extra={"url": url[:200]})
            result = await self._fetch_once(url)
        return result

    async def _fetch_once(self, url: str) -> FetchResult:
        assert self._crawler is not None, "use Crawl4AIFetcher as an async context manager"
        started = time.perf_counter()
        try:
            container = await self._crawler.arun(url=url, config=self._run_config())
            result = container[0] if hasattr(container, "__getitem__") else container
        except Exception as exc:  # crawler/browser failure
            message = f"{type(exc).__name__}: {exc}"
            return FetchResult(
                requested_url=url,
                final_url=None,
                status_code=None,
                html="",
                markdown="",
                title=None,
                links=[],
                content_type=None,
                response_headers={},
                error=message[:500],
                error_kind=classify_error(message) or "other",
                canonical_href=None,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )

        headers = {str(k).lower(): str(v) for k, v in (getattr(result, "response_headers", None) or {}).items()}
        status = getattr(result, "redirected_status_code", None) or getattr(result, "status_code", None)
        final_url = getattr(result, "redirected_url", None) or url
        html = getattr(result, "html", "") or ""
        markdown_obj = getattr(result, "markdown", None)
        markdown = getattr(markdown_obj, "raw_markdown", None) or (str(markdown_obj) if markdown_obj else "")
        metadata = getattr(result, "metadata", None) or {}
        error_message = getattr(result, "error_message", None)
        success = bool(getattr(result, "success", False))
        error_kind = None if success else classify_error(error_message)
        return FetchResult(
            requested_url=url,
            final_url=final_url,
            status_code=status,
            html=html,
            markdown=markdown,
            title=(metadata.get("title") or None) if isinstance(metadata, dict) else None,
            links=_collect_links(result, final_url),
            content_type=headers.get("content-type"),
            response_headers=headers,
            error=(error_message or None) and error_message[:500],
            error_kind=error_kind,
            canonical_href=find_canonical(html),
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )
