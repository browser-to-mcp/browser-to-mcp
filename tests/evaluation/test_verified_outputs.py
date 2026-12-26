"""The grader has independent answers even when a tool reports success."""

from types import SimpleNamespace

import pytest

from browser_to_mcp.evaluation.models import ExpectedError, ExpectedOutputs
from browser_to_mcp.evaluation.service import _score
from browser_to_mcp.structured_outputs import OutputValidationError
from browser_to_mcp.verification.accuracy import verify_inventory
from browser_to_mcp.verification.completeness import Verification


def test_matching_partial_output_cannot_publish_as_a_count_success():
    expected = {"books": [{"title": "One"}]}
    case = SimpleNamespace(expected=ExpectedOutputs(outcome="outputs", outputs=expected))
    report = Verification(
        stage="execution",
        scope="count",
        requested_count=20,
        inspected=1,
        valid_matches=1,
        unique_records=1,
        returned=1,
        conflicts=0,
        stop_reason="page_limit",
        evidence="limit",
        request_satisfied=False,
        source_exhausted=False,
        method="playwright",
        duration_seconds=0.1,
    )
    trace = SimpleNamespace(
        status="completed", error=None, outputs=expected, verification={"books": report}
    )
    assert _score(case, trace, "controlled")[0] == "failed"
    trace.verification["books"] = report.model_copy(
        update={"stage": "preview", "evidence": "preview_only", "request_satisfied": None}
    )
    assert _score(case, trace, "controlled")[0] == "failed"


def test_failed_preview_cannot_pass_even_when_a_refusal_was_expected():
    refusal = ExpectedError(outcome="error", category="permission", path="steps.open")
    case = SimpleNamespace(expected=refusal)
    report = Verification(
        stage="preview",
        scope="first_page",
        returned=0,
        stop_reason="blocked",
        evidence="unknown",
        request_satisfied=None,
        source_exhausted=None,
        method="playwright",
        duration_seconds=0.1,
    )
    trace = SimpleNamespace(
        status="failed", error=refusal, outputs={}, verification={"books": report}
    )
    assert _score(case, trace, "controlled")[0] == "failed"
    trace.verification["books"] = report.model_copy(update={"stage": "execution"})
    assert _score(case, trace, "controlled")[0] == "passed"


def test_verified_ranking_uses_inclusive_filters_and_both_tie_breakers():
    def book(key, price, rating, stock):
        return dict(upc=key, price_incl_tax=price, rating=rating, stock=stock)

    rows = [
        book("c", 30.0, 4, 10),
        book("b", 30.0, 5, 10),
        book("a", 30.0, 5, 10),
        book("d", 30.01, 5, 10),
        book("e", 20.0, 3, 20),
        book("f", 15.0, 5, 9),
        book("g", 12.50, 4, 10),
    ]
    inputs = dict(max_price=30.0, min_rating=4, min_stock=10)
    correct = [rows[6], rows[2], rows[1], rows[0]]
    report = dict(
        result=rows,
        filtered=correct,
        collection=dict(complete=True, stop_reason="end", unique_upcs=7),
    )
    verify_inventory(report, inputs)
    for invalid in [
        correct[::-1],
        correct[:2],
        [*correct, rows[3]],
        [*correct, rows[4]],
        [*correct, rows[5]],
        [*correct[:3], rows[0] | {"rating": True}],
    ]:
        with pytest.raises(OutputValidationError):
            verify_inventory(report | {"filtered": invalid}, inputs)
