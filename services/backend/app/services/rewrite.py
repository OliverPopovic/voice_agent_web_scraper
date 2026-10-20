"""Follow-up handling: turn a context-dependent message into a standalone search query.

The rewritten text is used only for retrieval; the original question is what gets answered.
Mock mode uses a deterministic rule (documented in docs/DECISIONS.md); live mode makes one
small structured OpenAI call, and only when the message contains referential cues.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.providers.openai_generation import HistoryTurn, OpenAIResponder

_WORD_RE = re.compile(r"\w+", re.UNICODE)
_REFERENTIAL_WORDS = {
    "it", "its", "that", "this", "those", "these", "there", "they", "them", "then", "same", "one", "ones",
    "he", "she", "him", "her", "former", "latter", "else",
}
_REFERENTIAL_STARTS = ("and ", "what about", "how about", "also ", "but ", "or ", "same ", "and?")


@dataclass
class RewriteResult:
    search_query: str
    used: bool
    strategy: str  # none | mock_rule | openai
    latency_ms: int = 0
    request_ids: list[str] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)


def needs_rewrite(question: str, history: list[HistoryTurn]) -> bool:
    if not any(turn.role == "user" for turn in history):
        return False
    lowered = question.strip().casefold()
    words = [w.casefold() for w in _WORD_RE.findall(question)]
    if len(words) <= 3:
        return True
    if lowered.startswith(_REFERENTIAL_STARTS):
        return True
    return any(word in _REFERENTIAL_WORDS for word in words)


def expand_plurals(query: str) -> str:
    """Add singular forms (sundays -> sunday) because the `simple` text config does not stem."""
    extra = [w[:-1] for w in _WORD_RE.findall(query) if len(w) > 4 and w.lower().endswith("s") and not w.lower().endswith("ss")]
    return f"{query} {' '.join(extra)}" if extra else query


def mock_rewrite(question: str, history: list[HistoryTurn]) -> RewriteResult:
    if not needs_rewrite(question, history):
        return RewriteResult(search_query=question, used=False, strategy="none")
    previous = next((turn.text for turn in reversed(history) if turn.role == "user"), "")
    return RewriteResult(search_query=f"{previous} {question}".strip(), used=True, strategy="mock_rule")


def live_rewrite(question: str, history: list[HistoryTurn], responder: OpenAIResponder) -> RewriteResult:
    if not needs_rewrite(question, history):
        return RewriteResult(search_query=question, used=False, strategy="none")
    call = responder.rewrite(question, history)
    query = question
    if call.status == "completed" and not call.refusal:
        try:
            candidate = str(json.loads(call.output_text).get("standalone_query", "")).strip()
            if candidate:
                query = candidate[:1000]
        except (ValueError, AttributeError):
            pass  # fall back to the original question for retrieval; never invent
    return RewriteResult(
        search_query=query,
        used=query != question,
        strategy="openai",
        latency_ms=call.latency_ms,
        request_ids=[call.request_id] if call.request_id else [],
        usage=call.usage,
    )
