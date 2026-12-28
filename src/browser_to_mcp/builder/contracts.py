"""User-owned task boundaries and the smaller, untrusted model proposal."""

from __future__ import annotations

import json
import re
from typing import Annotated, Literal
from urllib.parse import parse_qsl, unquote, unquote_plus, urlsplit, urlunsplit

from pydantic import Field, StrictBool, ValidationError, model_validator

from browser_to_mcp import listing_reads
from browser_to_mcp.authoring.plan import bind_input, build_workflow, step_fields
from browser_to_mcp.browser_policy import SECRET_NAME, SECRET_VALUE, request_violation
from browser_to_mcp.inventory.contracts import (
    Detail,
    ForEach,
    InventoryScope,
    InventorySelectors,
    Listing,
)
from browser_to_mcp.inventory.schema import category_source
from browser_to_mcp.inventory.schema import inputs as inventory_inputs
from browser_to_mcp.inventory.schema import outputs as inventory_outputs
from browser_to_mcp.jobs.candidate import ASSIGNMENT, MAX_SOURCE_BYTES, check_candidate
from browser_to_mcp.jobs.models import ClosedModel, JobError
from browser_to_mcp.models import (
    MAX_LISTING_BATCHES,
    MAX_LISTING_ROWS,
    MAX_RECORD_ROWS,
    DetailScope,
    DynamicPagingMode,
    ListingFilter,
    Paging,
    Permissions,
    RecordExtraction,
    RecordField,
    ScalarType,
    WorkflowInput,
    schema_field_name_error,
)
from browser_to_mcp.observation.permissions import MAX_DOCUMENTS, FrameRead, validate_frame_reads
from browser_to_mcp.resources import ResourceHost
from browser_to_mcp.runtime.budgets import ListingLimit


class TaskInput(ClosedModel):
    type: ScalarType = "string"
    description: str = Field(min_length=1, max_length=500)
    example: str | int | float | bool | None = None

    @model_validator(mode="after")
    def example_type(self):
        kinds = {"string": {str}, "integer": {int}, "number": {int, float}, "boolean": {bool}}
        if self.example is not None and type(self.example) not in kinds[self.type]:
            raise ValueError("Match the example to the declared input type.")
        return self


class TaskField(ClosedModel):
    type: ScalarType = "string"
    description: str = Field(min_length=1, max_length=500)
    # Link boundaries are granted by the user, never selected by the model.
    link_path_prefix: str | None = Field(default=None, max_length=512)
    nullable: StrictBool = Field(default=False, exclude_if=lambda v: not v)


class TaskDetails(DetailScope):
    fields: list[str] = Field(min_length=1, max_length=15)


