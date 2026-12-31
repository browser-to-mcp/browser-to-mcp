"""Compare a bounded listing request with a compiled workflow, entirely offline."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from browser_to_mcp.browser_policy import request_violation
from browser_to_mcp.builder.contracts import TaskDetails
from browser_to_mcp.compiler import CompiledWorkflow
from browser_to_mcp.models import (
    MAX_LISTING_BATCHES,
    MAX_RECORD_FIELDS,
    DynamicPagingMode,
    Permissions,
    ScalarType,
    ScalarValue,
    Workflow,
)
from browser_to_mcp.replay import (
    WorkflowExecutionError,
    parse_input_pairs,
    render_input_pairs,
    render_url_template,
)
from browser_to_mcp.runtime.budgets import ListingLimit, input_limits
from browser_to_mcp.url_templates import TEMPLATE_PATTERN, validate_url_template


class ListingField(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: ScalarType = "string"
    nullable: bool = False
    link_path_prefix: str | None = Field(default=None, max_length=512, pattern=r"^/")


class ListingTask(BaseModel):
    """The caller supplies the page and contract, never a selector or a tool name."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    start_url: str = Field(min_length=1, max_length=4096)
    inputs: dict[str, ScalarValue] = Field(default_factory=dict, max_length=16)
    fields: dict[str, ListingField] = Field(min_length=1, max_length=MAX_RECORD_FIELDS)
    order: Literal["page"] = "page"
    unique_by: str | None = None
    duplicates: Literal["reject", "keep", "deduplicate"] | None = None
    count: ListingLimit | None = None
    details: TaskDetails | None = None
    max_pages: int | None = Field(default=None, ge=1, le=MAX_LISTING_BATCHES)
    paging_mode: DynamicPagingMode | None = None
    static_only: bool = False
    allowed_domains: list[str] | None = Field(default=None, min_length=1, max_length=16)

    @model_validator(mode="after")
    def check_boundaries(self):
        page = validate_url_template(self.start_url)
        slots = set(TEMPLATE_PATTERN.findall(self.start_url))
        if slots != self.inputs.keys():
            raise ValueError("Supply one value for each URL input slot.")
        if self.unique_by is not None and self.unique_by not in self.fields:
            raise ValueError("The identity must be a requested field.")
        if self.duplicates == "deduplicate" and self.unique_by is None:
            raise ValueError("Deduplication requires an identity.")
        if self.duplicates == "keep" and self.unique_by is not None:
            raise ValueError("Keeping duplicates cannot require a unique field.")
        if self.paging_mode and self.max_pages is None:
            raise ValueError("Supply the maximum number of batches.")
        if self.max_pages and not self.paging_mode and self.max_pages > 20:
            raise ValueError("Linked pagination supports at most 20 pages.")
        if (self.max_pages or self.details) and self.duplicate_rule != "deduplicate":
            raise ValueError("Pagination and details require a unique field.")
        if details := self.details:
            link = self.fields.get(details.link)
            details.check_link(link and link.link_path_prefix, self.unique_by)
            names = set(details.fields)
            available = self.fields.keys() - {details.link}
            if len(names) != len(details.fields) or not names <= available:
                raise ValueError("List each requested detail field exactly once.")
        if self.allowed_domains is not None and page.hostname not in self.allowed_domains:
            raise ValueError("Include the exact page host in the requested domains.")
        try:
            url = render_url_template(self.start_url, self.inputs)
        except WorkflowExecutionError:
            raise ValueError("Invalid URL input.") from None
        if request_violation(url, "GET", [page.hostname], navigation=True):
            raise ValueError("Use a public page without credentials.")
        return self

    @property
    def duplicate_rule(self):
        return self.duplicates or ("deduplicate" if self.unique_by else "reject")

    def replay_inputs(self, workflow: Workflow) -> dict[str, ScalarValue]:
        """Bind reviewed runtime limits separately from the URL template slots."""
        inputs = self.inputs.copy()
        paging = workflow.steps[-1].paging
        if paging and paging.max_pages_input and self.max_pages is not None:
            inputs[paging.max_pages_input] = self.max_pages
        if workflow.listing_limit and self.count is not None:
            inputs["count"] = self.count
        return inputs


