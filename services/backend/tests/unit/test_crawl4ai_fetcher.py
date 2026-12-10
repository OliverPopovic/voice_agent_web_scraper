import pytest

from app.config import Settings
from app.providers.crawl4ai_fetcher import Crawl4AIFetcher, FetchResult, needs_bodyless_refetch

URL = "https://example.test/kalendar"
FULL = "<!DOCTYPE html><html><head><title>t</title></head><body><p>Events</p></body></html>"
HEAD_ONLY = "<!DOCTYPE html><html><head><title>t</title><script src='/a.js'></script></head></html>"


def fetched(html: str, **overrides) -> FetchResult:
    values = dict(
        requested_url=URL,
        final_url=URL,
        status_code=200,
        html=html,
        markdown="Events" if "<body" in html else "",
        title="t",
        links=[],
        content_type="text/html; charset=utf-8",
        response_headers={},
        error=None,
        error_kind=None,
        canonical_href=None,
        elapsed_ms=1,
    )
    values.update(overrides)
    return FetchResult(**values)


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (fetched(FULL), False),
        (fetched("<HTML><BODY class='x'>hi</BODY></HTML>"), False),
        (fetched(HEAD_ONLY), True),
        (fetched("", status_code=None), True),
        (fetched(HEAD_ONLY, error="Blocked by anti-bot protection: no <body>", error_kind="other"), True),
        (fetched("", status_code=None, error="net::ERR_CONNECTION_RESET", error_kind="network"), False),
        (fetched("", status_code=None, error="Timeout 30000ms", error_kind="timeout"), False),
        (fetched("", error_kind="egress_denied"), False),
        (fetched("", status_code=407), False),
        (fetched(HEAD_ONLY, status_code=404), False),
        (fetched("%PDF-1.7", content_type="application/pdf"), False),
        (fetched("<html><bodyguard></bodyguard></html>"), True),
    ],
)
def test_needs_bodyless_refetch(result, expected):
    assert needs_bodyless_refetch(result) is expected


class ScriptedFetcher(Crawl4AIFetcher):
    def __init__(self, results):
        super().__init__(Settings(), "example.test")
        self.results = list(results)
        self.calls = 0

    async def _fetch_once(self, url):
        self.calls += 1
        return self.results.pop(0)


async def test_bodyless_first_snapshot_is_refetched_once():
    fetcher = ScriptedFetcher([fetched(HEAD_ONLY), fetched(FULL)])
    result = await fetcher.fetch(URL)
    assert fetcher.calls == 2
    assert result.html == FULL


async def test_refetch_happens_at_most_once():
    fetcher = ScriptedFetcher([fetched(HEAD_ONLY), fetched(""), fetched(FULL)])
    result = await fetcher.fetch(URL)
    assert fetcher.calls == 2
    assert result.html == ""


async def test_complete_page_is_fetched_once():
    fetcher = ScriptedFetcher([fetched(FULL)])
    await fetcher.fetch(URL)
    assert fetcher.calls == 1
