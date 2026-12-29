"""Compare one disposable MCP first-page read with the pilot's independent answer key."""

import argparse
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from browser_to_mcp.evaluation.service import read_json
from browser_to_mcp.jobs.models import BuildReport, Retrieval
from browser_to_mcp.verification.completeness import Verification

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "catalogs"
CASES = {
    "books": ("shared-books-2026-11-01", "travel"),
    "laptops": ("shared-laptops-2026-11-01", "laptops"),
    "clothing": ("shared-clothing-2026-11-02", "limited"),
}


def answers(site):
    directory, case = CASES[site]
    plan = read_json(FIXTURES / directory / "plan.json")
    (match,) = (row for row in plan["cases"] if row["id"] == case)
    return match["expected"]["outputs"]["result"]


class Execution(BaseModel):
    status: Literal["completed"]
    result: list[dict[str, str]]
    verified_count: int
    stop_reason: Literal["first_page"]
    batches_read: int
    verification: Verification


class FirstPage(BaseModel):
    # Read only the public fields we need. Never copy a job ID, raw page or error into a report.
    model_config = ConfigDict(allow_inf_nan=False)
    kind: Literal["generate_workflow"]
    state: Literal["completed"]
    stage: Literal["execute_listing"]
    generation: Literal["client"]
    temporary: bool
    cancel_requested: bool
    error: None
    elapsed_seconds: float = Field(ge=0)
    usage: dict[str, int]
    retrieval: Retrieval
    report: BuildReport
    preview: dict[str, int | bool]
    execution: Execution


def compare(site, raw):
    expected = answers(site)
    count = len(expected)
    summary = {"site": site, "scope": "first_page", "expected": count, "matched": False}
    if isinstance(raw, dict) and raw.get("state") in ("failed", "cancelled"):
        return dict(summary, reason=raw["state"])
    try:
        job = FirstPage.model_validate(raw, strict=True)
    except ValueError:
        return dict(summary, reason="missing_or_invalid_execution")

    build, run = job.report, job.execution
    preview, proof = build.verification.get("result"), run.verification
    summary.update(
        elapsed_seconds=job.elapsed_seconds,
        browser_seconds=build.browser_seconds,
        worker_model_requests=job.usage.get("model_requests"),
        client_cost_microusd=None,
        returned=len(run.result),
        source_exhausted=proof.source_exhausted,
    )
    if not (
        job.temporary
        and not job.cancel_requested
        and job.retrieval.count is None
        and job.retrieval.static_only == (site != "clothing")
        and build.provider == "mcp_client"
        and build.cost_basis == "external_client"
        and job.usage.get("model_requests") == 0
        and {"schema", "policy", "compiler", "first_page_preview"} <= set(build.checks)
    ):
        return dict(summary, reason="unexpected_build")
    if not (
        preview
        and preview.stage == "preview"
        and preview.evidence == "preview_only"
        and preview.method == "playwright"
        and preview.scope == ("pages" if site == "clothing" else "first_page")
        and preview.page_limit == (10 if site == "clothing" else None)
        and preview.conflicts == 0
        and preview.stop_reason == "preview"
        and job.preview.get("partial") is True
        and job.preview.get("returned") == preview.returned == count
    ):
        return dict(summary, reason="preview_mismatch")
    if not (
        run.batches_read == 1
        and proof.stage == "execution"
        and proof.scope == "first_page"
        and proof.stop_reason == "first_page"
        and proof.evidence == "validated_rows"
        and proof.method == "playwright"
        and proof.requested_count is None
        and proof.page_limit == (1 if site == "clothing" else None)
        and (site != "clothing" or proof.source_exhausted is False)
        and proof.request_satisfied
        and proof.conflicts == 0
        and proof.inspected == proof.valid_matches == proof.unique_records == count
        and run.verified_count == proof.returned == count
    ):
        return dict(summary, reason="incomplete_verification")
    if run.result != expected:
        return dict(summary, reason="rows_or_order_changed")
    return dict(summary, matched=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", choices=CASES)
    parser.add_argument("job", type=Path, help="Private JSON object from read_build_job")
    args = parser.parse_args()
    try:
        summary = compare(args.site, read_json(args.job))
    except (OSError, ValueError, RecursionError):
        parser.error("Check the private job file and the pilot answer key.")
    print(json.dumps(summary, indent=2, allow_nan=False))
    return 0 if summary["matched"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