def _scope_mismatch(task: ListingTask, workflow: Workflow) -> str | None:
    if not workflow.listing or workflow.resumable:
        return "scope"
    paging = workflow.steps[-1].paging
    expected_outputs = 2 if paging else 1
    if bool(paging) != (task.max_pages is not None) or len(workflow.outputs) != expected_outputs:
        return "scope"
    if paging:
        status = workflow.outputs[paging.status_output]
        if status.sensitive or any(field.sensitive for field in status.record_fields.values()):
            return "fields"
        # Filters can change which rows are visited. Never infer them from a field set.
        if (
            paging.filters
            or paging.mode != task.paging_mode
            or task.max_pages > paging.max_pages
            or (task.max_pages < paging.max_pages and not paging.max_pages_input)
        ):
            return "paging"
    details = workflow.details
    if bool(details) != bool(task.details):
        return "details"
    if details and (
        details.link != task.details.link
        or details.path != task.details.path
        or details.max_visits != task.details.max_visits
        or details.fields.keys() != set(task.details.fields)
    ):
        return "details"
    return None


def mismatch(task: ListingTask, item: CompiledWorkflow) -> str | None:
    """Return a value-free reason. Eligibility and approval belong to the caller."""
    workflow = item.loaded.workflow
    if reason := _scope_mismatch(task, workflow):
        return reason
    page, extraction = workflow.steps
    if page.url != task.start_url:
        return "page"
    url_inputs = workflow.inputs.keys() - input_limits(workflow).keys()
    if url_inputs != task.inputs.keys() or any(
        definition.sensitive for definition in workflow.inputs.values()
    ):
        return "inputs"
    record = extraction.record
    output = workflow.outputs[extraction.id]
    if task.count is not None:
        limit = output.max_items
        if workflow.details:
            limit = min(limit, workflow.details.max_visits)
            # Post-processing a prefix would still open every detail page.
            if task.count < limit and not workflow.listing_limit:
                return "detail_count"
        if task.count > limit:
            return "count"
    try:
        values = task.replay_inputs(workflow)
        validated = item.input_model.model_validate(values, strict=True).model_dump()
        inputs = parse_input_pairs(render_input_pairs(workflow, validated), workflow)
        # A number slot can turn the integer 7 into 7.0, changing the path or query.
        if render_url_template(page.url, inputs) != render_url_template(
            task.start_url, task.inputs
        ):
            return "inputs"
    except (ValidationError, WorkflowExecutionError):
        return "inputs"

    # Compare the entire grant. Additional hosts, frame reads and feed permissions
    # cannot be inferred from a URL or from an existing approval.
    domains = task.allowed_domains or [validate_url_template(task.start_url).hostname]
    permissions = workflow.permissions
    # Detail readers keep static_listing on the detail rule, not in permissions.
    expected = Permissions(
        allowed_domains=permissions.allowed_domains,
        static_only=task.static_only and workflow.details is None,
    )
    if (
        set(permissions.allowed_domains) != set(domains)
        or workflow.static_listing != task.static_only
        or permissions != expected
    ):
        return "permissions"

    if output.sensitive or output.record_fields.keys() != task.fields.keys():
        return "fields"
    sources = record.all_fields
    for name, field in task.fields.items():
        saved = output.record_fields[name]
        if (
            saved.sensitive
            or saved.type != field.type
            or saved.nullable != field.nullable
            # ListingTask cannot request fragment-preserving heading semantics.
            or sources[name].heading_link
            or sources[name].path_prefix != field.link_path_prefix
        ):
            return "fields"
    if record.duplicates != task.duplicate_rule or record.unique_by != task.unique_by:
        return "duplicates"
    return None
