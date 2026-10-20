"""Connection-time egress enforcement (smokescreen + internal Docker networks).

Runs in the compose `test` container, which is attached to exactly the worker's networks
(backend + crawl). The fixture site and canary are on a separate internal network that only
the egress proxy can reach.
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

PROXY = os.environ.get("EGRESS_PROXY_URL", "http://egress-proxy:4750")
CANARY_IP = os.environ.get("CANARY_IP", "10.250.37.20")
STATE_DIR = Path(os.environ.get("FIXTURE_STATE_DIR", "/fixture-state"))


def canary_hits() -> int:
    log = STATE_DIR / "canary_hits.log"
    if not log.exists():
        return 0
    return sum(1 for line in log.read_text(encoding="utf-8").splitlines() if line.strip())


@pytest.fixture
def proxied() -> httpx.Client:
    with httpx.Client(proxy=PROXY, timeout=15, follow_redirects=False) as client:
        yield client


def assert_denied(response: httpx.Response) -> None:
    """The proxy itself answered and never connected: 407 (refused by policy/IP rules) or, for
    internal names it cannot even resolve (it is not on the internal networks), 502."""
    assert response.status_code in (407, 502), response.status_code
    assert response.headers.get("X-Smokescreen-Error")
    if response.status_code == 502:
        assert "resolve" in response.headers["X-Smokescreen-Error"]


def test_fixture_site_is_reachable_only_through_the_proxy(proxied):
    response = proxied.get("http://clinic.fixture.test/hours")
    assert response.status_code == 200
    assert "Opening hours" in response.text


def test_direct_connection_to_fixture_network_is_impossible():
    with httpx.Client(timeout=3) as direct:
        with pytest.raises(httpx.HTTPError):
            direct.get("http://clinic.fixture.test/")


@pytest.mark.parametrize(
    "url",
    [
        f"http://{CANARY_IP}/direct-ip",  # private IP literal
        "http://rebind.fixture.test/rebind",  # allowed hostname, DNS points at a private address
        "http://169.254.169.254/latest/meta-data/",  # cloud metadata
        "http://db:5432/",  # internal service by name
        "http://127.0.0.1:4750/",  # loopback of the proxy itself
        "http://example.org/",  # public host that is not approved
    ],
)
def test_private_metadata_internal_and_unapproved_destinations_are_denied(proxied, url):
    if url == "http://example.org/" and os.environ.get("PROXY_ALLOWS_ANY_PUBLIC_HOST", "false").lower() == "true":
        pytest.skip("CRAWL_ALLOW_ANY_PUBLIC_HOST=true: public hosts are allowed by design")
    before = canary_hits()
    assert_denied(proxied.get(url))
    assert canary_hits() == before


def test_https_connect_to_private_destination_is_denied():
    before = canary_hits()
    with httpx.Client(proxy=PROXY, timeout=10, verify=False) as client:
        with pytest.raises(httpx.ProxyError):
            client.get(f"https://{CANARY_IP}/tls")
    assert canary_hits() == before
