"""Generate and validate the closed inventory manifest and its MCP input types."""

import math
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StrictFloat, StrictInt

from browser_to_mcp.inventory.contracts import ForEach, InventorySelectors
from browser_to_mcp.models import RecordExtraction, StructuredOutput, WorkflowInput

PRODUCT = {
    "title": "string",
    "category": "string",
    "upc": "string",
    "price_incl_tax": "number",
    "price_excl_tax": "number",
    "rating": "integer",
    "stock": "integer",
    "description": "string",
    "product_url": "string",
    "url_source": "string",
}
METRICS = {
    "count": "integer",
    "average_price": "number",
    "total_stock": "integer",
    "inventory_value": "number",
}
STATUS = {
    "pages_read": "integer",
    "complete": "boolean",
    "stop_reason": "string",
    "listing_rows": "integer",
    "product_visits": "integer",
    "unique_upcs": "integer",
}
INPUTS = {
    "categories": ("array", "Select distinct categories from the reviewed names."),
    "max_price": ("number", "Maximum tax-inclusive unit price in GBP, inclusive, to the penny."),
    "min_rating": ("integer", "Minimum star rating, inclusive (1–5)."),
    "min_stock": ("integer", "Minimum available units, inclusive (0–1000000)."),
}


def inputs():
    return {
        key: WorkflowInput(type=kind, description=description)
        for key, (kind, description) in INPUTS.items()
    }


def input_error(error):
    """Give callers useful guidance without including rejected input values or keys."""
    first = error.errors(include_input=False)[0]
    key = next(iter(first["loc"]), None)
    if key not in INPUTS:
        return "inputs", "Supply only categories, max_price, min_rating and min_stock."
    path = f"inputs.{key}"
    if first["type"] == "missing":
        return path, "This input is required."
    return path, {
        "categories": "Choose a nonempty list of distinct names from the reviewed categories.",
        "max_price": "Enter a GBP number from 0 to 1000000 with at most two decimals.",
        "min_rating": "Enter a whole star rating from 1 to 5.",
        "min_stock": "Enter a whole quantity from 0 to 1000000.",
    }[key]


def _distinct(values):
    if len(set(values)) != len(values):
        raise ValueError("Choose each category once.")
    return values


def _money(value):
    if not math.isfinite(value) or (Decimal(str(value)) * 100) % 1:
        raise ValueError("Choose a GBP amount to the penny.")
    return value


def input_types(plan: ForEach):
    names = plan.scope.categories
    return {
        "categories": Annotated[
            list[Literal[tuple(names)]],
            Field(min_length=1, max_length=len(names), json_schema_extra={"uniqueItems": True}),
            AfterValidator(_distinct),
        ],
        "max_price": Annotated[
            StrictFloat,
            Field(ge=0, le=1_000_000, allow_inf_nan=False, json_schema_extra={"multipleOf": 0.01}),
            AfterValidator(_money),
        ],
        "min_rating": Annotated[StrictInt, Field(ge=1, le=5)],
        "min_stock": Annotated[StrictInt, Field(ge=0, le=1_000_000)],
    }


def shape(fields, *, limit=None, empty=False):
    properties = {
        key: {"type": kind, "nullable": key == "average_price"} for key, kind in fields.items()
    }
    if limit is None:
        return StructuredOutput(type="object", properties=properties)
    return StructuredOutput(
        type="array",
        items={"type": "object", "properties": properties},
        max_items=limit,
        allow_empty=empty,
    )


def outputs(plan: ForEach):
    size = len(plan.scope.categories)
    return {
        "categories": shape({"name": "string", "url": "string"}, limit=size),
        "result": shape(PRODUCT, limit=plan.max_items, empty=True),
        "filtered": shape(PRODUCT, limit=plan.max_items, empty=True),
        "summary": shape({"category": "string", **METRICS}, limit=size),
        "total": shape(METRICS),
        "collection": shape(STATUS),
    }


def category_source(selector, scope):
    return RecordExtraction(
        rows=selector,
        fields={
            "name": {"selector": ":scope"},
            "url": {
                "selector": ":scope",
                "source": "href",
                "path_prefix": scope.category_path_prefix,
            },
        },
    )


def check_contract(workflow):
    """Validate both builder output and manually supplied manifests before replay."""
    if [s.action.value for s in workflow.steps] != ["goto", "extract_records", "for_each"]:
        raise ValueError("Use one homepage, one category source and one bounded loop.")
    start, source, loop = workflow.steps
    plan = loop.for_each
    if (
        source.id != plan.source
        or loop.id != "result"
        or source.selector != "body"
        or source.paging
        or source.record != category_source(source.record.rows, plan.scope)
        or start.id != "open"
        or "{{" in start.url
        or "}}" in start.url
        or "#" in start.url
        or plan.max_pages < len(plan.scope.categories)
        or not 1 <= loop.timeout_seconds <= 300
    ):
        raise ValueError("Invalid category source, loop scope or inventory budget.")
    InventorySelectors(category_links=source.record.rows, listing=plan.listing, detail=plan.detail)
    if workflow.inputs != inputs() or workflow.outputs != outputs(plan):
        raise ValueError("Inventory inputs and outputs must match the collection contract.")
    for step in workflow.steps:
        if any(x is not None for x in (step.value, step.key, step.text)):
            raise ValueError("Inventory stages cannot include interactions.")
        if step is not start and step.url or step is not source and step.selector:
            raise ValueError("Only the homepage and category source declare a URL or selector.")
