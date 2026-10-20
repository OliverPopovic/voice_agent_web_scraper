"""Server-side validation of model output against the evidence that was actually supplied.

This proves provenance identity (every cited ID exists in the snapshot and every inline marker
matches a declared citation). It does not prove semantic support; that is evaluated separately.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

MARKER_RE = re.compile(r"\[(S\d{1,3})\]")
LOOSE_MARKER_RE = re.compile(r"\[\s*(?:S|source|Source)\s*[-#]?\s*\d{1,3}\s*\]")
URL_RE = re.compile(r"https?://[^\s)\]>\"']+", re.IGNORECASE)

AnswerStatus = Literal["answered", "insufficient_evidence", "needs_clarification"]


class CitationRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence_id: str


class ModelAnswer(BaseModel):
    """The structured output schema the model must return."""

    model_config = ConfigDict(extra="forbid")
    status: AnswerStatus
    answer: str
    citations: list[CitationRef]


ANSWER_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["answered", "insufficient_evidence", "needs_clarification"]},
        "answer": {"type": "string"},
        "citations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"evidence_id": {"type": "string"}},
                "required": ["evidence_id"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["status", "answer", "citations"],
    "additionalProperties": False,
}


@dataclass
class ValidationOutcome:
    ok: bool
    problem: str | None = None
    cited_ids: list[str] = field(default_factory=list)


def parse_model_answer(raw: str) -> ModelAnswer:
    """Raises ValueError for malformed JSON or schema violations."""
    try:
        return ModelAnswer.model_validate_json(raw)
    except ValidationError as exc:
        raise ValueError(f"schema violation: {exc.error_count()} error(s)") from exc


def validate_answer(answer: ModelAnswer, evidence_ids: list[str], evidence_texts: list[str]) -> ValidationOutcome:
    known = set(evidence_ids)
    if not answer.answer.strip():
        return ValidationOutcome(False, "EMPTY_ANSWER")
    markers = MARKER_RE.findall(answer.answer)
    strict_spans = {m.span() for m in MARKER_RE.finditer(answer.answer)}
    for loose in LOOSE_MARKER_RE.finditer(answer.answer):
        if loose.span() not in strict_spans:
            return ValidationOutcome(False, "MALFORMED_MARKER")
    cited = [ref.evidence_id for ref in answer.citations]
    if len(set(cited)) != len(cited):
        return ValidationOutcome(False, "DUPLICATE_CITATION")
    unknown = (set(markers) | set(cited)) - known
    if unknown:
        return ValidationOutcome(False, "UNKNOWN_EVIDENCE_ID")
    if set(markers) != set(cited):
        return ValidationOutcome(False, "MARKER_MISMATCH")
    if answer.status == "answered" and not cited:
        return ValidationOutcome(False, "MISSING_CITATION")
    # Never trust a generated URL: any URL must appear verbatim in the supplied evidence.
    corpus = "\n".join(evidence_texts)
    for url in URL_RE.findall(answer.answer):
        if url.rstrip(".,;:") not in corpus:
            return ValidationOutcome(False, "UNSUPPORTED_URL")
    ordered = sorted(set(cited), key=lambda label: int(label[1:]))
    return ValidationOutcome(True, cited_ids=ordered)