class TaskRequest(ClosedModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    start_url: str = Field(min_length=1, max_length=4096)
    description: str = Field(min_length=1, max_length=4000)
    allowed_domains: list[str] = Field(min_length=1, max_length=16)
    read_profile: str | None = Field(default=None, max_length=160, exclude_if=lambda v: v is None)
    feed_only: StrictBool = Field(default=False, exclude_if=lambda v: not v)
    frame_reads: list[FrameRead] = Field(
        default_factory=list, max_length=MAX_DOCUMENTS, exclude_if=lambda rules: not rules
    )
    resource_hosts: list[ResourceHost] = Field(
        default_factory=list, max_length=16, exclude_if=lambda value: not value
    )
    inputs: dict[str, TaskInput] = Field(max_length=16)
    fields: dict[str, TaskField] = Field(min_length=1, max_length=16)
    inventory: InventoryScope | None = None
    details: TaskDetails | None = Field(default=None, exclude_if=lambda v: v is None)
    shape: Literal["object", "array"] | None = None
    max_items: ListingLimit = 50
    filters: list[ListingFilter] = Field(
        default_factory=list, max_length=8, exclude_if=lambda v: not v
    )
    paging_mode: DynamicPagingMode | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    max_pages: Annotated[int, Field(strict=True, ge=1, le=MAX_LISTING_BATCHES)] = 1
    max_pages_input: str | None = Field(default=None, min_length=1, max_length=64)
    timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=300)] = 30
    allow_empty: StrictBool = False
    unique_by: str | None = None

    @model_validator(mode="after")
    def boundaries(self):
        if details := self.details:
            link = self.fields.get(details.link)
            details.check_link(link and link.link_path_prefix, self.unique_by)
            names = set(details.fields)
            if (
                self.shape != "array"
                or self.inventory
                or self.frame_reads
                or self.read_profile
                or len(names) != len(details.fields)
                or not names <= self.fields.keys() - {details.link}
                or any(rule.field in names for rule in self.filters)
            ):
                raise ValueError("Choose separate detail fields for a public listing.")
        if any(
            f.nullable and (not details or k not in details.fields) for k, f in self.fields.items()
        ):
            raise ValueError("Only detail fields may be optional.")
        if self.filters and (self.inventory or self.max_pages < 2):
            raise ValueError("Listing filters require a paged listing.")
        if self.frame_reads:
            if (
                self.shape != "array"
                or self.inventory
                or self.read_profile
                or self.inputs
                or (self.max_pages != 1 and not self.paging_mode)
            ):
                raise ValueError("Frame reads require a fixed browser listing.")
            validate_frame_reads(self.frame_reads, self.start_url)
        if self.resource_hosts and (self.shape != "array" or self.max_pages != 1 or self.inventory):
            raise ValueError("Extra resources require a single-page listing.")
        if self.paging_mode:
            if self.inventory or self.max_pages < 2 or not self.unique_by:
                raise ValueError("In-place listings require a unique key and at least two batches.")
            if "count" in self.inputs or self.max_pages_input == "count":
                raise ValueError("The listing reserves count for the number of rows requested.")
        elif self.max_pages > 20 or (
            (self.max_pages > 1 or self.inventory) and self.max_items > MAX_RECORD_ROWS
        ):
            raise ValueError("Numbered listings and inventories allow 100 items and 20 pages.")
        if self.inventory:
            if (
                self.inputs
                or self.shape != "array"
                or self.max_pages_input
                or self.max_pages < len(self.inventory.categories)
                or self.unique_by != "upc"
                or self.fields != _inventory_fields(self.inventory)
            ):
                raise ValueError("Use the fixed inventory schema and a page per category.")
        if not self.inventory and self.timeout_seconds > 120:
            raise ValueError("Single listing tasks are limited to 120 seconds.")
        if not self.description.strip():
            raise ValueError("Describe the task.")
        self.allowed_domains = Permissions(allowed_domains=self.allowed_domains).allowed_domains
        if request_violation(self.start_url, "GET", self.allowed_domains):
            raise ValueError("Choose a permitted public URL without credentials.")
        if "}}" in self.start_url or urlsplit(self.start_url).fragment:
            raise ValueError("Use a concrete starting URL without fragments or templates.")
        for name in [*self.inputs, *self.fields]:
            if len(name) > 64 or schema_field_name_error(name) or SECRET_NAME.search(name):
                raise ValueError("Use public input and output names.")
        if self.max_pages_input is not None and (
            self.max_pages <= 1
            or self.max_pages_input in self.inputs
            or schema_field_name_error(self.max_pages_input)
            or SECRET_NAME.search(self.max_pages_input)
        ):
            raise ValueError("Choose a separate public name for the optional page-limit input.")
        if self.unique_by is not None and self.unique_by not in self.fields:
            raise ValueError("Choose a declared unique field.")
        for field in self.fields.values():
            if field.link_path_prefix is not None:
                prefix = field.link_path_prefix
                if (
                    field.type != "string"
                    or not prefix.startswith("/")
                    or prefix.startswith("//")
                    or any(c in prefix for c in "?#\\{}")
                    or any(part in {".", ".."} for part in prefix.split("/"))
                ):
                    raise ValueError("Use a fixed, absolute product-link path prefix.")
        if self.shape == "object" and (self.max_pages != 1 or self.allow_empty):
            raise ValueError("A single record cannot page or allow an empty list.")
        if self.shape is None and (self.max_pages > 1 or self.allow_empty or self.feed_only):
            self.shape = "array"
        if self.feed_only:
            self._bind_title_feed()
        elif self.read_profile is not None and (
            not self.supports_profile()
            or not listing_reads.matches(self.read_profile, self.start_url)
        ):
            raise ValueError("The requested read profile does not match this listing.")
        text = self.model_dump_json()
        if SECRET_VALUE.search(text) or ASSIGNMENT.search(text):
            raise ValueError("Supply public task data only.")
        return self

    def _bind_title_feed(self):
        if (
            not self.supports_profile()
            or self.max_pages != 1
            or self.allowed_domains != [urlsplit(self.start_url).hostname]
            or self.allow_empty
            or set(self.fields) != {"title"}
            or self.fields["title"].type != "string"
            or self.fields["title"].link_path_prefix
        ):
            raise ValueError("Choose one fixed listing and a single text field named title.")
        profile = listing_reads.lookup(self.start_url)
        if (
            not profile
            or not profile.supports_title_feed
            or self.read_profile not in (None, profile.key)
        ):
            raise ValueError("A matching, reviewed title feed is required.")
        self.read_profile = profile.key
        self.unique_by = "title"

    def supports_profile(self):
        return (
            self.shape == "array"
            and not self.inputs
            and not self.inventory
            and not self.details
            and not self.frame_reads
            and not self.resource_hosts
            and (self.max_pages == 1 or self.paging_mode == "scroll")
        )


