"""Offline (mock) responders. No model, no network, no vectors.

`extractive_answer` is the general responder: it quotes the lines of the retrieved evidence that
share the most terms with the question. It validates infrastructure and citations, not answer
quality, and is always labelled as such.

`scripted_answer` holds a handful of fixture-specific scripted replies (insurance, booking,
weekend hours without a branch) so the offline demo can show those flows. It is enabled only by
MOCK_SCRIPTED_FIXTURES=true (set by the fixture overlay) and is kept separate from the extractor.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from app.services.citations import ModelAnswer
from app.services.search import QUERY_STOPWORDS, EvidenceItem

EXTRACTIVE_PREFIX = "Offline demo (extractive, no AI)"
SCRIPTED_PREFIX = "Offline demo (scripted, no AI)"

_WORD_RE = re.compile(r"\w+", re.UNICODE)
_STOP = set(QUERY_STOPWORDS)
_LINE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _singular(word: str) -> str:
    return word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word


def terms(text: str) -> set[str]:
    words = (m.group(0).casefold() for m in _WORD_RE.finditer(text))
    return {_singular(w) for w in words if w not in _STOP and len(w) > 1}


def _candidate_lines(evidence: EvidenceItem) -> list[str]:
    body = evidence.text.split("\n\n", 1)[1] if "\n\n" in evidence.text else evidence.text
    lines: list[str] = []
    for raw in body.split("\n"):
        line = raw.strip()
        if not line or re.fullmatch(r"\|?[\s:\-|]+\|?", line):
            continue
        if re.match(r"^#{1,6}\s+", line):
            continue  # headings are context, not facts
        line = re.sub(r"^[*+\-•]\s+", "", line)
        if line.startswith("|"):
            line = " · ".join(cell.strip() for cell in line.strip("|").split("|") if cell.strip())
        lines.extend(part.strip() for part in _LINE_SPLIT_RE.split(line) if part.strip())
    return lines


def extractive_answer(question: str, evidence: list[EvidenceItem], context_query: str | None = None) -> ModelAnswer:
    """Quote matching lines. Terms of the latest message weigh double; terms from the rewritten
    follow-up query (earlier turns) only add context."""
    query_terms = terms(question)
    context_terms = terms(context_query or "") - query_terms
    picks: list[tuple[str, str]] = []
    for item in evidence[:3]:
        scored = []
        for index, line in enumerate(_candidate_lines(item)):
            line_terms = terms(line)
            overlap = 2 * len(query_terms & line_terms) + len(context_terms & line_terms)
            if query_terms & line_terms or (not query_terms and overlap):
                scored.append((-overlap, index, line))
        section = " > ".join(item.heading_path[-2:])
        for _, _, line in sorted(scored)[:2]:
            # Keep the section (e.g. which branch) with the quoted line.
            picks.append((item.label, f"{section}: {line}" if section and section not in line else line))
        if len(picks) >= 3:
            break
    if not picks:
        return ModelAnswer(
            status="insufficient_evidence",
            answer=f"{EXTRACTIVE_PREFIX}: I could not find this in the indexed website content.",
            citations=[],
        )
    lines = "\n".join(f"• {line} [{label}]" for label, line in picks[:3])
    labels = sorted({label for label, _ in picks[:3]}, key=lambda label: int(label[1:]))
    return ModelAnswer(
        status="answered",
        answer=f"{EXTRACTIVE_PREFIX}. Most relevant website passages:\n{lines}",
        citations=[{"evidence_id": label} for label in labels],
    )


def _find(evidence: list[EvidenceItem], path: str) -> EvidenceItem | None:
    for item in evidence:
        if urlsplit(item.url).path.rstrip("/") == path.rstrip("/"):
            return item
    return None


def scripted_answer(question: str, evidence: list[EvidenceItem]) -> ModelAnswer | None:
    """Fixture-only scripted replies; returns None when no script applies."""
    q = question.casefold()
    words = terms(question)
    if "insurance" in words or "insurer" in words or "insured" in words:
        return ModelAnswer(
            status="insufficient_evidence",
            answer=f"{SCRIPTED_PREFIX}: The website does not say which insurance plans are accepted or what they "
            "cover. Please ask reception directly.",
            citations=[],
        )
    if re.search(r"\bbook\b|\bbooking\b|\bappointment\b|\breserve\b", q) and re.search(
        r"\b(can you|could you|please|book me|make|i want|i'd like|i would like)\b", q
    ):
        booking = _find(evidence, "/booking")
        if booking is not None:
            return ModelAnswer(
                status="answered",
                answer=f"{SCRIPTED_PREFIX}: I can't book appointments or see available times. According to the "
                f"website, appointments are booked through reception by phone or with an online request, and "
                f"reception confirms the time by phone. [{booking.label}]",
                citations=[{"evidence_id": booking.label}],
            )
    if ("weekend" in words or "saturday" in words or "sunday" in words) and not ({"central", "riverside"} & words):
        if {"hour", "hours", "open", "opening"} & words:
            return ModelAnswer(
                status="needs_clarification",
                answer=f"{SCRIPTED_PREFIX}: Opening hours differ between the two branches. Which branch do you "
                "mean — Central or Riverside?",
                citations=[],
            )
    return None
