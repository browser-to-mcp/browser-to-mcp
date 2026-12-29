"""Compare a single-page listing request with a compiled workflow, entirely offline."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from browser_to_mcp.browser_policy import request_violation
from browser_to_mcp.compiler import CompiledWorkflow
from browser_to_mcp.models import MAX_RECORD_FIELDS, Permissions, ScalarType, ScalarValue
from browser_to_mcp.replay import (
    WorkflowExecutionError,
    parse_input_pairs,
    render_input_pairs,
    render_url_template,
)
from browser_to_mcp.runtime.budgets import ListingLimit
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


def mismatch(task: ListingTask, item: CompiledWorkflow) -> str | None:
    """Return a value-free reason. Eligibility and approval belong to the caller."""
    workflow = item.loaded.workflow
    if not workflow.single_page_listing or workflow.details or len(workflow.outputs) != 1:
        return "scope"
    page, extraction = workflow.steps
    if page.url != task.start_url:
        return "page"
    if workflow.inputs.keys() != task.inputs.keys() or any(
        definition.sensitive for definition in workflow.inputs.values()
    ):
        return "inputs"
    try:
        validated = item.input_model.model_validate(task.inputs, strict=True).model_dump()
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
    if set(permissions.allowed_domains) != set(domains) or permissions != Permissions(
        allowed_domains=permissions.allowed_domains, static_only=task.static_only
    ):
        return "permissions"

    record = extraction.record
    output = workflow.outputs[extraction.id]
    if output.sensitive or output.record_fields.keys() != task.fields.keys():
        return "fields"
    for name, field in task.fields.items():
        saved = output.record_fields[name]
        if (
            saved.sensitive
            or saved.type != field.type
            or saved.nullable != field.nullable
            or record.fields[name].path_prefix != field.link_path_prefix
        ):
            return "fields"
    if record.duplicates != task.duplicate_rule or record.unique_by != task.unique_by:
        return "duplicates"
    if task.count is not None and task.count > output.max_items:
        return "count"
    return None
