from app.services.ingestion import CrawlSummary, PageRecord
from app.services.publishing import evaluate_publication

SEED = "http://clinic.fixture.test/"


def summary(*records: PageRecord, warnings=None) -> CrawlSummary:
    return CrawlSummary(seed_url=SEED, records=list(records), counters={}, coverage={}, warnings=warnings or [])


def rec(url: str, outcome: str = "imported", depth: int = 1, code: str | None = None) -> PageRecord:
    return PageRecord(canonical_url=url, original_url=url, depth=depth, outcome=outcome, error_code=code)


def test_initial_import_publishes_when_seed_and_a_page_imported():
    decision = evaluate_publication(summary(rec(SEED, depth=0), rec(SEED + "hours")), None)
    assert decision.publish and decision.final_stage == "succeeded"


def test_initial_import_with_partial_failures_is_ready_with_warnings():
    decision = evaluate_publication(
        summary(rec(SEED, depth=0), rec(SEED + "broken", "transient_failed", code="HTTP_500"),
                warnings=[{"code": "PAGES_FAILED", "count": 1}]),
        None,
    )
    assert decision.publish and decision.final_stage == "succeeded_with_warnings"


def test_initial_import_fails_without_seed():
    decision = evaluate_publication(summary(rec(SEED, "transient_failed", depth=0, code="TIMEOUT")), None)
    assert not decision.publish
    assert decision.error_code == "SEED_FAILED"


def test_refresh_with_transient_failure_of_known_page_keeps_previous_version():
    previous = {SEED: 0, SEED + "hours": 1}
    decision = evaluate_publication(
        summary(rec(SEED, depth=0), rec(SEED + "hours", "transient_failed", code="HTTP_503")), previous
    )
    assert not decision.publish
    assert decision.error_code == "REFRESH_INCOMPLETE"
    unreconciled = next(w for w in decision.warnings if w["code"] == "COVERAGE_UNRECONCILED")
    assert unreconciled["pages"] == [{"url": SEED + "hours", "reason": "HTTP_503"}]


def test_refresh_retires_confirmed_gone_pages():
    previous = {SEED: 0, SEED + "hours": 1, SEED + "services/whitening": 2}
    decision = evaluate_publication(
        summary(rec(SEED, depth=0), rec(SEED + "hours"), rec(SEED + "services/whitening", "not_found", code="HTTP_410")),
        previous,
    )
    assert decision.publish
    assert decision.retired_urls == [SEED + "services/whitening"]
    assert decision.final_stage == "succeeded_with_warnings"


def test_refresh_fails_when_known_page_was_not_rechecked():
    previous = {SEED: 0, SEED + "hours": 1}
    decision = evaluate_publication(summary(rec(SEED, depth=0), rec(SEED + "hours", "truncated", code="PAGE_LIMIT")), previous)
    assert not decision.publish
    previous = {SEED: 0, SEED + "faq": 1}
    decision = evaluate_publication(summary(rec(SEED, depth=0)), previous)
    assert not decision.publish
    assert decision.warnings[-1]["pages"] == [{"url": SEED + "faq", "reason": "NOT_RECHECKED"}]


def test_refresh_new_page_failure_is_only_a_warning():
    previous = {SEED: 0}
    decision = evaluate_publication(
        summary(rec(SEED, depth=0), rec(SEED + "new", "http_error", code="HTTP_403"),
                warnings=[{"code": "PAGES_FAILED", "count": 1}]),
        previous,
    )
    assert decision.publish and decision.final_stage == "succeeded_with_warnings"


def test_refresh_fails_if_seed_fails():
    decision = evaluate_publication(summary(rec(SEED, "transient_failed", depth=0, code="HTTP_503")), {SEED: 0})
    assert not decision.publish and decision.error_code == "REFRESH_SEED_FAILED"
