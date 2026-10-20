"""`generate_answer` — mock or OpenAI generation with server-side citation validation.

Live mode retries malformed/invalid output at most once and then fails explicitly with
INVALID_MODEL_OUTPUT. It never strips invalid citations to present unsupported text, and it
never falls back to mock responses.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.config import Settings
from app.errors import AppError
from app.providers.mock_responder import extractive_answer, scripted_answer
from app.providers.openai_client import build_client
from app.providers.openai_generation import HistoryTurn, OpenAIResponder
from app.services.citations import ModelAnswer, parse_model_answer, validate_answer
from app.services.search import EvidenceItem


@dataclass
class GenerationTrace:
    """Observable provider metadata, collected even when generation fails."""

    model_id: str | None = None
    request_ids: list[str] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    attempts: int = 0
    problems: list[str] = field(default_factory=list)
    latency_ms: int = 0

    def add_usage(self, usage: dict[str, Any]) -> None:
        for key, value in usage.items():
            if isinstance(value, int):
                self.usage[key] = self.usage.get(key, 0) + value


@dataclass
class GenerationResult:
    status: str
    answer: str
    cited_ids: list[str]
    strategy: str  # extractive | scripted | openai


def _validated(answer: ModelAnswer, evidence: list[EvidenceItem]) -> list[str] | str:
    outcome = validate_answer(answer, [e.label for e in evidence], [e.text for e in evidence])
    return outcome.cited_ids if outcome.ok else (outcome.problem or "INVALID")


def generate_mock(
    question: str,
    evidence: list[EvidenceItem],
    settings: Settings,
    trace: GenerationTrace,
    search_query: str | None = None,
) -> GenerationResult:
    trace.model_id = "mock"
    strategy = "extractive"
    answer = scripted_answer(question, evidence) if settings.mock_scripted_fixtures else None
    if answer is not None:
        strategy = "scripted"
    else:
        answer = extractive_answer(question, evidence, context_query=search_query)
    checked = _validated(answer, evidence)
    if isinstance(checked, str):  # a bug in the mock responder; never deliver it
        raise AppError("INVALID_MODEL_OUTPUT", f"Mock output failed validation ({checked}).", 500)
    return GenerationResult(answer.status, answer.answer, checked, strategy)


def generate_live(
    question: str,
    history: list[HistoryTurn],
    evidence: list[EvidenceItem],
    settings: Settings,
    trace: GenerationTrace,
    responder: OpenAIResponder | None = None,
) -> GenerationResult:
    responder = responder or OpenAIResponder(settings, build_client(settings))
    for _ in range(2):  # first attempt + one retry for malformed/invalid output
        trace.attempts += 1
        call = responder.answer(question, history, evidence)
        trace.model_id = call.model
        trace.latency_ms += call.latency_ms
        trace.add_usage(call.usage)
        if call.request_id:
            trace.request_ids.append(call.request_id)
        if call.refusal:
            raise AppError("PROVIDER_REFUSED", "The model declined to answer this request.", 502)
        if call.status == "failed":
            raise AppError("PROVIDER_UNAVAILABLE", "The model response failed.", 502, retryable=True)
        if call.status == "incomplete":
            trace.problems.append(f"INCOMPLETE:{call.incomplete_reason or 'unknown'}")
            continue
        try:
            parsed = parse_model_answer(call.output_text)
        except ValueError:
            trace.problems.append("MALFORMED_OUTPUT")
            continue
        checked = _validated(parsed, evidence)
        if isinstance(checked, str):
            trace.problems.append(checked)
            continue
        return GenerationResult(parsed.status, parsed.answer, checked, "openai")
    raise AppError(
        "INVALID_MODEL_OUTPUT",
        "The model's answer failed validation twice, so it was not shown.",
        502,
        retryable=True,
        details={"problems": trace.problems},
    )


def generate_answer(
    question: str,
    history: list[HistoryTurn],
    evidence: list[EvidenceItem],
    settings: Settings,
    trace: GenerationTrace,
    *,
    responder: OpenAIResponder | None = None,
    search_query: str | None = None,
) -> GenerationResult:
    if settings.ai_mode == "mock":
        return generate_mock(question, evidence, settings, trace, search_query)
    return generate_live(question, history, evidence, settings, trace, responder)