def _inventory_fields(scope):
    from browser_to_mcp.inventory.schema import PRODUCT

    return {
        name: TaskField(
            type=kind,
            description=name.replace("_", " "),
            link_path_prefix=scope.product_path_prefix if name == "product_url" else None,
        )
        for name, kind in PRODUCT.items()
    }


def check_task(value, *, automatic=False) -> tuple[TaskRequest, bytes]:
    try:
        if isinstance(value, dict) and value.get("inventory") is not None:
            scope = InventoryScope.model_validate(value["inventory"])
            value = (
                dict(
                    inputs={},
                    fields=_inventory_fields(scope),
                    shape="array",
                    unique_by="upc",
                    max_items=100,
                    max_pages=10,
                    timeout_seconds=240,
                )
                | value
            )
        if isinstance(value, dict) and value.get("details") is not None:
            value = {"timeout_seconds": 120} | value
        if isinstance(value, dict) and value.get("paging_mode") is not None:
            value = (
                dict(max_items=MAX_LISTING_ROWS, max_pages=MAX_LISTING_BATCHES, timeout_seconds=120)
                | value
            )
        elif (
            isinstance(value, dict)
            and value.get("max_pages", 1) == 1
            and value.get("inventory") is None
            and value.get("shape") != "object"
        ):
            value = {"max_items": MAX_LISTING_ROWS} | value
        task = TaskRequest.model_validate(value)
        if automatic and not task.read_profile and task.supports_profile():
            if profile := listing_reads.lookup(task.start_url):
                task.read_profile = profile.key
        data = json.dumps(
            task.model_dump(mode="json", exclude={"inventory"} if not task.inventory else set()),
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
        if len(data) > MAX_SOURCE_BYTES:
            raise ValueError
        return task, data
    except (ValidationError, ValueError, TypeError, RecursionError):
        if isinstance(value, dict) and value.get("feed_only") is True:
            raise JobError("invalid_feed_task") from None
        raise JobError("invalid_task") from None


class Binding(ClosedModel):
    location: Literal["query", "path"]
    # query key or zero-based path segment index (including the initial empty segment).
    key: str = Field(min_length=1, max_length=128)


class PageLinks(ClosedModel):
    numbered: StrictBool = Field(default=False, exclude_if=lambda v: not v)
    container_selector: str | None = Field(default=None, min_length=1, max_length=512)
    control_scope: str | None = Field(default=None, min_length=1, max_length=512)
    position_attribute: str | None = Field(default=None, max_length=53)
    next_selector: str | None = Field(default=None, min_length=1, max_length=512)
    end_selector: str | None = Field(default=None, min_length=1, max_length=512)
    page_parameter: str | None = None
    page_path: str | None = None


class Proposal(ClosedModel):
    status: Literal["draft", "unsupported"]
    reason: Literal["login", "challenge", "interaction", "ambiguous", "missing_data"] | None = None
    area: str | None = Field(default=None, min_length=1, max_length=512)
    record: RecordExtraction | None = None
    bindings: dict[str, Binding] = Field(default_factory=dict, max_length=16)
    paging: PageLinks | None = None
    inventory: InventorySelectors | None = None


def proposal_schema():
    return Proposal.model_json_schema()


def _url_step(task, bindings):
    if set(bindings) != set(task.inputs):
        raise ValueError("Every input needs exactly one binding.")
    result = step_fields("goto", "open", url=task.start_url)
    used = set()
    for name, binding in bindings.items():
        if binding.location == "query":
            parts = urlsplit(task.start_url).query.split("&")
            indexes = [
                i
                for i, part in enumerate(parts)
                if unquote_plus(part.partition("=")[0]) == binding.key
            ]
            if len(indexes) != 1 or "=" not in parts[indexes[0]]:
                raise ValueError
            field = f"query:{indexes[0]}"
            sample = parse_qsl(parts[indexes[0]], keep_blank_values=True)[0][1]
        else:
            if not re.fullmatch(r"[0-9]{1,3}", binding.key):
                raise ValueError
            index = int(binding.key)
            segments = urlsplit(task.start_url).path.split("/")
            if index >= len(segments) or not segments[index]:
                raise ValueError
            field, sample = f"path:{index}", unquote(segments[index])
        if field in used:
            raise ValueError("Inputs cannot share a URL position.")
        used.add(field)
        example = task.inputs[name].example
        if example is not None:
            expected = json.dumps(example) if not isinstance(example, str) else example
            if sample != expected:
                raise ValueError("The example must match the starting URL position.")
        result = bind_input(result, field, name)
    # Preserve every fixed byte in the starting URL; only declared values can change.
    parsed = urlsplit(result["url"])
    if urlunsplit(parsed) != result["url"]:
        raise ValueError
    return result


def _inventory_error(location=()):
    # Validation locations may include arbitrary field names or page-supplied tokens.
    # Only return names declared in the public proposal schema.
    path = "proposal.inventory"
    if len(location) >= 2 and location[0] == "inventory":
        stage = location[1]
        if stage in InventorySelectors.model_fields:
            path += f".{stage}"
            model = {"listing": Listing, "detail": Detail}.get(stage)
            if model and len(location) >= 3 and location[2] in model.model_fields:
                path += f".{location[2]}"
    return JobError("invalid_inventory_proposal", path=path)


def _inventory_candidate(task, proposal):
    selectors = proposal.inventory
    if (
        not task.inventory
        or not selectors
        or proposal.reason
        or proposal.bindings
        or proposal.record
        or proposal.area
        or proposal.paging
    ):
        raise _inventory_error()
    loop = ForEach(
        source="categories",
        scope=task.inventory,
        max_pages=task.max_pages,
        max_items=task.max_items,
        listing=selectors.listing,
        detail=selectors.detail,
    )
    steps = [
        step_fields("goto", "open", url=task.start_url),
        step_fields(
            "extract_records",
            "categories",
            selector="body",
            record=category_source(selectors.category_links, task.inventory),
        ),
        step_fields("for_each", "result", for_each=loop, timeout_seconds=task.timeout_seconds),
    ]
    loaded = build_workflow(
        task.name,
        task.description,
        task.allowed_domains,
        steps,
        inventory_inputs(),
        {k: v.model_dump(exclude_none=True) for k, v in inventory_outputs(loop).items()},
    )
    return check_candidate(loaded.workflow.model_dump_json(exclude_none=True))


def _title_plan(task: TaskRequest) -> Proposal:
    profile = listing_reads.lookup(task.start_url)
    if not profile or profile.key != task.read_profile:
        raise JobError("invalid_feed_task")
    # The record schema requires a scope. Feed-only extraction never queries the DOM.
    return Proposal(
        status="draft",
        area="body",
        record=RecordExtraction(
            rows=":scope",
            fields={"title": {"selector": profile.title_selector}},
            duplicates="deduplicate",
            unique_by="title",
        ),
    )


def _proposal(task: TaskRequest, response: str | None, static_only: bool) -> Proposal:
    if task.feed_only:
        if response is not None or static_only:
            raise ValueError
        return _title_plan(task)
    if not isinstance(response, str) or len(response.encode()) > 65536:
        raise ValueError
    try:
        return Proposal.model_validate_json(response)
    except ValidationError as error:
        if task.inventory:
            raise _inventory_error(error.errors(include_input=False)[0]["loc"]) from None
        raise


def make_candidate(task: TaskRequest, response: str | None = None, *, static_only=False):
    try:
        plan = _proposal(task, response, static_only)
        if plan.status == "unsupported":
            raise JobError("task_" + (plan.reason or "ambiguous"))
        if task.inventory or plan.inventory:
            return _inventory_candidate(task, plan)
        if plan.reason is not None or not plan.area or not plan.record or task.shape is None:
            raise ValueError
        details = plan.record.details
        if bool(task.details) != bool(details):
            raise ValueError
        if details:
            approved = task.details.model_dump(exclude={"fields"})
            if details.model_dump(exclude={"fields"}) != approved:
                raise ValueError
            if set(details.fields) != set(task.details.fields):
                raise ValueError
            # The managed request owns this constraint, even when the draft is reused.
            details.static_listing = static_only
        fields = plan.record.all_fields
        if set(fields) != set(task.fields):
            raise ValueError
        if plan.record.unique_by != task.unique_by:
            raise ValueError
        expected_duplicates = "deduplicate" if task.unique_by else "reject"
        if plan.record.duplicates != expected_duplicates:
            raise ValueError
        if bool(plan.record.empty_selector) != task.allow_empty:
            raise ValueError
        for name, field in task.fields.items():
            extraction = fields[name]
            if extraction.path_prefix != field.link_path_prefix:
                raise ValueError
            if (extraction.source == "href") != (field.link_path_prefix is not None):
                raise ValueError
        if bool(plan.paging) != (task.max_pages > 1):
            raise ValueError
        outputs = {"result": {"type": task.shape}}
        properties = {
            name: RecordField(
                type=field.type, description=field.description, nullable=field.nullable
            ).model_dump()
            for name, field in task.fields.items()
        }
        if task.shape == "array":
            outputs["result"].update(
                items={"type": "object", "properties": properties},
                max_items=task.max_items,
                allow_empty=task.allow_empty,
            )
        else:
            outputs["result"]["properties"] = properties
        extraction = step_fields(
            "extract_records",
            "result",
            selector=plan.area,
            record=plan.record.model_dump(exclude_none=True),
            timeout_seconds=task.timeout_seconds,
        )
        if plan.paging:
            paging = Paging(
                **plan.paging.model_dump(exclude_none=True),
                mode=task.paging_mode,
                filters=task.filters,
                max_pages=task.max_pages,
                max_pages_input=task.max_pages_input,
                timeout_seconds=task.timeout_seconds,
                status_output="collection",
            )
            # No declared input may also control the page counter.
            if any(
                b.location == "query" and b.key == paging.page_parameter
                for b in plan.bindings.values()
            ):
                raise ValueError
            extraction["paging"] = paging.model_dump(exclude_none=True)
            outputs["collection"] = {
                "type": "object",
                "properties": {
                    "pages_read": {"type": "integer"},
                    "complete": {"type": "boolean"},
                    "stop_reason": {"type": "string"},
                },
            }
        inputs = {
            name: WorkflowInput(type=field.type, description=field.description).model_dump(
                exclude_none=True
            )
            for name, field in task.inputs.items()
        }
        if task.paging_mode:
            limit = min(task.max_items, details.max_visits) if details else task.max_items
            inputs["count"] = dict(
                type="integer",
                required=False,
                description=(
                    f"Number of unique results requested, from 1 to {limit}. "
                    "Omit to read only the first batch."
                ),
            )
        if task.max_pages_input:
            unit = "Batches" if task.paging_mode else "Pages"
            inputs[task.max_pages_input] = dict(
                type="integer",
                required=False,
                description=f"{unit} to read, from 1 to {task.max_pages}; defaults to the limit.",
            )
        loaded = build_workflow(
            task.name,
            task.description,
            task.allowed_domains,
            [_url_step(task, plan.bindings), extraction],
            inputs,
            outputs,
            resource_hosts=task.resource_hosts,
            frame_reads=task.frame_reads,
            read_profile=task.read_profile,
            feed_only=task.feed_only,
            static_only=static_only and details is None,
        )
        # The same normalization and credential checks as manually supplied job drafts.
        return check_candidate(
            json.dumps(loaded.workflow.model_dump(mode="json", exclude_none=True))
        )
    except JobError:
        raise
    except Exception:
        raise JobError("invalid_proposal") from None
