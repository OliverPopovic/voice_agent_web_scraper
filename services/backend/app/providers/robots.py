"""robots.txt handling (RFC 9309), fetched through the egress proxy.

- 2xx: parse the rules
- 4xx (including 401/403/404): no usable robots file -> everything allowed
- 5xx, timeouts, proxy denials, network errors: unreachable -> everything disallowed
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

logger = logging.getLogger("app.robots")

MAX_ROBOTS_BYTES = 500_000


@dataclass
class RobotsPolicy:
    status: str  # parsed | allow_all | disallow_all
    parser: RobotFileParser | None = None
    http_status: int | None = None

    def allows(self, url: str, user_agent_token: str) -> bool:
        if self.status == "allow_all":
            return True
        if self.status == "disallow_all":
            return False
        assert self.parser is not None
        return self.parser.can_fetch(user_agent_token, url)


def parse_robots(text: str) -> RobotsPolicy:
    parser = RobotFileParser()
    parser.parse(text.splitlines())
    return RobotsPolicy(status="parsed", parser=parser, http_status=200)


def _same_site(host_a: str | None, host_b: str | None) -> bool:
    return bool(host_a and host_b) and host_a.removeprefix("www.") == host_b.removeprefix("www.")


async def fetch_robots(origin_url: str, *, proxy: str | None, user_agent: str, timeout: float = 10.0) -> RobotsPolicy:
    parts = urlsplit(origin_url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        async with httpx.AsyncClient(
            proxy=proxy,
            timeout=timeout,
            follow_redirects=False,
            headers={"User-Agent": user_agent},
            trust_env=False,
        ) as client:
            response = await client.get(robots_url)
            # Follow up to 3 redirects that stay on the same host or its www/apex sibling
            # (e.g. www.example.org/robots.txt -> example.org/robots.txt). Others count as "no file".
            for _ in range(3):
                location = response.headers.get("location")
                if not (300 <= response.status_code < 400 and location):
                    break
                target = response.url.join(location)
                if not _same_site(target.host, parts.hostname) or target.path != "/robots.txt":
                    break
                response = await client.get(target)
    except httpx.HTTPError as exc:
        logger.info("robots unreachable", extra={"host": parts.hostname, "error": type(exc).__name__})
        return RobotsPolicy(status="disallow_all")

    status = response.status_code
    if 200 <= status < 300:
        return parse_robots(response.text[:MAX_ROBOTS_BYTES])
    if status == 407 or response.headers.get("X-Smokescreen-Error"):
        return RobotsPolicy(status="disallow_all", http_status=status)
    if 300 <= status < 400:
        # Redirected robots files are treated as unavailable (no cross-host fetch).
        return RobotsPolicy(status="allow_all", http_status=status)
    if 400 <= status < 500:
        return RobotsPolicy(status="allow_all", http_status=status)
    return RobotsPolicy(status="disallow_all", http_status=status)
