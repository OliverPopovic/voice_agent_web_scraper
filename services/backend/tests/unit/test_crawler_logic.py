import pytest

from app.services.extraction import clean_markdown, extract_page, remove_repeated_lines
from app.services.ingestion import CrawlConfig, CrawlStopped, SiteCrawler, classify_fetch
from app.services.urls import CrawlScope
from tests.fakes import BASE, HOST, FakeClock, FakeFetcher, MemorySink, allow_all, clinic_site, result, robots


def config(**overrides) -> CrawlConfig:
    values = dict(
        seed_url=f"{BASE}/",
        hostname=HOST,
        scope="site",
        excluded_paths=["/blog"],
        max_pages=30,
        max_depth=3,
        concurrency=2,
        min_interval_seconds=1.0,
        max_attempts=3,
        job_timeout_seconds=600,
        max_html_bytes=5_000_000,
        max_text_chars=300_000,
        query_variant_cap=5,
        robots_token="WebsiteKnowledgeDemoBot",
    )
    values.update(overrides)
    return CrawlConfig(**values)


async def crawl(pages, robots_policy=None, **overrides):
    clock = FakeClock()
    fetcher = FakeFetcher(pages)
    crawler = SiteCrawler(
        config(**overrides), fetcher, robots_policy or allow_all(), MemorySink(), clock=clock, sleep=clock.sleep
    )
    summary = await crawler.run()
    return summary, fetcher, clock


def by_url(summary):
    return {record.canonical_url: record for record in summary.records}


async def test_bounded_site_crawl_classifies_every_page():
    summary, fetcher, _ = await crawl(clinic_site(), robots("User-agent: *\nDisallow: /private/\n"))
    pages = by_url(summary)

    assert pages[f"{BASE}/"].outcome == "imported"
    assert pages[f"{BASE}/hours"].outcome == "imported"
    assert pages[f"{BASE}/prices"].outcome == "imported"
    assert pages[f"{BASE}/blog/"].error_code == "EXCLUDED_PATH"
    assert pages[f"{BASE}/private/staff"].error_code == "ROBOTS_DISALLOWED"
    assert pages[f"{BASE}/files/price-list.pdf"].error_code == "UNSUPPORTED_TYPE"
    assert pages[f"{BASE}/team"].outcome == "not_found"
    assert pages[f"{BASE}/broken"].outcome == "transient_failed"
    assert pages[f"{BASE}/go/partner"].outcome == "blocked"
    assert pages[f"{BASE}/go/partner"].error_code == "EGRESS_DENIED"
    # Tracking-parameter and fragment variants collapse; the trailing-slash duplicate is detected via canonical.
    assert f"{BASE}/services?utm_source=x" not in pages
    assert pages[f"{BASE}/services/"].error_code == "DUPLICATE"
    assert pages[f"{BASE}/old-hours"].error_code == "DUPLICATE"  # redirect to an already imported page
    # Excluded, robots-disallowed, unsupported and off-host URLs are never fetched.
    assert f"{BASE}/blog/" not in fetcher.calls
    assert f"{BASE}/private/staff" not in fetcher.calls
    assert f"{BASE}/files/price-list.pdf" not in fetcher.calls
    assert not any("example.org" in call for call in fetcher.calls)
    assert summary.coverage["external_hosts_linked"] == ["example.org"]
    # The "older news" chain is bounded by the depth limit (pages 1-3 at depths 1-3).
    news = [url for url in fetcher.calls if "/news" in url]
    assert len(news) == 3
    assert pages[f"{BASE}/news?page=4"].error_code == "DEPTH_LIMIT"


async def test_query_variant_cap_bounds_parameter_traps():
    variants = [f"{BASE}/search?q={n}" for n in range(12)]
    pages = {f"{BASE}/": result(f"{BASE}/", "# Home\nSearch links.", links=variants)}
    for url in variants:
        pages[url] = result(url, "# Search\nResult.")
    summary, fetcher, _ = await crawl(pages, query_variant_cap=5)
    assert len([call for call in fetcher.calls if "/search" in call]) == 5
    assert sum(1 for r in summary.records if r.error_code == "QUERY_VARIANT_CAP") == 7


