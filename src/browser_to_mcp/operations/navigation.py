"""Navigate only to a rendered, policy-checked workflow address."""

from playwright.async_api import Page, Response

from browser_to_mcp.browser_policy import BrowserBoundary, request_violation
from browser_to_mcp.models import Workflow, WorkflowStep
from browser_to_mcp.paging import PagingPermissionError


async def navigate(
    page: Page,
    workflow: Workflow,
    step: WorkflowStep,
    url: str,
    domains: list[str] | None,
    boundary: BrowserBoundary | None,
) -> Response | None:
    if problem := request_violation(
        url,
        "GET",
        domains if domains is not None else workflow.permissions.allowed_domains,
        navigation=True,
    ):
        raise PagingPermissionError(f"steps.{step.id}.url", problem.message)
    if workflow.static_listing and (boundary is None or not boundary.document_only):
        raise PagingPermissionError(
            f"steps.{step.id}", "HTML-only listings require a browser with scripts disabled."
        )
    if (
        any(item.search for item in workflow.steps)
        or workflow.inventory
        or workflow.details
        or workflow.permissions.static_only
        or any(item.paging for item in workflow.steps)
        or workflow.permissions.read_profile
        or workflow.permissions.frame_reads
    ):
        if boundary is None:
            raise PagingPermissionError(f"steps.{step.id}", "Collection needs a protected browser.")
        boundary.expect_document(url)
    native = boundary.native_listing if boundary and workflow.permissions.feed_only else None
    if native:
        return await native.goto(page, url, step.timeout_seconds * 1000)
    return await page.goto(url, wait_until="domcontentloaded", timeout=step.timeout_seconds * 1000)
