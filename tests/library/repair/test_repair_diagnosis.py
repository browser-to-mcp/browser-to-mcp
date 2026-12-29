"""Synthetic replay evidence only. Untrusted values never enter the explanation."""

import json
from datetime import UTC, datetime

import pytest

from browser_to_mcp.access.detection import Navigation
from browser_to_mcp.access.diagnostics import Diagnostic
from browser_to_mcp.repair.diagnosis import diagnose, diagnose_error
from browser_to_mcp.tracing import WorkflowTrace

MISSING = "A required record field is missing or blank."
TIMEOUT = "Action 'extract_records' timed out after 10 seconds."


def trace(category="assertion", path="outputs.products.0.title", message=MISSING):
    now = datetime.now(UTC)
    return WorkflowTrace(
        status="failed",
        metadata=dict(
            run_id="private-id",
            started_at=now,
            finished_at=now,
            duration_seconds=1,
            workflow_name="private-name",
            workflow_version=1,
            manifest_digest="private-digest",
            browser_name="chromium",
            browser_version="test",
            platform="test",
            python_version="test",
            playwright_version="test",
        ),
        inputs={"q": "private-search"},
        actions=[
            dict(step_id="open", action="goto", status="completed", duration_seconds=0.5),
            dict(
                step_id="products", action="extract_records", status="failed", duration_seconds=0.5
            ),
        ],
        outputs={},
        verification={
            "products": dict(
                stage="execution",
                scope="first_page",
                returned=0,
                stop_reason="failed",
                evidence="unknown",
                request_satisfied=None,
                source_exhausted=None,
                method="playwright",
                duration_seconds=1,
            )
        },
        assertions=[],
        error=dict(category=category, path=path, message=message, screenshot_path="private.png"),
    )


def assert_reason(result, category):
    assert result["category"] == category and result["message"]
    assert result["repairable"] is (category == "layout_change")
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize(
    "message",
    [
        MISSING,
        MISSING + " Collection is incomplete.",
        "Record extraction failed: text_separator.",
        "Record extraction failed: ambiguous_cell.",
    ],
)
def test_field_failure_after_extract_or_during_validation(message):
    run = trace(message=message)
    assert_reason(diagnose(run), "layout_change")
    run.actions[-1].status = "completed"
    run.metadata.evaluation_fixture_sha256 = "private-fixture"
    assert_reason(diagnose(run), "layout_change")


def test_wrapper_timeout_needs_confirmation_and_a_successful_page_load():
    run = trace("runtime", "steps.products", TIMEOUT)
    assert_reason(diagnose(run), "temporary")
    assert_reason(diagnose(run, layout_confirmed=True), "layout_change")
    run.actions[0].status = "failed"
    assert_reason(diagnose(run, layout_confirmed=True), "temporary")
    assert_reason(
        diagnose(trace(path="outputs.products", message="Record extraction failed: results_area.")),
        "layout_change",
    )


@pytest.mark.parametrize(
    ("category", "path", "message", "expected"),
    [
        ("runtime", "steps.open", TIMEOUT, "temporary"),
        ("runtime", "steps.products", "Action 'goto' timed out after 10 seconds.", "temporary"),
        ("runtime", "steps.products", TIMEOUT + " HTTP response 503", "temporary"),
        ("runtime", "replay", "Collection was cancelled and is incomplete.", "cancelled"),
        ("permission", "steps.products", TIMEOUT, "denied"),
        ("permission", "permissions.read_profile", "private-profile", "revoked"),
        (
            "permission",
            "",
            "The selected version or approval is no longer available. Check the library.",
            "revoked",
        ),
        ("input", "inputs.q", "private-search", "invalid_input"),
        (
            "assertion",
            "outputs.products.0.title",
            "Record extraction failed: unconfirmed_empty.",
            "unknown",
        ),
        ("assertion", "outputs.products.0.title", MISSING + " private-data", "unknown"),
        (
            "assertion",
            "outputs.products.0.product_url",
            "Product link is outside its reviewed host or path, or contains a secret.",
            "denied",
        ),
        ("assertion", "outputs.other.0.title", MISSING, "unknown"),
        ("runtime", "outputs.products.0.title", MISSING, "unknown"),
    ],
)
def test_never_offer_repair_on_ambiguous_failures(category, path, message, expected):
    assert_reason(diagnose_error(category, path, message), expected)
    assert_reason(diagnose(trace(category, path, message), layout_confirmed=True), expected)


@pytest.mark.parametrize(
    ("status", "expected"), [(401, "sign_in"), (403, "denied"), (429, "denied"), (503, "temporary")]
)
def test_real_access_explanations_hide_hosts_and_refuse_repair(status, expected):
    nav = Navigation(host="private.example", status=status)
    message = Diagnostic(nav, "execution", "http_error").explain(TIMEOUT)
    category = "permission" if status != 503 else "runtime"
    assert_reason(
        diagnose(trace(category, "steps.products", message), layout_confirmed=True), expected
    )


@pytest.mark.parametrize(
    "update",
    [
        {"stage": "preview"},
        {"method": "http"},
        {"conflicts": 1},
        {"returned": 2},
        {"source_exhausted": True},
    ],
)
def test_incomplete_or_conflicting_evidence_cannot_start_repair(update):
    run = trace()
    run.verification["products"] = run.verification["products"].model_copy(update=update)
    assert_reason(diagnose(run), "unknown")


def test_only_a_verified_marker_proves_an_empty_search():
    run = trace()
    run.status, run.error, run.outputs = "completed", None, {"products": []}
    run.actions[-1].status = "completed"
    proof = run.verification["products"]
    for reason, evidence, expected in [
        ("blocked", "unknown", "denied"),
        ("failed", "unknown", "unknown"),
        ("first_page", "empty_marker", "empty"),
    ]:
        run.verification["products"] = proof.model_copy(
            update=dict(
                stop_reason=reason, evidence=evidence, request_satisfied=reason == "first_page"
            )
        )
        assert_reason(diagnose(run), expected)
    run.outputs["products"] = [{"title": "private-product"}]
    run.verification["products"] = proof.model_copy(
        update=dict(
            stop_reason="first_page", evidence="validated_rows", returned=1, request_satisfied=True
        )
    )
    assert_reason(diagnose(run), "success")
