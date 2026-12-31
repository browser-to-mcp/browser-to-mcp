"""Extract one synchronous snapshot of row-aligned fields in a protected browser."""

import asyncio
from importlib.resources import files
from time import monotonic
from urllib.parse import urlsplit

from browser_to_mcp.browser_policy import safe_url
from browser_to_mcp.capabilities.readiness import pending_fields
from browser_to_mcp.models import (
    MAX_CELL_CHARS,
    MAX_RECORD_BYTES,
    StructuredOutput,
    WorkflowStep,
)
from browser_to_mcp.observation.shadow_dom import (
    COMPONENT_MESSAGES,
    snapshot_script,
    uses_components,
    with_components,
)
from browser_to_mcp.structured_outputs import OutputValidationError


class RecordExtractionError(OutputValidationError):
    """Keep the fixed extractor's reason available for builder diagnostics."""

    def __init__(self, path: str, code: str):
        message = f"Record extraction failed: {code}."
        if code in COMPONENT_MESSAGES:
            message += " " + COMPONENT_MESSAGES[code]
        super().__init__(path, message)
        self.code = code


async def extract_records(
    page,
    step: WorkflowStep,
    output: StructuredOutput,
    *,
    sampled_groups=None,
    frames=None,
    initial=None,
):
    rows, _ = await extract_record_snapshot(
        page, step, output, sampled_groups=sampled_groups, frames=frames, initial=initial
    )
    return rows


async def extract_record_snapshot(
    page,
    step: WorkflowStep,
    output: StructuredOutput,
    *,
    page_number: int = 1,
    sampled_groups=None,
    frames=None,
    initial=None,
    branch=False,
    static_child=False,
    cell_limit=MAX_CELL_CHARS,
    row_offset=0,
):
    if frames and frames.reader:
        return await frames.reader.extract(page, step, output, sampled_groups)

    components = uses_components(step)

    def protect(script):
        if frames:
            script = frames.guard(script)
        return with_components(script) if components or frames else script

    async def observe(operation):
        if step.paging or components:
            return await cancellable_page_operation(page, operation)
        return await operation

    config = {
        "area": step.selector,
        "components": components,
        "branch": branch,
        "rows": step.record.rows,
        "fields": {name: field.model_dump() for name, field in step.record.fields.items()},
        "empty": step.record.empty_selector,
        "limit": output.max_items if output.type == "array" else 1,
        "cellLimit": cell_limit,
        "detailLink": step.record.details.link if step.record.details else None,
        "byteLimit": MAX_RECORD_BYTES,
        "paging": step.paging.browser_config() if step.paging else None,
        "pageNumber": page_number,
    }
    if initial and initial.observed and initial.selection and not initial.expected:
        config["visibleTitles"] = initial.selection == (
            step.record.rows,
            step.record.fields["title"].selector,
        )
    script = files("browser_to_mcp").joinpath("record_extraction.js").read_text("utf-8")
    deadline = monotonic() + step.timeout_seconds
    if not static_child:
        await observe(
            page.wait_for_function(
                protect(script),
                arg={**config, "readyOnly": True},
                timeout=step.timeout_seconds * 1000,
            )
        )
    if sampled_groups:
        # Validate exactly the nodes being extracted in the same synchronous DOM read.
        # Both functions are packaged code. All page and proposal data stay in config.
        snapshot = snapshot_script()
        config["sampledGroups"] = sampled_groups
        script = (
            f"config => ({script})(config, rows => "
            f"({snapshot})({{rows, groups: config.sampledGroups}}))"
        )
    # A row can mount before its required cells. Retry the whole aligned
    # snapshot, never individual cells from different revisions of a row.
    script = protect(script)
    required = {k for k, field in output.record_fields.items() if not field.nullable}
    attempts = 35 if components and not static_child else 5
    for attempt in range(attempts):
        result = await observe(page.evaluate(script, {**config, "readyOnly": False}))
        if frames:
            if attempt == 0 and frames.settling(result["frames"]) and monotonic() + 0.2 < deadline:
                await asyncio.sleep(0.2)
                continue
            frames.check(result["frames"])
        # An upgrading host can exist before its root or rows. Never accept
        # an empty list unless its reviewed marker is actually visible.
        if error := result.get("error"):
            if not components or error not in {"component_unavailable", "unconfirmed_empty"}:
                break
        elif not pending_fields(result["records"], required):
            break
        if attempt + 1 == attempts or monotonic() + 0.1 >= deadline:
            break
        await asyncio.sleep(0.1)
    if "error" in result:
        path = f"outputs.{step.id}"
        if result.get("row") is not None:
            path += f".{row_offset + result['row']}"
        if result.get("field") is not None:
            path += f".{result['field']}"
        raise RecordExtractionError(path, result["error"])
    rows = result["records"]
    if initial and initial.observed and not initial.matches(rows, result.get("hidden", [])):
        raise RecordExtractionError(f"outputs.{step.id}", "listing_incomplete")
    page_host = urlsplit(page.url).hostname
    for index, row in enumerate(rows):
        for name, spec in step.record.fields.items():
            if spec.source != "href" or row[name] is None:
                continue
            parsed = urlsplit(row[name])
            if (
                not safe_url(row[name])
                or parsed.hostname != page_host
                or not parsed.path.startswith(spec.path_prefix)
                or (
                    spec.heading_link
                    and (not parsed.fragment or row[name].partition("#")[0] != page.url)
                )
            ):
                raise OutputValidationError(
                    f"outputs.{step.id}.{row_offset + index}.{name}",
                    "Product link is outside its reviewed host or path, or contains a secret.",
                )
    if output.type == "object":
        if len(rows) != 1:
            raise OutputValidationError(f"outputs.{step.id}", "Expected exactly one record.")
        return rows[0], result.get("navigation")
    return rows, result.get("navigation")


async def cancellable_page_operation(page, operation):
    """Close and drain an in-flight browser command when its caller is cancelled.

    Let Playwright receive the page-closed response before discarding the command;
    otherwise its detached future can log an unhandled error containing the URL.
    """
    pending = asyncio.create_task(operation)
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        try:
            await page.close()
        finally:
            await asyncio.gather(pending, return_exceptions=True)
        raise