async def test_counters_are_consistent():
    summary, fetcher, _ = await crawl(clinic_site())
    c = summary.counters
    assert c["attempted"] == len(set(fetcher.calls))
    outcomes = [r.outcome for r in summary.records]
    assert c["imported"] == outcomes.count("imported")
    assert c["truncated"] == outcomes.count("truncated")
    assert c["imported"] + c["failed"] + c["skipped"] + c["truncated"] >= c["attempted"]


async def test_transient_failures_are_retried_with_backoff_then_reported():
    summary, fetcher, clock = await crawl(clinic_site())
    assert fetcher.calls.count(f"{BASE}/broken") == 3
    assert by_url(summary)[f"{BASE}/broken"].flags == ["retried"]
    assert 1.0 in clock.sleeps and 2.0 in clock.sleeps


async def test_retry_after_is_honoured_and_capped():
    pages = clinic_site(hours_status=503)
    summary, fetcher, clock = await crawl(pages)
    assert fetcher.calls.count(f"{BASE}/hours") == 3
    assert clock.sleeps.count(1.0) >= 2  # Retry-After: 1


async def test_page_cap_truncates_and_is_reported_separately():
    summary, fetcher, _ = await crawl(clinic_site(), max_pages=3)
    assert len(set(fetcher.calls)) == 3
    truncated = [r for r in summary.records if r.outcome == "truncated"]
    assert truncated and all(r.error_code == "PAGE_LIMIT" for r in truncated)
    assert {"code": "TRUNCATED", "reason": "PAGE_LIMIT", "count": len(truncated)} in summary.warnings


async def test_depth_limit():
    summary, fetcher, _ = await crawl(clinic_site(), max_depth=1)
    assert f"{BASE}/services/whitening" not in fetcher.calls  # depth 2
    assert by_url(summary)[f"{BASE}/services/whitening"].error_code == "DEPTH_LIMIT"


async def test_page_scope_fetches_only_the_seed():
    summary, fetcher, _ = await crawl(clinic_site(), scope="page", seed_url=f"{BASE}/hours", max_depth=0)
    assert fetcher.calls == [f"{BASE}/hours"]
    assert summary.counters["imported"] == 1


async def test_rate_limit_spaces_page_starts():
    _, _, clock = await crawl(clinic_site(), max_pages=4)
    # Every page start after the first waits for the minimum interval.
    assert sum(1 for s in clock.sleeps if s > 0) >= 3


async def test_crawl_is_deterministic():
    first, calls_a, _ = await crawl(clinic_site(), max_pages=6)
    second, calls_b, _ = await crawl(clinic_site(), max_pages=6)
    assert [r.canonical_url for r in first.records] == [r.canonical_url for r in second.records]
    assert sorted(calls_a.calls) == sorted(calls_b.calls)


async def test_refresh_rechecks_known_pages_even_when_cap_is_tight():
    known = [(f"{BASE}/services/whitening", 2), (f"{BASE}/prices", 1)]
    summary, fetcher, _ = await crawl(clinic_site(), max_pages=4, recheck=known)
    assert f"{BASE}/services/whitening" in fetcher.calls
    assert f"{BASE}/prices" in fetcher.calls


async def test_cancellation_stops_the_crawl():
    clock = FakeClock()
    fetcher = FakeFetcher(clinic_site())
    stop_after = {"n": 0}

    def should_stop():
        stop_after["n"] += 1
        return stop_after["n"] > 4

    crawler = SiteCrawler(config(), fetcher, allow_all(), MemorySink(), should_stop=should_stop, clock=clock, sleep=clock.sleep)
    with pytest.raises(CrawlStopped):
        await crawler.run()
    assert len(fetcher.calls) < 5


