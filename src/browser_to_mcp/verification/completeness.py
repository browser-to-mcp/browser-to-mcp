"""Scope evidence for verified records. Never infer catalogue exhaustion from a count."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from browser_to_mcp.models import Workflow
from browser_to_mcp.observation.frames import MAX_FRAMES, FrameNotice


class Verification(BaseModel):
    """Value-free metadata. Unknown counts and coverage are represented by null."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    frames: list[FrameNotice] = Field(
        default_factory=list, max_length=MAX_FRAMES, exclude_if=lambda items: not items
    )
    stage: Literal["preview", "execution"]
    scope: Literal["first_page", "count", "pages", "inventory", "item", "feed"]
    requested_count: int | None = Field(default=None, ge=1)
    page_limit: int | None = Field(default=None, ge=1)
    inspected: int | None = Field(default=None, ge=0)
    valid_matches: int | None = Field(default=None, ge=0)
    unique_records: int | None = Field(default=None, ge=0)
    conflicts: int | None = Field(default=None, ge=0)
    returned: int = Field(ge=0)
    stop_reason: Literal[
        "preview",
        "first_page",
        "feed_only",
        "end",
        "requested_count",
        "page_limit",
        "record_limit",
        "blocked",
        "failed",
        "stalled",
        "source_changed",
        "ambiguous",
        "deadline",
        "conflict",
        "cancelled",
        "item",
    ]
    evidence: Literal[
        "preview_only",
        "empty_marker",
        "validated_rows",
        "feed_order",
        "end_marker",
        "reviewed_count",
        "limit",
        "inventory",
        "unknown",
    ]
    request_satisfied: bool | None
    source_exhausted: bool | None
    method: Literal["playwright", "http"]
    duration_seconds: float = Field(ge=0, allow_inf_nan=False)


def as_preview(reports: dict[str, Verification]) -> dict[str, Verification]:
    """An explicit dashboard draft run still carries no publication evidence."""
    return {
        key: value.model_copy(
            update={
                "stage": "preview",
                "frames": [n.model_copy(update={"stage": "preview"}) for n in value.frames],
                "evidence": "preview_only",
                "stop_reason": "preview",
                "request_satisfied": None,
                "source_exhausted": None,
            }
        )
        for key, value in reports.items()
    }


def metadata(reports: dict[str, Verification]) -> dict:
    if not reports:
        return {}
    return {"verification": {key: report.model_dump() for key, report in reports.items()}}


def _scope(step, inputs, *, item=False):
    paging = step.paging
    count = inputs.get("count") if paging and (paging.mode or paging.continuation) else None
    pages = None
    if paging:
        pages = inputs.get(paging.max_pages_input, paging.max_pages)
    scope = "item" if item else "first_page"
    if count is not None:
        scope = "count"
    elif paging and not (paging.mode or paging.continuation):
        scope = "pages"

    return scope, count, pages


def listing_report(
    *,
    step,
    inputs,
    inspected,
    returned,
    reason,
    seconds,
    unique=None,
    matched=None,
    preview=False,
    method="playwright",
    item=False,
    requested_count=None,
    first_batch=False,
) -> Verification:
    scope, count, pages = _scope(step, inputs, item=item)
    if requested_count is not None:
        scope, count = "count", requested_count
    elif first_batch:
        scope = "first_page"
    exhausted = reason == "end"
    if preview:
        evidence, satisfied, exhausted = "preview_only", None, None
    elif reason == "feed_only":
        scope, evidence, satisfied, exhausted = "feed", "feed_order", False, None
    elif reason == "blocked":
        evidence, satisfied, exhausted = "validated_rows", False, None
    elif reason == "record_limit":
        evidence, satisfied = "limit", False
    elif reason == "page_limit":
        evidence = "limit"
        satisfied = scope == "pages" and step.paging.max_pages_input in inputs
    elif reason == "requested_count":
        evidence, satisfied = "reviewed_count", count is not None and returned == count
    elif exhausted:
        evidence = "empty_marker" if not inspected else "end_marker"
        satisfied = count is None or returned >= count
    else:
        evidence = "validated_rows" if inspected else "empty_marker"
        satisfied = scope in {"first_page", "item"}
        exhausted = False if step.paging else None

    return Verification(
        stage="preview" if preview else "execution",
        scope=scope,
        requested_count=count,
        page_limit=pages,
        inspected=inspected,
        valid_matches=inspected if matched is None else matched,
        unique_records=unique,
        returned=returned,
        conflicts=0 if unique is not None else None,
        stop_reason="preview" if preview else reason,
        evidence=evidence,
        request_satisfied=satisfied,
        source_exhausted=exhausted,
        duration_seconds=seconds,
        method=method,
    )


