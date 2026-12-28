"""Read a declared text or listing output without changing the active document."""

import asyncio
from collections.abc import Callable

from playwright.async_api import Page

from browser_to_mcp.browser_policy import BrowserBoundary
from browser_to_mcp.models import OutputValue, Workflow, WorkflowStep
from browser_to_mcp.operations.continuation import Continuation
from browser_to_mcp.operations.details import enrich
from browser_to_mcp.paging import collect_pages, raw_rows
from browser_to_mcp.records import extract_records
from browser_to_mcp.structured_outputs import validate_record_output
from browser_to_mcp.tracing import TracePage


async def text(page: Page, step: WorkflowStep, selector: str) -> str:
    return await page.locator(selector).inner_text(timeout=step.timeout_seconds * 1000)


async def records(
    page: Page,
    workflow: Workflow,
    step: WorkflowStep,
    inputs: dict[str, object],
    boundary: BrowserBoundary | None,
    check: Callable[[], None],
    evidence: list[TracePage],
    domains: list[str] | None,
    resume: Continuation | None,
) -> dict[str, OutputValue]:
    if workflow.inventory:
        from browser_to_mcp.inventory.readers import read_categories

        return {step.id: await read_categories(page, workflow, inputs["categories"])}
    output = step.record.listing_output(workflow.outputs[step.id])
    frames = boundary.frames if boundary else None
    reads = boundary.reads if boundary else None
    if workflow.permissions.feed_only:
        if not reads:
            raise ValueError("Feed-only extraction requires the reviewed listing session.")
        async with asyncio.timeout(step.timeout_seconds):
            return {step.id: await reads.read_titles(boundary)}
    if paging := step.paging:
        rows, status = await collect_pages(
            page,
            step,
            output,
            domains if domains is not None else workflow.permissions.allowed_domains,
            check,
            evidence,
            inputs.get(paging.max_pages_input, paging.max_pages),
            count=inputs.get("count") if paging.mode or paging.continuation else None,
            resume=resume,
            expect_document=boundary.expect_document if boundary else None,
            reads=reads,
            frames=frames,
            check_access=boundary.check_access if boundary else None,
        )
    else:
        rows = await extract_records(page, step, output, frames=frames)
        if reads and not reads.covers(rows, step.record.fields):
            boundary.deny("listing_response")
    if workflow.details:
        selected = validate_record_output(rows, output, step.record, f"outputs.{step.id}")
        rows = raw_rows(await enrich(page, boundary, workflow, selected, check, evidence=evidence))
    return {step.id: rows, paging.status_output: status} if paging else {step.id: rows}
