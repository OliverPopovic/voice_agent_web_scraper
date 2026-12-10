"""URL normalisation and crawl scope rules.

These checks decide what the crawler *attempts*. They are not SSRF protection: the
connection-time boundary is the egress proxy plus the worker's internal-only networks
(docs/DECISIONS.md D4).
"""

from __future__ import annotations

import ipaddress
import posixpath
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

DEFAULT_PORTS = {"http": 80, "https": 443}

TRACKING_PARAMS = {
    "gclid",
    "dclid",
    "gbraid",
    "wbraid",
    "fbclid",
    "msclkid",
    "yclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "_ga",
    "_gl",
    "_hsenc",
    "_hsmi",
    "mkt_tok",
    "ref_src",
}
TRACKING_PREFIXES = ("utm_",)

UNSUPPORTED_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".rtf",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2",
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".bmp", ".tif", ".tiff", ".avif",
    ".mp3", ".wav", ".ogg", ".m4a", ".flac", ".aac",
    ".mp4", ".webm", ".mov", ".avi", ".mkv", ".wmv",
    ".css", ".js", ".mjs", ".json", ".xml", ".rss", ".atom", ".txt", ".csv",
    ".woff", ".woff2", ".ttf", ".otf", ".eot", ".exe", ".dmg", ".apk", ".iso", ".bin",
}


class UrlRejected(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _normalize_host(host: str) -> str:
    host = host.strip().rstrip(".").lower()
    if not host:
        raise UrlRejected("INVALID_URL", "The URL has no hostname.")
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise UrlRejected("INVALID_URL", "The hostname is not a valid domain name.") from exc


def _normalize_path(path: str) -> str:
    if not path:
        return "/"
    trailing = path.endswith("/")
    normalized = posixpath.normpath(path)
    if normalized == ".":
        normalized = "/"
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    # posixpath keeps a leading '//' — collapse it.
    while normalized.startswith("//"):
        normalized = normalized[1:]
    if trailing and not normalized.endswith("/"):
        normalized += "/"
    return normalized


def normalize_url(raw: str, base: str | None = None) -> str:
    """Return the canonical form used for deduplication and scope checks.

    - resolves relative links against ``base``
    - http/https only, no embedded credentials
    - lower-cases scheme and host (IDNA), drops default ports and fragments
    - removes known tracking parameters, keeps (and sorts) meaningful ones
    """
    candidate = (raw or "").strip()
    if not candidate:
        raise UrlRejected("INVALID_URL", "The URL is empty.")
    if base:
        candidate = urljoin(base, candidate)
    try:
        parts = urlsplit(candidate)
        port = parts.port
    except ValueError as exc:
        raise UrlRejected("INVALID_URL", "The URL could not be parsed.") from exc

    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise UrlRejected("UNSUPPORTED_SCHEME", "Only http and https URLs can be imported.")
    if parts.username is not None or parts.password is not None:
        raise UrlRejected("CREDENTIALS_IN_URL", "URLs with embedded credentials are not allowed.")
    host = _normalize_host(parts.hostname or "")

    netloc = host
    if ":" in host:  # IPv6 literal
        netloc = f"[{host}]"
    if port is not None and port != DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"

    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in TRACKING_PARAMS and not key.lower().startswith(TRACKING_PREFIXES)
    ]
    query = urlencode(sorted(query_pairs), doseq=True)
    return urlunsplit((scheme, netloc, _normalize_path(parts.path), query, ""))


def host_is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def is_public_address(value: str) -> bool:
    """True only for globally routable unicast addresses (IPv4-mapped IPv6 unwrapped)."""
    try:
        address = ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return bool(
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_link_local
        and not address.is_loopback
        and not address.is_private
        and not address.is_unspecified
    )


@dataclass(frozen=True)
class ApprovedUrl:
    normalized_url: str
    hostname: str


INTERNAL_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain", ".home.arpa", ".lan", ".intranet")


