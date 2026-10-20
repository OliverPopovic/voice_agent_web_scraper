"""Deterministic content extraction (`extract_page`) and conservative boilerplate removal.

Input is the Markdown that Crawl4AI produced from the rendered page (scripts, styles, nav
and overlay/consent popups already removed). This module:
- strips residual image/link syntax and known cookie-banner sentences,
- normalises whitespace while keeping headings, lists, tables and short facts,
- caps the retained text size,
- removes lines repeated across most pages of a version, except on the seed page.
Nothing is summarised or rewritten.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field

_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]*)\]\((?:[^()]|\([^)]*\))*\)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_COOKIE_RE = re.compile(
    r"\bcookies?\b.*\b(accept|consent|preferences|manage|settings|reject|agree)\b"
    r"|\b(accept|reject|manage)\b.*\bcookies?\b",
    re.IGNORECASE,
)
_BUTTON_ONLY = {
    "accept",
    "accept all",
    "accept all cookies",
    "reject all",
    "decline",
    "manage preferences",
    "cookie settings",
    "got it",
}

REPEATED_LINE_MIN_PAGES = 4
REPEATED_LINE_SHARE = 0.5


@dataclass
class ExtractedPage:
    markdown: str
    title: str | None
    headings: list[dict[str, object]] = field(default_factory=list)
    content_hash: str = ""
    truncated: bool = False

    @property
    def is_empty(self) -> bool:
        return not meaningful_text(self.markdown)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def meaningful_text(markdown: str) -> str:
    """Text without headings/markup — used to decide whether a page is empty."""
    lines = []
    for line in markdown.splitlines():
        if _HEADING_RE.match(line.strip()):
            continue
        cleaned = re.sub(r"[|*`>#\-_=:]+", " ", line).strip()
        if cleaned:
            lines.append(cleaned)
    return " ".join(lines).strip()


def clean_markdown(raw: str) -> str:
    out: list[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        text = _IMAGE_RE.sub("", line)
        text = _LINK_RE.sub(lambda m: m.group(1), text)
        text = text.rstrip()
        stripped = text.strip()
        if stripped.lower().strip(".!") in _BUTTON_ONLY:
            continue
        # Only short banner-like lines; longer cookie-policy prose is real content.
        if stripped and len(stripped) < 250 and _COOKIE_RE.search(stripped):
            continue
        out.append(text)
    joined = "\n".join(out)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()


def extract_headings(markdown: str) -> list[dict[str, object]]:
    headings = []
    for line in markdown.splitlines():
        match = _HEADING_RE.match(line.strip())
        if match:
            headings.append({"level": len(match.group(1)), "text": match.group(2).strip()})
    return headings


def extract_page(raw_markdown: str, title: str | None, max_chars: int) -> ExtractedPage:
    markdown = clean_markdown(raw_markdown)
    truncated = False
    if len(markdown) > max_chars:
        cut = markdown.rfind("\n", 0, max_chars)
        markdown = markdown[: cut if cut > max_chars // 2 else max_chars].rstrip()
        truncated = True
    headings = extract_headings(markdown)
    page_title = (title or "").strip() or next((str(h["text"]) for h in headings if h["level"] == 1), None)
    return ExtractedPage(
        markdown=markdown,
        title=page_title,
        headings=headings,
        content_hash=content_hash(markdown),
        truncated=truncated,
    )


def _candidate_line(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or _HEADING_RE.match(stripped) or stripped.startswith("|"):
        return None
    return stripped


def find_repeated_lines(markdowns: dict[str, str]) -> set[str]:
    """Lines appearing on more than half of the pages (only for versions with >= 4 pages)."""
    if len(markdowns) < REPEATED_LINE_MIN_PAGES:
        return set()
    counts: Counter[str] = Counter()
    for markdown in markdowns.values():
        counts.update({c for line in markdown.splitlines() if (c := _candidate_line(line))})
    threshold = len(markdowns) * REPEATED_LINE_SHARE
    return {line for line, count in counts.items() if count > threshold}


def remove_repeated_lines(markdowns: dict[str, str], keep_key: str | None) -> dict[str, str]:
    """Return markdown with site-wide repeated lines removed, except on `keep_key` (the seed page)."""
    repeated = find_repeated_lines(markdowns)
    if not repeated:
        return dict(markdowns)
    result: dict[str, str] = {}
    for key, markdown in markdowns.items():
        if key == keep_key:
            result[key] = markdown
            continue
        kept = [line for line in markdown.splitlines() if line.strip() not in repeated]
        result[key] = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return result
