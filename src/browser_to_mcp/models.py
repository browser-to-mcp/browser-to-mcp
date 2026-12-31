"""Pydantic models for reviewable browser workflow contracts."""

from __future__ import annotations

import keyword
import math
import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    StrictBool,
    field_validator,
    model_serializer,
    model_validator,
)

from browser_to_mcp.inventory.contracts import ForEach, Tokens
from browser_to_mcp.observation.permissions import MAX_DOCUMENTS, FrameRead
from browser_to_mcp.observation.shadow_dom import validate_component_path
from browser_to_mcp.resources import ResourceHost

ScalarValue = str | int | float | bool
RecordValue = dict[str, ScalarValue | None]
OutputValue = ScalarValue | RecordValue | list[RecordValue]
ScalarType = Literal["string", "integer", "number", "boolean"]
MAX_RECORD_FIELDS = 16
MAX_RECORD_ROWS = 100
MAX_LISTING_ROWS = 500
# Allow overlapping batches without counting duplicates toward the requested result size.
MAX_LISTING_SCAN_ROWS = 2 * MAX_LISTING_ROWS
MAX_LISTING_BATCHES = 50
MAX_CELL_CHARS = 4096
MAX_DETAIL_CHARS = 32768
MAX_RECORD_BYTES = 262144


def schema_field_name_error(name: str, model: type[BaseModel] = BaseModel) -> str | None:
    """Share field-name restrictions between workflow validation and MCP schemas."""

    if not name or not name.isidentifier() or keyword.iskeyword(name) or name.startswith("_"):
        return "Field names must be Python identifiers that are not keywords or private names."
    if hasattr(model, name):
        return f"Field name '{name}' conflicts with the schema model API."
    return None