def approve_source_url(raw: str, allowed_hosts: set[str], allow_any_public_host: bool = False) -> ApprovedUrl:
    """Validate an operator-entered source URL.

    By default the host must be in the approved allowlist. With `allow_any_public_host`, any
    public-looking hostname is accepted; obvious internal names are still refused here, and the
    egress proxy refuses private/internal addresses at connection time regardless.
    """
    normalized = normalize_url(raw)
    parts = urlsplit(normalized)
    host = parts.hostname or ""
    if host_is_ip_literal(host):
        raise UrlRejected("IP_LITERAL_NOT_ALLOWED", "Use a hostname, not an IP address.")
    if parts.port is not None:
        raise UrlRejected("NONSTANDARD_PORT", "Only the default port for http/https is allowed.")
    if host in allowed_hosts:
        return ApprovedUrl(normalized_url=normalized, hostname=host)
    if allow_any_public_host:
        if "." not in host or host == "localhost" or host.endswith(INTERNAL_SUFFIXES):
            raise UrlRejected("INTERNAL_HOST", f"'{host}' looks like an internal hostname and cannot be crawled.")
        return ApprovedUrl(normalized_url=normalized, hostname=host)
    if not allowed_hosts:
        raise UrlRejected(
            "NO_APPROVED_HOSTS",
            "External crawling is disabled: no hostnames are approved (CRAWL_ALLOWED_HOSTS is empty).",
        )
    if host not in allowed_hosts:
        raise UrlRejected(
            "HOST_NOT_APPROVED",
            f"'{host}' is not an approved hostname. Approved: {', '.join(sorted(allowed_hosts))}.",
        )
    return ApprovedUrl(normalized_url=normalized, hostname=host)


def normalize_excluded_paths(paths: list[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in paths:
        value = (raw or "").strip()
        if not value:
            continue
        if not value.startswith("/"):
            value = "/" + value
        value = _normalize_path(value.split("?")[0].split("#")[0])
        if value not in cleaned:
            cleaned.append(value)
    return cleaned


def path_is_excluded(path: str, excluded: list[str]) -> bool:
    for prefix in excluded:
        bare = prefix.rstrip("/")
        if not bare:
            return True
        if path == bare or path.startswith(bare + "/"):
            return True
    return False


def has_unsupported_extension(path: str) -> bool:
    _, ext = posixpath.splitext(path.lower())
    return ext in UNSUPPORTED_EXTENSIONS


def start_path_prefix(url: str) -> str:
    """The path boundary for "stay under the starting path": the start URL's path without a
    trailing slash, or its folder when the last segment is a file (e.g. /events/index.html).
    An empty string means the whole host."""
    path = urlsplit(url).path or "/"
    if not path.endswith("/") and posixpath.splitext(posixpath.basename(path))[1]:
        path = posixpath.dirname(path)
    return path.rstrip("/")


def path_is_under(path: str, prefix: str) -> bool:
    """Whole-segment prefix match: /kalendar covers /kalendar and /kalendar/x, not /kalendarium."""
    if not prefix:
        return True
    return path == prefix or path.startswith(prefix + "/")


@dataclass
class CrawlScope:
    """Decides whether a discovered link is crawled, skipped (with a reason) or out of scope."""

    seed_url: str
    hostname: str
    scope: str  # "page" | "site"
    excluded_paths: list[str] = field(default_factory=list)
    query_variant_cap: int = 5
    # None: the whole host. Otherwise only paths under this prefix ("" also means the whole host).
    path_prefix: str | None = None
    _query_variants: dict[str, set[str]] = field(default_factory=dict)

    def same_origin(self, url: str) -> bool:
        parts = urlsplit(url)
        return parts.hostname == self.hostname and parts.port is None

    def classify(self, url: str) -> tuple[str, str | None]:
        """Return (decision, reason). decision is one of: crawl, skip, out_of_scope."""
        parts = urlsplit(url)
        if not self.same_origin(url):
            return "out_of_scope", "OFF_HOST"
        if self.path_prefix is not None and not path_is_under(parts.path or "/", self.path_prefix):
            return "out_of_scope", "OUTSIDE_START_PATH"
        if path_is_excluded(parts.path, self.excluded_paths):
            return "skip", "EXCLUDED_PATH"
        if has_unsupported_extension(parts.path):
            return "skip", "UNSUPPORTED_TYPE"
        if parts.query:
            variants = self._query_variants.setdefault(parts.path, set())
            if parts.query not in variants:
                if len(variants) >= self.query_variant_cap:
                    return "skip", "QUERY_VARIANT_CAP"
                variants.add(parts.query)
        return "crawl", None
