import uuid

import pytest

from app.providers.mock_responder import EXTRACTIVE_PREFIX, SCRIPTED_PREFIX, extractive_answer, scripted_answer
from app.providers.openai_generation import HistoryTurn
from app.services.citations import ModelAnswer, parse_model_answer, validate_answer
from app.services.rewrite import expand_plurals, mock_rewrite, needs_rewrite
from app.services.search import EvidenceItem, reciprocal_rank_fusion


def evidence(label: str, text: str, path: str = "/hours") -> EvidenceItem:
    return EvidenceItem(
        label=label, source_id="s", source_name="Clinic", version_id="v", version_sequence=1,
        version_published_at=None, page_id="p", page_title="Opening hours", url=f"http://clinic.fixture.test{path}",
        parent_section_id="ps", chunk_ids=["c"], heading_path=["Opening hours"], text=text, excerpt=text[:50],
        tokens=10, expanded=False, score=0.1,
    )


EVIDENCE = [
    evidence("S1", "Clinic > Opening hours > Central branch\n\n* Monday–Friday: 08:00–20:00\n* Saturday: 09:00–13:00, by appointment only\n* Sunday: closed"),
    evidence("S2", "Clinic > How to book\n\nAppointments are booked through reception.", path="/booking"),
]
IDS = [e.label for e in EVIDENCE]
TEXTS = [e.text for e in EVIDENCE]


def answer(status="answered", text="Central closes at 20:00 on Friday. [S1]", cites=("S1",)):
    return ModelAnswer(status=status, answer=text, citations=[{"evidence_id": c} for c in cites])


@pytest.mark.parametrize(
    "model_answer,problem",
    [
        (answer(text="Closes at 20:00. [S9]", cites=("S9",)), "UNKNOWN_EVIDENCE_ID"),
        (answer(text="Closes at 20:00. [S1]", cites=("S2",)), "MARKER_MISMATCH"),
        (answer(text="Closes at 20:00.", cites=("S1",)), "MARKER_MISMATCH"),
        (answer(text="Closes at 20:00.", cites=()), "MISSING_CITATION"),
        (answer(text="Closes at 20:00 [Source 1].", cites=()), "MALFORMED_MARKER"),
        (answer(text="See https://evil.example/hours [S1]"), "UNSUPPORTED_URL"),
        (answer(text="Closes at 20:00 [S1] [S1]", cites=("S1", "S1")), "DUPLICATE_CITATION"),
        (answer(text="   ", cites=()), "EMPTY_ANSWER"),
    ],
)
def test_citation_validation_rejects_bad_output(model_answer, problem):
    outcome = validate_answer(model_answer, IDS, TEXTS)
    assert not outcome.ok and outcome.problem == problem


def test_valid_answer_and_valid_abstention():
    assert validate_answer(answer(), IDS, TEXTS).cited_ids == ["S1"]
    abstain = ModelAnswer(status="insufficient_evidence", answer="The website does not say.", citations=[])
    assert validate_answer(abstain, IDS, TEXTS).ok
    clarify = ModelAnswer(status="needs_clarification", answer="Which branch?", citations=[])
    assert validate_answer(clarify, IDS, TEXTS).ok


def test_parse_model_answer_rejects_malformed_json_and_schema_violations():
    with pytest.raises(ValueError):
        parse_model_answer("not json")
    with pytest.raises(ValueError):
        parse_model_answer('{"status": "maybe", "answer": "x", "citations": []}')
    with pytest.raises(ValueError):
        parse_model_answer('{"status": "answered", "answer": "x", "citations": [], "url": "http://x"}')
    parsed = parse_model_answer('{"status": "answered", "answer": "x [S1]", "citations": [{"evidence_id": "S1"}]}')
    assert parsed.citations[0].evidence_id == "S1"


def test_extractive_answer_quotes_matching_lines_with_citations():
    result = extractive_answer("When does Central close on Friday?", EVIDENCE)
    assert result.status == "answered"
    assert result.answer.startswith(EXTRACTIVE_PREFIX)
    assert "Monday–Friday: 08:00–20:00 [S1]" in result.answer
    assert validate_answer(result, IDS, TEXTS).ok


def test_extractive_answer_abstains_without_overlap():
    result = extractive_answer("Do you sell bicycles?", EVIDENCE)
    assert result.status == "insufficient_evidence" and result.citations == []


def test_scripted_answers_cover_demo_boundaries():
    insurance = scripted_answer("Does my insurance cover cleaning?", EVIDENCE)
    assert insurance.status == "insufficient_evidence" and insurance.answer.startswith(SCRIPTED_PREFIX)
    booking = scripted_answer("Can you book me a cleaning this Saturday?", EVIDENCE)
    assert booking.status == "answered" and "can't book" in booking.answer and booking.citations[0].evidence_id == "S2"
    weekend = scripted_answer("What are your weekend hours?", EVIDENCE)
    assert weekend.status == "needs_clarification"
    assert scripted_answer("What are Central's weekend hours?", EVIDENCE) is None
    assert scripted_answer("When does Central close on Friday?", EVIDENCE) is None


def test_follow_up_detection_and_mock_rewrite():
    history = [HistoryTurn("user", "When does Central close on Friday?"), HistoryTurn("assistant", "At 20:00 [S1]")]
    assert needs_rewrite("And Sundays?", history)
    assert needs_rewrite("Is it open then?", history)
    assert not needs_rewrite("And Sundays?", [])
    assert not needs_rewrite("What are the prices for teeth whitening at Central?", history)
    rewritten = mock_rewrite("And Sundays?", history)
    assert rewritten.used and rewritten.search_query == "When does Central close on Friday? And Sundays?"


def test_plural_expansion_for_unstemmed_search():
    assert expand_plurals("And Sundays?") == "And Sundays? Sunday"
    assert expand_plurals("address") == "address"


def test_rrf_is_deterministic_and_rewards_agreement():
    a, b, c, d = (uuid.UUID(int=i) for i in range(1, 5))
    fused = reciprocal_rank_fusion([[a, b, c], [b, d]], k=60)
    assert [cid for cid, _ in fused][0] == b  # in both lists
    tie = reciprocal_rank_fusion([[a], [c]], k=60)
    assert [cid for cid, _ in tie] == [a, c]  # equal scores and ranks -> id order