class StrictModel(BaseModel):
    """Reject undeclared workflow fields so contracts remain reviewable."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Risk(StrEnum):
    READ_ONLY = "read_only"
    WRITE_WITH_REVIEW = "write_with_review"
    DESTRUCTIVE = "destructive"
    FINANCIAL = "financial"


class StepAction(StrEnum):
    GOTO = "goto"
    FILL = "fill"
    SELECT = "select"
    PRESS = "press"
    CLICK = "click"
    WAIT_FOR_TEXT = "wait_for_text"
    EXTRACT_TEXT = "extract_text"
    EXTRACT_RECORDS = "extract_records"
    FOR_EACH = "for_each"
    DOWNLOAD = "download"


class Idempotency(StrEnum):
    SAFE = "safe"
    RETRYABLE = "retryable"
    NON_RETRYABLE = "non_retryable"


class Retry(StrEnum):
    """Stored retry vocabulary; V0 policy accepts only NONE."""

    NONE = "none"
    ONE = "one"
    BOUNDED = "bounded"


class Confirmation(StrEnum):
    NEVER = "never"
    BEFORE_ACTION = "before_action"
    BEFORE_SIDE_EFFECT = "before_side_effect"


class Manifest(StrictModel):
    """Versioned metadata included in the canonical workflow digest."""

    version: PositiveInt


class Permissions(StrictModel):
    """Capabilities granted to a workflow before browser execution."""

    allowed_domains: list[str] = Field(min_length=1)
    # Leave the identity of previously reviewed workflows unchanged.
    static_only: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    read_profile: str | None = Field(default=None, max_length=160, exclude_if=lambda v: v is None)
    feed_only: StrictBool = Field(default=False, exclude_if=lambda v: not v)
    frame_reads: list[FrameRead] = Field(
        default_factory=list, max_length=MAX_DOCUMENTS, exclude_if=lambda rules: not rules
    )
    resource_hosts: list[ResourceHost] = Field(
        default_factory=list, max_length=16, exclude_if=lambda value: not value
    )
    downloads: bool = False
    uploads: bool = False
    submit_forms: bool = False
    send_messages: bool = False
    spend_money: bool = False
    requires_authentication: bool = False

    @field_validator("allowed_domains")
    @classmethod
    def normalize_domains(cls, domains: list[str]) -> list[str]:
        """Accept hostnames only so domain policy comparisons are unambiguous."""

        normalized_domains: list[str] = []
        for domain in domains:
            normalized = domain.lower().rstrip(".")
            label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
            if not re.fullmatch(rf"{label}(?:\.{label})+", normalized):
                raise ValueError(
                    "Allowed domains must be hostnames without a scheme, port, or path."
                )
            normalized_domains.append(normalized)
        return normalized_domains


class WorkflowInput(StrictModel):
    """Typed input accepted by a generated MCP tool."""

    type: Literal["string", "integer", "number", "boolean", "array"]
    required: bool = True
    sensitive: bool = False
    description: str | None = None
    min_length: PositiveInt | None = None
    page_choices: (
        list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")]] | None
    ) = Field(default=None, min_length=1, max_length=50, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def validate_string_constraints(self) -> WorkflowInput:
        """Keep string-only constraints out of non-string MCP schemas."""

        if self.page_choices and (
            self.type != "string"
            or not self.required
            or self.sensitive
            or len(set(self.page_choices)) != len(self.page_choices)
            or any(len(value) < (self.min_length or 1) for value in self.page_choices)
        ):
            raise ValueError("Use distinct page choices on one required, public string.")
        if self.min_length is not None and self.type != "string":
            raise ValueError("min_length is only valid for string inputs.")
        return self


class WorkflowOutput(StrictModel):
    """Typed field returned from a workflow."""

    type: Literal["string", "integer", "number", "boolean"]
    description: str | None = None


class RecordField(StrictModel):
    """Every key is required; nullable explicitly permits missing/blank page values."""

    type: ScalarType
    description: str | None = None
    nullable: StrictBool = False
    sensitive: StrictBool = False


def validate_record_properties(properties: dict[str, RecordField]) -> dict[str, RecordField]:
    if not 1 <= len(properties) <= MAX_RECORD_FIELDS:
        raise ValueError(f"A record requires 1 to {MAX_RECORD_FIELDS} scalar fields.")
    for name in properties:
        if len(name) > 64 or schema_field_name_error(name):
            raise ValueError("Record fields need public identifiers of at most 64 characters.")
    return properties


class RecordShape(StrictModel):
    type: Literal["object"] = "object"
    properties: dict[str, RecordField]

    _properties = field_validator("properties")(validate_record_properties)


class StructuredOutput(StrictModel):
    """One record or a bounded list of records; nesting stops at scalar fields."""

    type: Literal["object", "array"]
    description: str | None = None
    properties: dict[str, RecordField] | None = None
    items: RecordShape | None = None
    max_items: Annotated[int, Field(strict=True, ge=1, le=MAX_LISTING_ROWS)] | None = None
    allow_empty: StrictBool = False
    sensitive: StrictBool = False

    @model_validator(mode="after")
    def validate_shape(self):
        if self.type == "object":
            if self.properties is None or self.items is not None or self.max_items is not None:
                raise ValueError("An object requires properties, without items or max_items.")
            if self.allow_empty:
                raise ValueError("A single record cannot allow an empty result.")
            validate_record_properties(self.properties)
        else:
            if self.items is None or self.properties is not None:
                raise ValueError("An array requires object items, without top-level properties.")
            if self.max_items is None:
                self.max_items = 50
        return self

    @property
    def record_fields(self) -> dict[str, RecordField]:
        return self.items.properties if self.items is not None else self.properties


OutputDefinition = Annotated[WorkflowOutput | StructuredOutput, Field(discriminator="type")]


class RecordExtractionField(StrictModel):
    selector: str = Field(min_length=1, max_length=512)
    source: Literal["text", "title", "href", "class_token"] = "text"
    heading_link: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    tokens: Tokens | None = None
    normalize_whitespace: StrictBool = True
    text_before: str | None = Field(default=None, min_length=1, max_length=64)
    path_prefix: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def validate_source(self):
        if (self.source == "class_token") != (self.tokens is not None):
            raise ValueError("Only class_token fields require an explicit token mapping.")
        if self.text_before is not None and self.source != "text":
            raise ValueError("text_before requires a text source.")
        if self.heading_link and self.source != "href":
            raise ValueError("Heading links require href.")
        if self.source == "href":
            if "normalize_whitespace" in self.model_fields_set and self.normalize_whitespace:
                raise ValueError(
                    "Link values cannot normalize whitespace; preserve the browser URL."
                )
            self.normalize_whitespace = False
            if not self.path_prefix or not self.path_prefix.startswith("/"):
                raise ValueError("An href field requires a reviewed absolute path_prefix.")
            if any(c in self.path_prefix for c in ("?", "#", "\\")):
                raise ValueError("A link path_prefix cannot contain query, fragment, or backslash.")
        elif self.path_prefix is not None:
            raise ValueError("Only href fields can declare a path_prefix.")
        validate_component_path(self.selector)
        if "{{" in self.selector or "}}" in self.selector:
            raise ValueError("Record selectors must be fixed CSS, without templates.")
        return self

    @model_serializer(mode="wrap")
    def serialize_field(self, handler):
        result = handler(self)
        if self.tokens is None:
            result.pop("tokens", None)
        if self.text_before is None:
            result.pop("text_before", None)  # Preserve existing reviewed manifest identities.
        return result


class DetailScope(StrictModel):
    """Only one path segment per wildcard, never a host, query or action."""

    link: str = Field(min_length=1, max_length=64)
    path: str = Field(max_length=512, pattern=r"^/[a-zA-Z0-9_-]+(/([a-zA-Z0-9_-]+|\*))*/?$")
    max_visits: int = Field(strict=True, ge=1, le=MAX_RECORD_ROWS)

    def check_link(self, prefix, unique_by):
        if self.link != unique_by or not prefix or not self.path.startswith(prefix):
            raise ValueError("Details require a unique listing href covering the reviewed path.")


class DetailRead(DetailScope):
    static_listing: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    fields: dict[str, RecordExtractionField] = Field(min_length=1, max_length=MAX_RECORD_FIELDS)


def cell_limit(details: DetailRead | None, name: str) -> int:
    if details and name in details.fields and details.fields[name].source == "text":
        return MAX_DETAIL_CHARS
    return MAX_CELL_CHARS


class RecordExtraction(StrictModel):
    rows: str = Field(min_length=1, max_length=512)
    fields: dict[str, RecordExtractionField] = Field(min_length=1, max_length=MAX_RECORD_FIELDS)
    empty_selector: str | None = Field(default=None, min_length=1, max_length=512)
    duplicates: Literal["reject", "keep", "deduplicate"] = "reject"
    unique_by: str | None = None
    details: DetailRead | None = Field(default=None, exclude_if=lambda v: v is None)

    @property
    def all_fields(self):
        return self.fields | self.details.fields if self.details else self.fields

    def listing_output(self, output: StructuredOutput) -> StructuredOutput:
        if not self.details:
            return output
        fields = {name: output.record_fields[name] for name in self.fields}
        return output.model_copy(update={"items": RecordShape(properties=fields)})

    @model_validator(mode="after")
    def validate_extraction(self):
        validate_component_path(self.rows)
        validate_component_path(self.empty_selector)
        if any("{{" in text or "}}" in text for text in (self.rows, self.empty_selector or "")):
            raise ValueError("Record selectors must be fixed CSS, without templates.")
        if self.unique_by is not None and self.unique_by not in self.fields:
            raise ValueError("unique_by must name an extracted field.")
        if self.duplicates == "deduplicate" and self.unique_by is None:
            raise ValueError("Deduplication requires an explicit unique_by field.")
        if self.duplicates == "keep" and self.unique_by is not None:
            raise ValueError("Keeping duplicates cannot also declare a unique key.")
        if self.details:
            link = self.fields.get(self.details.link)
            self.details.check_link(link and link.path_prefix, self.unique_by)
            if self.fields.keys() & self.details.fields.keys() or self.duplicates != "deduplicate":
                raise ValueError("Use distinct detail fields and deduplicate by listing URL.")
        return self


DynamicPagingMode = Literal["scroll", "load_more"]


class ListingFilter(StrictModel):
    """All declared conditions must match the same validated row."""

    field: str = Field(min_length=1, max_length=64)
    op: Literal["eq", "contains", "gte", "lte"]
    value: ScalarValue

    @model_validator(mode="after")
    def check_value(self):
        if isinstance(self.value, str) and not 0 < len(self.value) <= 256:
            raise ValueError("Use a short, nonempty filter.")
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ValueError("Use a finite filter.")
        return self

    def accepts(self, kind: str) -> bool:
        if kind == "string":
            return isinstance(self.value, str) and self.op in {"eq", "contains"}
        if kind == "boolean":
            return type(self.value) is bool and self.op == "eq"
        return self.op != "contains" and (
            type(self.value) is int or (kind == "number" and type(self.value) is float)
        )

    def matches(self, row: RecordValue) -> bool:
        value = row[self.field]
        if value is None:
            return False
        if self.op == "contains":
            return self.value.casefold() in value.casefold()
        if self.op == "gte":
            return value >= self.value
        if self.op == "lte":
            return value <= self.value
        return value == self.value


class Paging(StrictModel):
    """Read bounded numbered pages, appended batches or overlapping row windows."""

    continuation: StrictBool = Field(default=False, exclude_if=lambda v: not v)
    numbered: StrictBool = Field(default=False, exclude_if=lambda v: not v)
    container_selector: str | None = Field(
        default=None, min_length=1, max_length=512, exclude_if=lambda v: v is None
    )
    control_scope: str | None = Field(
        default=None, min_length=1, max_length=512, exclude_if=lambda v: v is None
    )
    position_attribute: str | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        pattern=r"^(aria-posinset|aria-rowindex|data-[a-z][a-z0-9-]{0,47})$",
    )
    filters: list[ListingFilter] = Field(
        default_factory=list, max_length=8, exclude_if=lambda v: not v
    )

    # Omit the default to preserve existing reviewed manifest digests.
    mode: DynamicPagingMode | None = Field(default=None, exclude_if=lambda value: value is None)
    next_selector: str | None = Field(default=None, min_length=1, max_length=512)
    end_selector: str | None = Field(default=None, min_length=1, max_length=512)
    page_parameter: str | None = Field(
        default=None, max_length=64, pattern=r"^[a-zA-Z][a-zA-Z0-9_]*$"
    )
    page_path: str | None = Field(default=None, max_length=512)
    max_pages: Annotated[int, Field(strict=True, ge=1, le=MAX_LISTING_BATCHES)]
    max_pages_input: str | None = Field(default=None, min_length=1, max_length=64)
    timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=300)]
    status_output: str = Field(min_length=1, max_length=64)

    def browser_config(self) -> dict:
        """Only pass DOM selectors and limits to the browser."""
        return self.model_dump(
            include={
                "mode",
                "next_selector",
                "end_selector",
                "position_attribute",
                "control_scope",
                "container_selector",
                "numbered",
            }
        )

    @model_validator(mode="after")
    def validate_paging(self):
        for selector in (self.container_selector, self.control_scope):
            validate_component_path(selector)
            if selector and ("{{" in selector or "}}" in selector):
                raise ValueError("Paging scopes must be fixed CSS.")
        if self.numbered and self.mode:
            raise ValueError("Numbered page controls require linked pagination.")
        if self.container_selector and self.mode != "scroll":
            raise ValueError("A scroll container requires scroll mode.")
        if self.position_attribute and not self.mode:
            raise ValueError("Row positions apply to in-place listings.")
        validate_component_path(self.next_selector)
        validate_component_path(self.end_selector)
        if not self.mode and not self.end_selector:
            raise ValueError("Numbered paging requires an explicit end marker.")
        if not self.mode and self.max_pages > 20:
            raise ValueError("Numbered paging is limited to 20 pages.")
        if self.mode == "scroll" and self.next_selector is not None:
            raise ValueError("Scrolling cannot select a link or button.")
        if self.mode != "scroll" and not self.next_selector:
            raise ValueError("Choose a fixed Next link or Load more button selector.")
        if self.mode:
            if self.page_parameter is not None or self.page_path is not None:
                raise ValueError("In-place paging cannot change the page URL.")
        elif (self.page_parameter is None) == (self.page_path is None):
            raise ValueError("Paging requires exactly one of page_parameter or page_path.")
        if self.page_path is not None and (
            not self.page_path.startswith("/")
            or self.page_path.startswith("//")
            or self.page_path.count("{page}") != 1
            or any(c in self.page_path.replace("{page}", "") for c in "{}?#\\")
            or any(part in {".", ".."} for part in self.page_path.split("/"))
        ):
            raise ValueError("page_path must be an absolute path with one {page} placeholder.")
        if any("{{" in s or "}}" in s for s in (self.next_selector or "", self.end_selector or "")):
            raise ValueError("Paging selectors must be fixed CSS, without templates.")
        if schema_field_name_error(self.status_output):
            raise ValueError("Paging status_output requires a public output name.")
        return self


class SearchControl(StrictModel):
    """The approved document, values or exact label for a fixed search target."""

    url: str = Field(min_length=1, max_length=2048)
    values: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        default_factory=list, max_length=50
    )
    label: Literal["Search", "Find", "Filter", "Apply filters", "Show results"] | None = None

    @model_validator(mode="after")
    def check_values(self):
        if bool(self.values) == bool(self.label) or len(set(self.values)) != len(self.values):
            raise ValueError("Choose unique search values or one approved button label.")
        if any(not value.strip() or not value.isprintable() for value in self.values):
            raise ValueError("Choose visible search values.")
        return self


class WorkflowStep(StrictModel):
    """One declared browser operation supported by the V0 contract."""

    id: str = Field(min_length=1)
    action: StepAction
    url: str | None = None
    selector: str | None = None
    value: str | None = None
    key: str | None = None
    text: str | None = None
    record: RecordExtraction | None = None
    paging: Paging | None = None
    search: SearchControl | None = Field(default=None, exclude_if=lambda value: value is None)
    for_each: ForEach | None = None
    timeout_seconds: PositiveInt
    risk: Risk
    idempotency: Idempotency
    retry: Retry
    confirmation: Confirmation

    @model_validator(mode="after")
    def validate_action_fields(self) -> WorkflowStep:
        """Require the declared selectors and values needed by each V0 action."""

        requirements = {
            StepAction.GOTO: ("url",),
            StepAction.SELECT: ("selector", "value", "search"),
            StepAction.FILL: ("selector", "value"),
            StepAction.PRESS: ("key",),
            StepAction.CLICK: ("selector",),
            StepAction.WAIT_FOR_TEXT: ("text",),
            StepAction.EXTRACT_TEXT: ("selector",),
            StepAction.EXTRACT_RECORDS: ("selector", "record"),
            StepAction.DOWNLOAD: ("selector",),
            StepAction.FOR_EACH: ("for_each",),
        }
        if self.search:
            if (
                self.action not in {StepAction.FILL, StepAction.SELECT, StepAction.CLICK}
                or not re.fullmatch(r"#[a-zA-Z][a-zA-Z0-9_-]{0,95}", self.selector or "")
                or (self.action == StepAction.CLICK) != bool(self.search.label)
                or (self.action == StepAction.CLICK and self.value is not None)
                or any(item is not None for item in (self.key, self.text, self.url))
            ):
                raise ValueError("Bind a fixed search control ID and its values or button label.")
        if self.for_each and self.action is not StepAction.FOR_EACH:
            raise ValueError("Only for_each accepts a collection plan.")
        missing = [field for field in requirements[self.action] if not getattr(self, field)]
        if missing:
            fields = ", ".join(missing)
            raise ValueError(f"Action '{self.action}' requires: {fields}.")
        if self.action is not StepAction.EXTRACT_RECORDS and self.record is not None:
            raise ValueError("Only extract_records can declare record extraction settings.")
        if self.paging is not None and self.action is not StepAction.EXTRACT_RECORDS:
            raise ValueError("Only extract_records can declare paging settings.")
        if self.action is StepAction.EXTRACT_RECORDS:
            validate_component_path(self.selector)
        if self.action is StepAction.EXTRACT_RECORDS and (
            not self.selector
            or len(self.selector) > 512
            or "{{" in self.selector
            or "}}" in self.selector
        ):
            raise ValueError(
                "A records area requires a fixed CSS selector of at most 512 characters."
            )
        return self

    @model_serializer(mode="wrap")
    def serialize_step(self, handler):
        result = handler(self)
        if self.for_each is None:
            result.pop("for_each", None)
        if self.record is None:
            result.pop("record", None)  # Existing scalar manifests retain their identity.
        if self.paging is None:
            result.pop("paging", None)
        return result


class SuccessAssertion(StrictModel):
    """A post-run assertion that must pass before reporting success."""

    id: str = Field(min_length=1)
    assertion: Literal["output_not_empty", "output_matches_schema"]
    field: str = Field(min_length=1)


class JsonProjection(StrictModel):
    """Map paths relative to each item of one reviewed JSON array."""

    columns: dict[str, str] = Field(min_length=1, max_length=MAX_RECORD_FIELDS)
    require: dict[str, str | StrictBool | Annotated[int, Field(strict=True)]] = Field(
        default_factory=dict, max_length=MAX_RECORD_FIELDS
    )
    duplicates: Literal["reject", "keep", "deduplicate"] = "keep"
    unique_by: str | None = None


class HttpLookup(StrictModel):
    """One reviewed GET with optional bounded extraction for independent listings."""

    projection: JsonProjection | None = Field(default=None, exclude_if=lambda v: v is None)
    choices: dict[str, dict[str, str]] | None = Field(
        default=None, min_length=1, max_length=50, exclude_if=lambda v: v is None
    )

    listing_only: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    url: str = Field(min_length=1, max_length=4096)
    fields: dict[str, Annotated[str, Field(min_length=1, max_length=128)]] = Field(min_length=1)
    timeout_seconds: float = Field(strict=True, gt=0, le=60)
    total_timeout_seconds: float = Field(strict=True, gt=0, le=300)

    @model_validator(mode="after")
    def check_budget(self) -> HttpLookup:
        if (self.projection or self.choices) and not self.listing_only:
            raise ValueError("JSON projections and choices require listing_only.")
        if self.listing_only:
            if self.timeout_seconds > self.total_timeout_seconds:
                raise ValueError("The HTTP timeout exceeds the total timeout.")
        elif self.timeout_seconds >= self.total_timeout_seconds:
            raise ValueError("Reserve time for the browser after the HTTP timeout.")
        return self


class Workflow(StrictModel):
    """Complete declarative contract compiled into a future MCP tool."""

    name: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_]*$")
    description: str = Field(min_length=1)
    version: PositiveInt
    risk: Risk
    manifest: Manifest
    permissions: Permissions
    inputs: dict[str, WorkflowInput]
    # Preserve existing reviewed manifests byte for byte when no lookup is declared.
    http: HttpLookup | None = Field(default=None, exclude_if=lambda value: value is None)
    steps: list[WorkflowStep]
    outputs: dict[str, OutputDefinition] = Field(min_length=1)
    success: list[SuccessAssertion] = Field(min_length=1)

    @property
    def http_listing(self) -> bool:
        return self.http is not None and self.http.listing_only

    @property
    def listing(self) -> bool:
        return (
            len(self.steps) == 2
            and self.steps[0].action == StepAction.GOTO
            and self.steps[1].action == StepAction.EXTRACT_RECORDS
            and getattr(self.outputs.get(self.steps[1].id), "type", None) == "array"
            and not self.http
        )

    @property
    def single_page_listing(self) -> bool:
        return self.listing and not self.steps[1].paging

    @property
    def details(self) -> DetailRead | None:
        return self.steps[-1].record.details if self.listing else None

    @property
    def static_listing(self) -> bool:
        """Detail workflows already store this restriction on their detail rule."""
        return self.permissions.static_only or bool(self.details and self.details.static_listing)

    @property
    def resumable(self) -> bool:
        return bool(self.steps and self.steps[-1].paging and self.steps[-1].paging.continuation)

    @property
    def listing_limit(self) -> int | None:
        """Upper bound on the optional count argument of an in-place listing."""
        if (
            self.steps
            and (paging := self.steps[-1].paging)
            and (paging.mode or paging.continuation)
        ):
            limit = self.outputs[self.steps[-1].id].max_items
            return min(limit, self.details.max_visits) if self.details else limit
        return None

    @property
    def inventory(self) -> ForEach | None:
        # Guided authoring can execute an empty suffix after its initial navigation.
        return self.steps[-1].for_each if self.steps else None

    @model_validator(mode="after")
    def validate_unique_identifiers(self) -> Workflow:
        """Keep step and assertion references stable for traces and diagnostics."""

        if not self.steps and not self.http_listing:
            raise ValueError("A browser workflow requires at least one step.")
        _require_unique([step.id for step in self.steps], "steps", "step")
        _require_unique([assertion.id for assertion in self.success], "success", "assertion")
        return self


def _require_unique(values: list[str], path: str, noun: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{path} contains duplicate {noun} identifiers.")