def sibling_site() -> dict:
    return {
        "http://www.example.org/": result(
            "http://www.example.org/", "# Home\nWelcome.", final_url="http://example.org/",
            links=["http://example.org/about", "http://www.example.org/contact"],
        ),
        "http://example.org/about": result("http://example.org/about", "# About\nFounded in 2009."),
        "http://example.org/contact": result("http://example.org/contact", "# Contact\nCall us."),
    }


async def test_seed_redirect_to_www_sibling_is_followed_when_enabled():
    summary, fetcher, _ = await crawl(
        sibling_site(), seed_url="http://www.example.org/", hostname="www.example.org",
        allow_www_sibling_redirect=True,
    )
    assert summary.seed_record.outcome == "imported"
    assert summary.seed_record.canonical_url == "http://example.org/"
    assert "http://example.org/about" in fetcher.calls
    assert {"code": "SEED_HOST_REDIRECT", "from": "www.example.org", "to": "example.org"} in summary.warnings


async def test_seed_redirect_to_sibling_is_blocked_by_default():
    summary, fetcher, _ = await crawl(sibling_site(), seed_url="http://www.example.org/", hostname="www.example.org")
    assert summary.seed_record.error_code == "OFF_HOST_REDIRECT"
    assert fetcher.calls == ["http://www.example.org/"]


async def test_unreachable_robots_blocks_everything():
    from app.providers.robots import RobotsPolicy

    summary, fetcher, _ = await crawl(clinic_site(), RobotsPolicy(status="disallow_all"))
    assert fetcher.calls == []
    assert summary.seed_record.error_code == "ROBOTS_UNAVAILABLE"


def test_classify_fetch_status_codes():
    scope = CrawlScope(seed_url=f"{BASE}/", hostname=HOST, scope="site")
    assert classify_fetch(result(f"{BASE}/a", "x", status=404), scope, 10**6).outcome == "not_found"
    assert classify_fetch(result(f"{BASE}/a", "x", status=410), scope, 10**6).error_code == "HTTP_410"
    assert classify_fetch(result(f"{BASE}/a", "x", status=429), scope, 10**6).retryable
    assert classify_fetch(result(f"{BASE}/a", "x", status=403), scope, 10**6).outcome == "http_error"
    assert classify_fetch(result(f"{BASE}/a", "", status=None, error="Timeout 30000ms", error_kind="timeout"),
                          scope, 10**6).error_code == "TIMEOUT"
    off_host = result(f"{BASE}/go", "x", status=200, final_url="http://evil.example/")
    assert classify_fetch(off_host, scope, 10**6).error_code == "OFF_HOST_REDIRECT"
    private = result(f"{BASE}/go", "denied", status=407, final_url="http://10.250.37.20/status")
    assert classify_fetch(private, scope, 10**6).error_code == "EGRESS_DENIED"
    pdf = result(f"{BASE}/x", "", content_type="application/pdf")
    assert classify_fetch(pdf, scope, 10**6).error_code == "UNSUPPORTED_TYPE"
    big = result(f"{BASE}/x", "x", html="a" * 2000)
    assert classify_fetch(big, scope, 1000).outcome == "oversize"


def test_extraction_keeps_short_facts_and_drops_banners():
    raw = (
        "# Opening hours\n"
        "We use cookies to improve your experience. Accept all cookies or manage your preferences.\n"
        "Accept all\n"
        "  * Sunday: closed  \n"
        "![logo](http://x/logo.png)\n"
        "See [Services](http://clinic.fixture.test/services).\n\n\n\n"
        "Sat 9–13"
    )
    page = extract_page(raw, None, 10_000)
    assert "Sunday: closed" in page.markdown
    assert "Sat 9–13" in page.markdown
    assert "cookies" not in page.markdown.lower()
    assert "Accept all" not in page.markdown
    assert "logo" not in page.markdown
    assert "See Services." in page.markdown
    assert "\n\n\n" not in page.markdown
    assert page.title == "Opening hours"
    assert page.headings == [{"level": 1, "text": "Opening hours"}]


