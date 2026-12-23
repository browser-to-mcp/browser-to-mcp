"""Fixed browser reads shared by the build preview and published workflow."""

from urllib.parse import urlsplit

from browser_to_mcp.inventory.links import allowed, select_categories
from browser_to_mcp.inventory.schema import shape
from browser_to_mcp.inventory.values import normalize
from browser_to_mcp.models import MAX_RECORD_ROWS, Paging, RecordExtraction, WorkflowStep
from browser_to_mcp.paging import PagingPermissionError
from browser_to_mcp.records import extract_record_snapshot, extract_records
from browser_to_mcp.structured_outputs import OutputValidationError, validate_record_output


def _reader(name, area, record, paging=None):
    return WorkflowStep(
        id=name,
        action="extract_records",
        selector=area,
        record=record,
        paging=paging,
        timeout_seconds=5,
        risk="read_only",
        idempotency="safe",
        retry="none",
        confirmation="never",
    )


async def read_categories(page, workflow, names):
    start, source, loop = workflow.steps
    definition = workflow.outputs[source.id].model_copy(update={"max_items": MAX_RECORD_ROWS})
    raw = await extract_records(page, source, definition)
    rows = validate_record_output(raw, definition, source.record, "outputs.categories")
    return select_categories(rows, start.url, loop.for_each.scope, names)


def listing_reader(plan, initial_url):
    listing = plan.listing
    directory = urlsplit(initial_url).path.rpartition("/")[0]
    return _reader(
        "listing",
        listing.area,
        RecordExtraction(
            rows=listing.rows,
            duplicates="keep",
            empty_selector=listing.empty_selector,
            fields={
                "url": {
                    "selector": listing.link,
                    "source": "href",
                    "path_prefix": plan.scope.product_path_prefix,
                },
                "rating": {
                    "selector": listing.rating,
                    "source": "class_token",
                    "tokens": listing.rating_tokens,
                },
            },
        ),
        Paging(
            next_selector=listing.next_selector,
            end_selector=listing.end_selector,
            page_parameter=listing.page_parameter,
            page_path=f"{directory}/{listing.page_filename}" if listing.page_filename else None,
            max_pages=plan.max_pages,
            timeout_seconds=30,
            status_output="collection",
        ),
    )


async def read_listing(page, reader, plan, start):
    definition = shape(
        {"url": "string", "rating": "integer"},
        limit=plan.max_items,
        empty=bool(plan.listing.empty_selector),
    )
    raw, nav = await extract_record_snapshot(page, reader, definition)
    rows = validate_record_output(raw, definition, reader.record, "outputs.listing")
    for i, row in enumerate(rows):
        if not allowed(start, row["url"], plan.scope, product=True) or row["url"] == start:
            raise PagingPermissionError(f"outputs.listing.{i}.url", "Unapproved product link.")
    return rows, nav


_CANONICAL = """() => {
    const links = document.head.querySelectorAll('link[rel~="canonical" i]');
    if (!links.length) return null;
    if (links.length !== 1 || !links[0].getAttribute('href')?.trim()) return false;
    return links[0].href.length <= 4096 ? links[0].href : false;
}"""


async def read_detail(page, plan, row, path):
    fields = {name: {"selector": selector} for name, selector in plan.detail.model_dump().items()}
    reader = _reader("detail", "body", RecordExtraction(rows=":scope", fields=fields))
    definition = shape(dict.fromkeys(fields, "string"))
    try:
        raw = await extract_records(page, reader, definition)
    except OutputValidationError as error:
        raise OutputValidationError(
            error.path.replace("outputs.detail.0", path), error.message
        ) from None
    detail = validate_record_output(raw, definition, reader.record, path)
    canonical = await page.evaluate(_CANONICAL)
    if page.url != row["url"] or canonical is not None and canonical != page.url:
        raise OutputValidationError(
            f"{path}.product_url", "Ambiguous or conflicting canonical URL."
        )
    source = "canonical" if canonical else "final_url"
    return normalize(detail, page.url, source, row["rating"], path)
