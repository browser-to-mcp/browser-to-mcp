"""Read a single public detail document without inheriting the listing's session."""

import asyncio
import json
import re
from contextlib import asynccontextmanager
from time import monotonic
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError

from browser_to_mcp.browser.lifecycle import close_resource
from browser_to_mcp.browser_policy import BrowserBoundary
from browser_to_mcp.inventory.links import in_directory
from browser_to_mcp.models import (
    MAX_DETAIL_CHARS,
    MAX_RECORD_BYTES,
    DetailScope,
    RecordExtraction,
    StructuredOutput,
)
from browser_to_mcp.operations.collection import observe_visit
from browser_to_mcp.paging import PagingPermissionError
from browser_to_mcp.records import cancellable_page_operation, extract_record_snapshot
from browser_to_mcp.structured_outputs import OutputValidationError, validate_record_output


class DetailLimit(OutputValidationError):
    pass


def permitted(start: str, url: str, rule: DetailScope) -> bool:
    if "?" in url or "#" in url or not in_directory(start, url, rule.path.partition("*")[0]):
        return False
    path = urlsplit(url).path
    return (
        path != urlsplit(start).path
        and re.fullmatch(rule.path.replace("*", r"[a-zA-Z0-9_-][a-zA-Z0-9_.~-]*"), path) is not None
        and not re.search(r"/(apply|logout|login|checkout|delete)(/|$)", path, re.I)
    )


@asynccontextmanager
async def detail_document(page, boundary, url, path):
    """One pinned HTML GET. No shared cookies, live scripts, redirects or assets."""
    if boundary.requests_left is not None:
        if not boundary.requests_left:
            boundary.deny("request_limit")
            raise PagingPermissionError(path, "Request limit reached before reading details.")
        boundary.requests_left -= 1
    child = BrowserBoundary(
        [urlsplit(url).hostname],
        document_only=True,
        access_stage=boundary.access_stage,
        requests_left=1,
    )
    child.expect_document(url)
    context = await child.create_context(page.context.browser)
    try:
        document = await context.new_page()
        response = await cancellable_page_operation(
            document, document.goto(url, wait_until="domcontentloaded", timeout=30000)
        )
        await child.check_blocked_frames()
        await child.check_access()
        if child.failure or child.access_stop or document.url != url:
            raise PagingPermissionError(path, "Detail page access was blocked.")
        if (
            not response
            or response.status != 200
            or response.headers.get("content-type", "").partition(";")[0].strip().lower()
            != "text/html"
            or await document.locator('input[type=password],meta[http-equiv="refresh" i]').count()
        ):
            raise OutputValidationError(path, "Expected a public HTML detail page.")
        yield document
        if child.failure or document.url != url:
            raise PagingPermissionError(path, "The detail page changed during extraction.")
    except PlaywrightError:
        if child.failure:
            raise PagingPermissionError(path, child.failure.message) from None
        raise OutputValidationError(path, "Could not read the detail page.") from None
    finally:
        child.close()
        await close_resource(context)


async def enrich(page, boundary, workflow, rows, check, *, charge=None, evidence=None):
    """The listing has already been validated, filtered and deduplicated by URL."""
    rule = workflow.details
    step = workflow.steps[-1]
    output = workflow.outputs[step.id]
    path = f"outputs.{step.id}"
    if len(rows) > rule.max_visits:
        raise DetailLimit(path, "Listing exceeds the approved detail visit limit.")
    for index, row in enumerate(rows):
        if not permitted(page.url, row[rule.link], rule):
            raise PagingPermissionError(f"{path}.{index}.{rule.link}", "Unapproved detail link.")

    reader = step.model_copy(
        update={
            "selector": "body",
            "paging": None,
            "record": RecordExtraction(rows=":scope", fields=rule.fields),
        }
    )
    definition = StructuredOutput(
        type="object", properties={k: output.record_fields[k] for k in rule.fields}
    )
    remote = urlsplit(page.url).hostname not in {"localhost", "127.0.0.1", "::1"}
    result = []
    size = 0
    started = 0.0
    async with asyncio.timeout(step.timeout_seconds):
        for index, row in enumerate(rows):
            if remote and index:
                await asyncio.sleep(max(0, started + 1 - monotonic()))
            check()
            if charge:
                charge()
            started = monotonic()
            with observe_visit(evidence, result, index=index) as event:
                async with detail_document(
                    page, boundary, row[rule.link], f"{path}.{index}"
                ) as doc:
                    fields, _ = await extract_record_snapshot(
                        doc,
                        reader,
                        definition,
                        static_child=True,
                        cell_limit=MAX_DETAIL_CHARS,
                        row_offset=index,
                    )
                check()
                detail = validate_record_output(fields, definition, step.record, f"{path}.{index}")
                combined = row | detail
                size += len(json.dumps(combined, ensure_ascii=False).encode()) + 2
                if size > MAX_RECORD_BYTES:
                    raise DetailLimit(path, "Detail results exceeded the JSON size limit.")
                result.append(combined)
                event.rows_read = 1
                event.outcome = "detail"
    return result