def test_long_cookie_policy_prose_is_kept():
    prose = "Our cookie policy explains which cookies we set, why we set them and how you can manage your " \
            "preferences in your browser settings. " * 3
    assert prose.strip() in clean_markdown(prose)


def test_empty_extraction_is_detected():
    assert extract_page("# Title only\n\n", None, 1000).is_empty
    assert extract_page("", None, 1000).is_empty
    assert not extract_page("# T\nClosed on Sunday.", None, 1000).is_empty


def test_text_size_cap():
    page = extract_page("# T\n" + "\n".join(f"line {i} " * 10 for i in range(500)), None, 2000)
    assert page.truncated and len(page.markdown) <= 2000


def test_repeated_lines_removed_except_on_seed():
    footer = "Emergency line: +00 555 0199."
    pages = {f"p{i}": f"# Page {i}\nUnique fact {i}.\n{footer}" for i in range(5)}
    cleaned = remove_repeated_lines(pages, keep_key="p0")
    assert footer in cleaned["p0"]
    assert all(footer not in cleaned[f"p{i}"] for i in range(1, 5))
    assert all(f"Unique fact {i}." in cleaned[f"p{i}"] for i in range(5))


def test_repeated_line_removal_needs_enough_pages():
    pages = {f"p{i}": "# X\nShared line here." for i in range(3)}
    assert remove_repeated_lines(pages, keep_key="p0") == pages


def events_site():
    """A home page and a calendar section that links back to the rest of the site."""
    nav = [f"{BASE}/", f"{BASE}/news", f"{BASE}/events-archive", "https://example.org/partner"]
    return {
        f"{BASE}/": result(f"{BASE}/", "# Home", links=nav + [f"{BASE}/events"], title="Home"),
        f"{BASE}/news": result(f"{BASE}/news", "# News", links=nav, title="News"),
        f"{BASE}/events-archive": result(f"{BASE}/events-archive", "# Archive", title="Archive"),
        f"{BASE}/events": result(
            f"{BASE}/events", "# Events\nAdvent fair.",
            links=nav + [f"{BASE}/events/advent", f"{BASE}/events/concert"], title="Events",
        ),
        f"{BASE}/events/advent": result(f"{BASE}/events/advent", "# Advent fair\nDaily.", links=nav, title="Advent"),
        f"{BASE}/events/concert": result(f"{BASE}/events/concert", "# Concert\nFriday.", links=nav, title="Concert"),
        f"{BASE}/old-events": result(
            f"{BASE}/old-events", "# Events\nAdvent fair.", final_url=f"{BASE}/events",
            links=nav + [f"{BASE}/events/advent"], title="Events",
        ),
    }


async def test_whole_site_scope_leaves_the_start_path_by_default():
    _, fetcher, _ = await crawl(events_site(), seed_url=f"{BASE}/events")
    assert f"{BASE}/" in fetcher.calls and f"{BASE}/news" in fetcher.calls


async def test_stay_under_start_path_only_follows_links_below_it():
    summary, fetcher, _ = await crawl(events_site(), seed_url=f"{BASE}/events", stay_under_start_path=True)
    assert sorted(fetcher.calls) == [f"{BASE}/events", f"{BASE}/events/advent", f"{BASE}/events/concert"]
    assert summary.counters["imported"] == 3
    # Outside links are neither fetched nor stored as skipped pages; they are only counted.
    assert set(by_url(summary)) == set(fetcher.calls)
    assert summary.coverage["start_path"] == "/events"
    assert summary.coverage["outside_start_path"] == 3  # /, /news, /events-archive (segment-aware)
    assert summary.coverage["external_hosts_linked"] == ["example.org"]


async def test_stay_under_start_path_follows_a_start_page_redirect():
    summary, fetcher, _ = await crawl(events_site(), seed_url=f"{BASE}/old-events", stay_under_start_path=True)
    assert f"{BASE}/events/advent" in fetcher.calls
    assert f"{BASE}/news" not in fetcher.calls
    assert summary.coverage["start_path"] == "/events"
