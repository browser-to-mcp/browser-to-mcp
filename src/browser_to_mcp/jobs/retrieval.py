"""Managed listing requests. Retention is independent of the allowed page operations."""

from time import monotonic

from browser_to_mcp import listing_reads
from browser_to_mcp.builder.contracts import check_task
from browser_to_mcp.operations.details import DetailLimit, enrich
from browser_to_mcp.paging import collect_pages
from browser_to_mcp.records import RecordExtractionError, extract_records
from browser_to_mcp.structured_outputs import (
    MissingField,
    OutputValidationError,
    validate_record_output,
)
from browser_to_mcp.verification.completeness import listing_report

from .models import JobError, Retrieval


def prepare_listing(task, generation: str, request: Retrieval):
    if generation != "client" or not isinstance(task, dict):
        raise JobError("invalid_retrieval")
    task = {"shape": "array", **task}
    if request.count and not task.get("unique_by"):
        fields = task.get("fields")
        if isinstance(fields, dict) and len(fields) == 1:
            task["unique_by"] = next(iter(fields))
    infer = bool(
        request.count
        and task.get("unique_by")
        and not request.static_only
        and not task.get("feed_only")
        and "paging_mode" not in task
        and "max_pages" not in task
        and not task.get("frame_reads")
        and not task.get("resource_hosts")
    )
    # Resolve the feed before validating filters, which require a paged contract.
    if infer and not task.get("details"):
        try:
            profile = listing_reads.lookup(task.get("start_url"))
        except ValueError:
            raise JobError("invalid_task") from None
        if profile:
            task["paging_mode"] = "scroll"
            task.setdefault("read_profile", profile.key)
            infer = False
    checked, data = check_task(task, automatic=not request.static_only)
    if checked.details and request.count and request.count > checked.details.max_visits:
        raise JobError("detail_limit")
    if (
        checked.shape != "array"
        or checked.inventory
        or checked.inputs
        or (request.count and request.count > checked.max_items)
        or (
            request.static_only
            and (
                checked.frame_reads
                or checked.read_profile
                or checked.resource_hosts
                or checked.max_pages != 1
            )
        )
    ):
        raise JobError("invalid_retrieval")
    return checked, data, infer


def static_retrieval(job):
    """Only an explicit retrieval can set the saved HTML-only restriction."""
    return bool(job.get("retrieval") and job["retrieval"]["static_only"])


def static_read(job):
    # Legacy preview-only jobs also disable scripts, but never save a workflow.
    if not job.get("retrieval"):
        return job.get("temporary", False)
    return static_retrieval(job)


async def execute_listing(page, workflow, *, count, boundary, check_boundary, groups, context):
    """Run the compiled listing on the protected document that just passed preview."""
    started = monotonic()
    step = workflow.steps[-1]
    output = step.record.listing_output(workflow.outputs[step.id])
    evidence = []
    if workflow.permissions.feed_only:
        # Revalidate this document and the one approved response. Never send a second GET.
        rows = await boundary.reads.verified_titles(boundary)
        inspected = len(rows)
        reason = "feed_only"
    elif step.paging:
        job = context.store.internal(context.job_id)
        remaining = job["budgets"]["browser_actions"] - job["usage"]["browser_actions"]
        limit = min(step.paging.max_pages, remaining + 1) if count else 1
        if boundary.reads:
            limit = min(limit, boundary.reads.limit)
        rows, status = await collect_pages(
            page,
            step,
            output,
            workflow.permissions.allowed_domains,
            check_boundary,
            evidence,
            limit=limit,
            count=count,
            expect_document=boundary.expect_document,
            reads=boundary.reads,
            frames=boundary.frames,
            check_access=boundary.check_access,
            before_advance=lambda: context.store.reserve(context.job_id, browser_actions=1),
            sampled_groups=groups,
        )
        reason = status["stop_reason"]
        if not count and reason == "page_limit":
            reason = "first_page"
        inspected = sum(batch.rows_read for batch in evidence)
        unique = evidence[-1].unique_seen
    else:
        rows = await extract_records(
            page,
            step,
            output,
            sampled_groups=groups,
            frames=boundary.frames,
            initial=boundary.initial_list,
        )
        if boundary.reads and not boundary.reads.covers(rows, step.record.fields):
            raise JobError("listing_incomplete")
        inspected = len(rows)
        unique = None
        reason = "first_page"

    result = validate_record_output(rows, output, step.record, f"outputs.{step.id}")
    if not step.paging:
        unique = len(result)
        if count and len(result) >= count:
            result = result[:count]
            if not workflow.permissions.feed_only:
                reason = "requested_count"

    if workflow.details:
        try:
            result = await enrich(
                page,
                boundary,
                workflow,
                result,
                check_boundary,
                charge=lambda: context.store.reserve(context.job_id, browser_actions=1),
            )
        except DetailLimit:
            raise JobError("detail_limit") from None
        except MissingField:
            raise JobError("detail_missing") from None
        except RecordExtractionError as error:
            if error.code in {"cell_limit", "byte_limit"}:
                raise JobError("detail_limit") from None
            raise JobError("detail_unavailable") from None
        except OutputValidationError:
            raise JobError("detail_unavailable") from None
    if boundary.incomplete_reason or (boundary.frames and boundary.frames.partial):
        if not result:
            raise JobError("listing_incomplete")
        reason = "blocked"
    report = listing_report(
        step=step,
        inputs={},
        requested_count=count,
        first_batch=count is None,
        inspected=inspected,
        returned=len(result),
        reason=reason,
        seconds=monotonic() - started,
        unique=unique,
        matched=evidence[-1].valid_matches if evidence else None,
    )
    if step.paging:
        report = report.model_copy(update={"page_limit": limit})
    return {
        "status": "completed" if report.request_satisfied else "partial",
        "result": result,
        "verified_count": len(result),
        "stop_reason": reason,
        "batches_read": len(evidence) or 1,
        "verification": report.model_dump(),
    }