def replay_reports(
    workflow: Workflow,
    inputs,
    outputs,
    actions,
    seconds,
    method,
    frames=(),
    *,
    blocked=False,
    http_inspected=None,
):
    if workflow.http_listing:
        # Only this one response was checked. The endpoint may have more pages.
        name, rows = next(iter(outputs.items()))
        inspected = len(rows) if http_inspected is None else http_inspected
        projection = workflow.http.projection
        checked = projection is not None and projection.duplicates != "keep"
        return {
            name: Verification(
                stage="execution",
                scope="first_page",
                inspected=inspected,
                valid_matches=inspected,
                unique_records=len(rows) if checked else None,
                conflicts=0 if checked else None,
                returned=len(rows),
                stop_reason="first_page",
                evidence="validated_rows",
                request_satisfied=True,
                source_exhausted=None,
                method="http",
                duration_seconds=seconds,
            )
        }
    if workflow.inventory:
        status = outputs["collection"]
        return {
            "filtered": Verification(
                stage="execution",
                scope="inventory",
                inspected=status["listing_rows"],
                valid_matches=len(outputs["filtered"]),
                unique_records=status["unique_upcs"],
                returned=len(outputs["filtered"]),
                conflicts=0,
                stop_reason="end",
                evidence="inventory",
                request_satisfied=True,
                source_exhausted=True,
                method=method,
                duration_seconds=seconds,
            )
        }

    reports = {}
    by_id = {action.step_id: action for action in actions}
    for step in workflow.steps:
        if not step.record or step.id not in outputs:
            continue
        action = by_id.get(step.id)
        records = outputs[step.id]
        item = not isinstance(records, list)
        count = 1 if item else len(records)
        inspected = action.rows_read if action and action.rows_read is not None else count
        reason = "item" if item else "first_page"
        if workflow.permissions.feed_only:
            reason = "feed_only"
        unique = count if step.record.duplicates != "keep" else None
        if step.paging:
            reason = outputs[step.paging.status_output]["stop_reason"]
            pages = [p for p in action.pages if p.row_index is None]
            inspected = sum(p.rows_read for p in pages)
            unique = pages[-1].unique_seen
        reports[step.id] = listing_report(
            step=step,
            inputs=inputs,
            inspected=inspected,
            returned=count,
            reason="blocked" if blocked else reason,
            seconds=seconds,
            unique=unique,
            matched=pages[-1].valid_matches if step.paging else None,
            method=method,
            item=item,
        )
        if frames:
            reports[step.id] = reports[step.id].model_copy(update={"frames": list(frames)})
    return reports


def failed_reports(workflow, inputs, error, seconds, *, preview=False, cancelled=False):
    if error.category == "input":
        return {}
    if workflow.http_listing:
        reason = "blocked" if error.category == "permission" else "failed"
        if cancelled:
            reason = "cancelled"
        elif error.conflict:
            reason = "conflict"
        elif error.attempts and error.attempts[-1].outcome == "deadline":
            reason = "deadline"
        return {
            next(iter(workflow.outputs)): Verification(
                stage="preview" if preview else "execution",
                scope="first_page",
                returned=0,
                conflicts=1 if error.conflict else None,
                stop_reason=reason,
                evidence="unknown",
                request_satisfied=None,
                source_exhausted=None,
                method="http",
                duration_seconds=seconds,
            )
        }
    reports = {}
    for step in workflow.steps:
        if not step.record:
            continue
        item = workflow.outputs[step.id].type == "object"
        scope, count, pages = _scope(step, inputs, item=item)
        action_id = step.id
        if workflow.inventory:
            scope, action_id = "inventory", workflow.steps[-1].id
        elif workflow.permissions.feed_only:
            scope = "feed"
        action = next((a for a in error.actions if a.step_id == action_id), None)
        inspected = None
        if action and action.pages:
            # Detail visits are recorded separately from the listing rows.
            inspected = sum(p.rows_read for p in action.pages if p.row_index is None)
        elif action:
            inspected = action.rows_read
        reason = "blocked" if error.category == "permission" else "failed"
        if action and action.pages and action.pages[-1].failure_reason and reason != "blocked":
            reason = action.pages[-1].failure_reason
        if error.path == "replay" and "overall timeout" in error.message and step.paging:
            reason = "deadline"
        elif cancelled or (action and action.pages and action.pages[-1].outcome == "cancelled"):
            reason = "cancelled"
        reports["filtered" if workflow.inventory else step.id] = Verification(
            stage="preview" if preview else "execution",
            frames=[
                n.model_copy(update={"stage": "preview"}) if preview else n for n in error.frames
            ],
            scope=scope,
            requested_count=count,
            inspected=inspected,
            page_limit=pages,
            conflicts=1 if error.conflict else None,
            returned=0,
            stop_reason="conflict" if error.conflict else reason,
            evidence="unknown",
            request_satisfied=None,
            source_exhausted=None,
            method=error.attempts[-1].method if error.attempts else "playwright",
            duration_seconds=seconds,
        )
    return reports
