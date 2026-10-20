"""Opt-in live checks against the real OpenAI API (paid). Skipped unless LIVE_TESTS_ENABLED=true.

Run after activation (see README "Enabling live OpenAI mode"):
    python scripts/dev.py test-live
Bounded: one embedding request and one short generation request.
"""

import os

import pytest

from app.config import Settings
from app.providers.openai_client import build_client
from app.providers.openai_embeddings import OpenAIEmbedder
from app.providers.openai_generation import OpenAIResponder
from app.services.citations import parse_model_answer, validate_answer
from app.services.search import EvidenceItem

pytestmark = pytest.mark.skipif(
    os.environ.get("LIVE_TESTS_ENABLED", "").lower() != "true",
    reason="live OpenAI tests are disabled (set LIVE_TESTS_ENABLED=true and configure OPENAI_API_KEY)",
)


@pytest.fixture(scope="module")
def settings() -> Settings:
    settings = Settings()
    if not settings.key_configured or settings.ai_mode != "openai":
        pytest.skip("requires AI_MODE=openai and OPENAI_API_KEY in the server environment")
    return settings


def test_live_embedding(settings):
    batch = OpenAIEmbedder(settings, build_client(settings)).embed(["Opening hours on Saturday"])
    assert len(batch.vectors[0]) == settings.openai_embedding_dimensions


def test_live_grounded_answer_has_valid_citations(settings):
    evidence = [
        EvidenceItem(
            label="S1", source_id="live", source_name="Live check", version_id="live", version_sequence=1,
            version_published_at=None, page_id="live", page_title="Opening hours", url="https://example.invalid/hours",
            parent_section_id="live", chunk_ids=[], heading_path=["Opening hours", "Central branch"],
            text="Live check > Opening hours > Central branch\n\n* Saturday: 09:00–13:00, by appointment only",
            excerpt="", tokens=30, expanded=False, score=1.0,
        )
    ]
    call = OpenAIResponder(settings, build_client(settings)).answer(
        "Can I come to the Central branch on Saturday without an appointment?", [], evidence
    )
    assert call.status == "completed" and not call.refusal
    answer = parse_model_answer(call.output_text)
    assert validate_answer(answer, ["S1"], [evidence[0].text]).ok
    assert "appointment" in answer.answer.lower()
