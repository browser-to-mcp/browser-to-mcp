"""Check the narrow evidence from a single reviewed title feed."""

from browser_to_mcp import listing_reads
from browser_to_mcp.listing_reads.native import eligible
from browser_to_mcp.models import Workflow
from browser_to_mcp.replay import evaluation_fixture_digest
from browser_to_mcp.structured_outputs import validate_record_output
from browser_to_mcp.tracing import WorkflowTrace
from browser_to_mcp.verification.completeness import listing_report

from .models import Case


def verified_feed(workflow: Workflow, case: Case, trace: WorkflowTrace) -> bool:
    """Use the validated draft to select the contract, never a trace's own scope label."""
    step = workflow.steps[-1]
    try:
        profile = listing_reads.lookup(workflow.steps[0].url)
    except ValueError:
        return False
    if not profile or profile.key != workflow.permissions.read_profile:
        return False
    feed = case.feed_bytes
    transport = "chromium" if eligible(profile) else "isolated_http"
    if feed is not None:
        transport = "fixture"
    if (
        trace.metadata.browser_name != "chromium"
        or trace.metadata.feed_transport != transport
        or trace.metadata.evaluation_fixture_sha256
        != evaluation_fixture_digest(case.fixture_html, feed)
        or trace.attempts
        or trace.final_method
        or any(a.pages for a in trace.actions)
        or set(trace.verification) != {step.id}
    ):
        return False
    empty_case = "zero_results" in case.covers
    # A restricted page must not trigger a second read, even while checking saved evidence.
    titles = None
    if feed is not None and (trace.status == "completed" or empty_case):
        try:
            titles, _ = profile.batch(feed, 0)
        except (KeyError, TypeError, ValueError):
            return False
    if trace.status == "failed":
        return _verified_refusal(workflow, trace, empty_case, titles)
    if empty_case or (
        [(a.step_id, a.action, a.status) for a in trace.actions]
        != [(s.id, s.action, "completed") for s in workflow.steps]
        or [(a.assertion_id, a.assertion, a.field, a.status) for a in trace.assertions]
        != [(s.id, s.assertion, s.field, "passed") for s in workflow.success]
    ):
        return False
    return _verified_titles(workflow, trace, profile.batch_size, titles)


def _verified_refusal(workflow, trace, empty_case, titles):
    step = workflow.steps[-1]
    report = trace.verification[step.id]
    if (
        report.scope != "feed"
        or report.evidence != "unknown"
        or report.returned
        or report.request_satisfied is not None
        or report.source_exhausted is not None
        or not trace.actions
    ):
        return False
    if not empty_case:
        return True
    # Only a fully parsed empty feed has an inspected count of zero.
    return (
        not titles
        and trace.error is not None
        and trace.error.category == "permission"
        and trace.error.path == f"steps.{step.id}"
        and report.stop_reason == "blocked"
        and report.inspected == 0
        and [(a.step_id, a.status) for a in trace.actions]
        == [(workflow.steps[0].id, "completed"), (step.id, "failed")]
    )


def _verified_titles(workflow, trace, batch_size, titles):
    step = workflow.steps[-1]
    report = trace.verification[step.id]
    output = workflow.outputs[step.id]
    rows = trace.outputs.get(step.id)
    inspected = report.inspected
    if (
        not isinstance(rows, list)
        or not rows
        or any(
            not isinstance(row, dict)
            or not isinstance(row.get("title"), str)
            or not row["title"]
            or row["title"] != " ".join(row["title"].split())
            for row in rows
        )
        or inspected is None
        or not len(rows) <= inspected <= min(batch_size, output.max_items)
        or (step.record.duplicates != "deduplicate" and len(rows) != inspected)
    ):
        return False

    # Reapply conversion and duplicate rules. An offline case also has the original batch.
    raw = rows
    try:
        if titles is not None:
            if len(titles) != inspected:
                return False
            raw = [{"title": title} for title in titles]
        if validate_record_output(raw, output, step.record, f"outputs.{step.id}") != rows:
            return False
    except ValueError:
        return False
    return report == listing_report(
        step=step,
        inputs={},
        inspected=inspected,
        returned=len(rows),
        unique=len(rows) if step.record.duplicates != "keep" else None,
        reason="feed_only",
        seconds=report.duration_seconds,
    )
