"""Policy validation for workflow contracts before any browser is started."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from browser_to_mcp import listing_reads
from browser_to_mcp.browser_policy import request_violation
from browser_to_mcp.http_lookup.listing import endpoints, validate_projection
from browser_to_mcp.http_lookup.policy import validate_endpoint
from browser_to_mcp.models import (
    MAX_RECORD_ROWS,
    Confirmation,
    Idempotency,
    Permissions,
    Retry,
    Risk,
    StepAction,
    StructuredOutput,
    Workflow,
    schema_field_name_error,
)
from browser_to_mcp.observation.permissions import validate_frame_reads
from browser_to_mcp.url_templates import TEMPLATE_PATTERN, validate_url_template


class FailureCategory(StrEnum):
    SCHEMA = "schema"
    PERMISSION = "permission"
    POLICY = "policy"


@dataclass(slots=True)
class WorkflowValidationError(Exception):
    """A stable validation failure surfaced by the CLI and later MCP server."""

    category: FailureCategory
    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.category}: {self.path}: {self.message}"


def _reviewed_pages(workflow: Workflow) -> bool:
    choices = [name for name, field in workflow.inputs.items() if field.page_choices]
    if not choices:
        return False
    try:
        if not (
            workflow.permissions.static_only
            and workflow.single_page_listing
            and len(choices) == len(workflow.inputs) == 1
        ):
            raise ValueError
        url = workflow.steps[0].url
        if not url or TEMPLATE_PATTERN.findall(url) != choices:
            raise ValueError
        validate_url_template(url)
        for value in workflow.inputs[choices[0]].page_choices:
            # Reuse the exact-host HTTPS policy for every literal destination.
            validate_endpoint(
                TEMPLATE_PATTERN.sub(value, url),
                workflow.permissions.allowed_domains,
                listing_only=True,
            )
    except ValueError:
        raise WorkflowValidationError(
            FailureCategory.PERMISSION,
            "inputs",
            "Bind one reviewed page choice to a single HTML-only HTTPS listing.",
        ) from None
    return True


def validate_operation_policy(workflow: Workflow) -> set[str]:
    """Check every capability and budget, including at schema compilation."""

    if workflow.risk is not Risk.READ_ONLY:
        raise WorkflowValidationError(
            FailureCategory.POLICY,
            "risk",
            "V0 accepts only read_only workflows.",
        )

    reviewed_pages = _reviewed_pages(workflow)
    if workflow.http_listing:
        # No browser permissions or steps can be inherited from a reviewed page.
        domains = workflow.permissions.allowed_domains
        if (
            workflow.steps
            or (workflow.inputs and not workflow.http.choices)
            or workflow.permissions != Permissions(allowed_domains=domains)
        ):
            raise WorkflowValidationError(
                FailureCategory.PERMISSION,
                "http.listing_only",
                "Use only reviewed input choices and no browser permissions or steps.",
            )
        _validate_http(workflow)
        return set()

    if workflow.permissions.static_only and (
        not workflow.single_page_listing
        or (workflow.inputs and not reviewed_pages)
        or workflow.details
        or workflow.permissions.read_profile
        or workflow.permissions.frame_reads
        or workflow.permissions.resource_hosts
    ):
        raise WorkflowValidationError(
            FailureCategory.PERMISSION,
            "permissions.static_only",
            "HTML-only listings require one reviewed page without extra resources, "
            "frames, feeds or detail visits.",
        )

    for step in workflow.steps:
        if step.record and any(field.heading_link for field in step.record.all_fields.values()):
            if not workflow.permissions.static_only or "#" in (workflow.steps[0].url or ""):
                raise WorkflowValidationError(
                    FailureCategory.PERMISSION,
                    f"steps.{step.id}.record",
                    "Heading links require an HTML-only listing without a page fragment.",
                )
        if step.record and step.record.details:
            if (
                not workflow.listing
                or (
                    step.record.details.static_listing
                    and (step.paging or workflow.permissions.resource_hosts)
                )
                or workflow.permissions.frame_reads
                or workflow.permissions.read_profile
            ):
                raise WorkflowValidationError(
                    FailureCategory.PERMISSION,
                    f"steps.{step.id}.record.details",
                    "Detail reads require a browser listing without frame or API grants.",
                )
        if not isinstance(step.action, StepAction):
            raise WorkflowValidationError(
                FailureCategory.POLICY, f"steps.{step.id}", "Unsupported action."
            )
        if step.search or step.action == StepAction.SELECT:
            try:
                step.validate_action_fields()
            except ValueError as error:
                raise WorkflowValidationError(
                    FailureCategory.POLICY, f"steps.{step.id}.search", str(error)
                ) from error
    if any(s.search or s.action == StepAction.SELECT for s in workflow.steps):
        _validate_search(workflow)
    if rules := workflow.permissions.frame_reads:
        try:
            if (
                not (workflow.single_page_listing or workflow.listing_limit)
                or workflow.permissions.read_profile
                or workflow.permissions.downloads
                or (workflow.inputs and not workflow.listing_limit)
            ):
                raise ValueError("Frame reads require a fixed browser listing.")
            validate_frame_reads(rules, workflow.steps[0].url)
        except ValueError as error:
            raise WorkflowValidationError(
                FailureCategory.PERMISSION,
                "permissions.frame_reads",
                "Invalid listing frame scope.",
            ) from error

    key = workflow.permissions.read_profile
    try:
        profile = listing_reads.lookup(workflow.steps[0].url) if key else None
    except ValueError:
        profile = None
    if key is not None and (
        workflow.permissions.resource_hosts
        or workflow.http
        or workflow.permissions.downloads
        or len(workflow.steps) != 2
        or workflow.steps[0].action != StepAction.GOTO
        or workflow.steps[1].action != StepAction.EXTRACT_RECORDS
        or not (
            workflow.single_page_listing
            or (workflow.steps[1].paging and workflow.steps[1].paging.mode == "scroll")
        )
        or not profile
        or profile.key != key
    ):
        raise WorkflowValidationError(
            FailureCategory.PERMISSION,
            "permissions.read_profile",
            "Unknown or changed listing profile. Rebuild and review this workflow.",
        )
    if workflow.permissions.feed_only:
        record = workflow.steps[-1].record
        title = record.fields.get("title") if record else None
        if (
            not profile
            or not profile.supports_title_feed
            or not workflow.single_page_listing
            or workflow.inputs
            or not title
            or len(record.fields) != 1
            or title.source != "text"
            or title.selector != profile.title_selector
            or title.text_before
            or not title.normalize_whitespace
            or record.empty_selector
        ):
            raise WorkflowValidationError(
                FailureCategory.PERMISSION,
                "permissions.feed_only",
                "Feed-only reads require one reviewed GET without scripts and only a title field.",
            )
    if workflow.permissions.resource_hosts and not workflow.single_page_listing:
        raise WorkflowValidationError(
            FailureCategory.PERMISSION,
            "permissions.resource_hosts",
            "Extra resources require a single-page browser listing.",
        )

    disallowed_capabilities = (
        "uploads",
        "submit_forms",
        "send_messages",
        "spend_money",
        "requires_authentication",
    )
    for capability in disallowed_capabilities:
        if getattr(workflow.permissions, capability):
            raise WorkflowValidationError(
                FailureCategory.PERMISSION,
                f"permissions.{capability}",
                "V0 accepts only read-only capabilities.",
            )

    has_download_step = any(step.action is StepAction.DOWNLOAD for step in workflow.steps)
    if workflow.permissions.downloads and not has_download_step:
        raise WorkflowValidationError(
            FailureCategory.PERMISSION,
            "permissions.downloads",
            "Downloads permission is only valid for a download step.",
        )

    for step in workflow.steps:
        if step.risk is not Risk.READ_ONLY:
            raise WorkflowValidationError(
                FailureCategory.POLICY,
                f"steps.{step.id}.risk",
                "V0 accepts only read_only steps.",
            )
        # Preserve the more specific contradiction error before the V0 capability rule.
        if step.idempotency is Idempotency.NON_RETRYABLE and step.retry is not Retry.NONE:
            raise WorkflowValidationError(
                FailureCategory.POLICY,
                f"steps.{step.id}.retry",
                "A non_retryable step must declare retry: none.",
            )
        if step.retry is not Retry.NONE:
            raise WorkflowValidationError(
                FailureCategory.POLICY,
                f"steps.{step.id}.retry",
                "V0 does not support retries. Set retry to none.",
            )
        if step.confirmation is not Confirmation.NEVER:
            raise WorkflowValidationError(
                FailureCategory.POLICY,
                f"steps.{step.id}.confirmation",
                "V0 does not support confirmation-gated steps.",
            )
        if step.action is StepAction.DOWNLOAD and not workflow.permissions.downloads:
            raise WorkflowValidationError(
                FailureCategory.PERMISSION,
                f"steps.{step.id}",
                "A download step requires permissions.downloads to be true.",
            )
        if step.action is StepAction.GOTO:
            _validate_navigation(step.id, step.url, workflow)

    if workflow.http:
        _validate_http(workflow)

    inventory = any(step.for_each for step in workflow.steps)
    if inventory:
        from browser_to_mcp.inventory.schema import check_contract

        try:
            check_contract(workflow)
        except ValueError as error:
            raise WorkflowValidationError(
                FailureCategory.SCHEMA, "steps.for_each", "Invalid bounded inventory contract."
            ) from error
    elif any(field.type == "array" for field in workflow.inputs.values()):
        raise WorkflowValidationError(
            FailureCategory.SCHEMA, "inputs", "Category lists require an inventory loop."
        )

    producers = {step.id: step for step in workflow.steps}
    return _validate_paging_outputs(workflow, producers)


def validate_workflow_policy(workflow: Workflow) -> None:
    """Match outputs and assertions to the reviewed operations before dispatch."""
    paging_status = validate_operation_policy(workflow)
    producers = {step.id: step for step in workflow.steps}
    inventory = workflow.inventory
    for name, definition in workflow.outputs.items():
        name_error = schema_field_name_error(name)
        if name_error:
            raise WorkflowValidationError(FailureCategory.SCHEMA, f"outputs.{name}", name_error)
        if inventory or name in paging_status or workflow.http_listing:
            continue
        producer = producers.get(name)
        if producer is None or producer.action not in {
            StepAction.EXTRACT_TEXT,
            StepAction.EXTRACT_RECORDS,
            StepAction.DOWNLOAD,
        }:
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                f"outputs.{name}",
                "Every output requires an extraction or download step with the same ID.",
            )
        if isinstance(definition, StructuredOutput):
            if producer.action is not StepAction.EXTRACT_RECORDS or producer.record is None:
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA,
                    f"outputs.{name}",
                    "Structured outputs require an extract_records step with the same ID.",
                )
            if (
                (definition.max_items or 0) > MAX_RECORD_ROWS
                and producer.paging
                and not producer.paging.mode
            ):
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA,
                    f"outputs.{name}",
                    "Numbered listings allow up to 100 rows.",
                )
            fields = producer.record.all_fields
            if set(fields) != set(definition.record_fields):
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA,
                    f"steps.{name}.record.fields",
                    "Extracted fields must exactly match the record schema.",
                )
            for field, extraction in fields.items():
                if extraction.heading_link and definition.record_fields[field].nullable:
                    raise WorkflowValidationError(
                        FailureCategory.SCHEMA,
                        f"outputs.{name}.{field}",
                        "Heading links cannot be nullable.",
                    )
                if extraction.source == "class_token":
                    if definition.record_fields[field].type != "integer":
                        raise WorkflowValidationError(
                            FailureCategory.SCHEMA,
                            f"steps.{name}.record.fields.{field}",
                            "Mapped class tokens require an integer field.",
                        )
                elif (
                    extraction.source != "text" or workflow.permissions.feed_only
                ) and definition.record_fields[field].type != "string":
                    raise WorkflowValidationError(
                        FailureCategory.SCHEMA,
                        f"steps.{name}.record.fields.{field}",
                        "Titles and links require string fields.",
                    )
            if producer.record.unique_by is not None and (
                definition.record_fields[producer.record.unique_by].nullable
            ):
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA,
                    f"steps.{name}.record.unique_by",
                    "A record's unique key cannot be nullable.",
                )
            if definition.allow_empty:
                if not producer.record.empty_selector or not any(
                    a.field == name and a.assertion == "output_matches_schema"
                    for a in workflow.success
                ):
                    raise WorkflowValidationError(
                        FailureCategory.SCHEMA,
                        f"outputs.{name}.allow_empty",
                        "Empty lists need an empty_selector and an explicit schema success check.",
                    )
            elif producer.record.empty_selector:
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA,
                    f"steps.{name}.record.empty_selector",
                    "An empty marker requires allow_empty on an array output.",
                )
        elif producer.action is StepAction.EXTRACT_RECORDS:
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                f"outputs.{name}",
                "An extract_records step requires an object or array output.",
            )
        if producer.action is StepAction.DOWNLOAD and definition.type != "string":
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                f"outputs.{name}",
                "A download step can produce only a string filename output.",
            )

    for step in workflow.steps:
        if step.action is StepAction.EXTRACT_RECORDS and step.id not in workflow.outputs:
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                f"steps.{step.id}",
                "Record extraction requires a declared output with the same ID.",
            )

    for assertion in workflow.success:
        if assertion.assertion == "output_matches_schema" and (
            assertion.field in workflow.outputs
            and not isinstance(workflow.outputs[assertion.field], StructuredOutput)
        ):
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                f"success.{assertion.id}",
                "output_matches_schema is for structured outputs only.",
            )
        if assertion.field not in workflow.outputs:
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                f"success.{assertion.id}.field",
                f"Output field '{assertion.field}' is not declared.",
            )


def _validate_http(workflow: Workflow) -> None:
    lookup = workflow.http
    if set(lookup.fields) != set(workflow.outputs):
        raise WorkflowValidationError(
            FailureCategory.SCHEMA, "http.fields", "Map exactly the declared outputs."
        )
    if any(
        step.paging or step.for_each or step.action == StepAction.DOWNLOAD
        for step in workflow.steps
    ):
        raise WorkflowValidationError(
            FailureCategory.POLICY, "http", "HTTP lookups support one item without downloads."
        )
    try:
        if lookup.choices:
            endpoints(workflow)
        else:
            validate_endpoint(
                lookup.url, workflow.permissions.allowed_domains, listing_only=lookup.listing_only
            )
    except ValueError as error:
        raise WorkflowValidationError(FailureCategory.PERMISSION, "http.url", str(error)) from None
    if not lookup.choices and set(TEMPLATE_PATTERN.findall(lookup.url)) != set(workflow.inputs):
        raise WorkflowValidationError(
            FailureCategory.SCHEMA, "http.url", "Bind every declared input in the HTTP endpoint."
        )
    if lookup.listing_only:
        output = next(iter(workflow.outputs.values()))
        if (
            len(workflow.outputs) != 1
            or not isinstance(output, StructuredOutput)
            or output.type != "array"
            or output.allow_empty
            or output.sensitive
            or any(field.sensitive for field in output.record_fields.values())
        ):
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                "http.fields",
                "Map one JSON key to a nonempty array of public records.",
            )
        if lookup.projection:
            try:
                validate_projection(workflow)
            except ValueError as error:
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA, "http.projection", str(error)
                ) from None
    for definition in workflow.inputs.values():
        if not definition.required or definition.sensitive:
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                "http.url",
                "Use only required, public workflow inputs in the endpoint.",
            )


def _validate_search(workflow: Workflow) -> None:
    first = workflow.steps[0]
    if (
        first.action != StepAction.GOTO
        or not first.url
        or "{{" in first.url
        or "#" in first.url
        or workflow.http
        or workflow.permissions.downloads
        or workflow.permissions.frame_reads
        or workflow.permissions.read_profile
        or len(workflow.steps) > 20
    ):
        raise WorkflowValidationError(
            FailureCategory.POLICY,
            "steps",
            "Search requires one fixed public document without other capabilities.",
        )
    used = set()
    for step in workflow.steps[1:]:
        path = f"steps.{step.id}.search"
        if not step.search:
            if (
                step.action
                not in {
                    StepAction.WAIT_FOR_TEXT,
                    StepAction.EXTRACT_TEXT,
                    StepAction.EXTRACT_RECORDS,
                }
                or step.paging
                or (step.selector and "{{" in step.selector)
            ):
                raise WorkflowValidationError(
                    FailureCategory.POLICY,
                    path,
                    "Only reviewed search controls, waits and fixed reads are allowed.",
                )
            continue
        if first.url != step.search.url:
            raise WorkflowValidationError(
                FailureCategory.PERMISSION, path, "Search must stay on the approved document."
            )
        if match := TEMPLATE_PATTERN.fullmatch(step.value or ""):
            name = match.group(1)
            definition = workflow.inputs.get(name)
            if (
                not definition
                or not definition.required
                or definition.sensitive
                or definition.type != "string"
                or name in used
            ):
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA,
                    path,
                    "Bind each search input once as a required public string.",
                )
            used.add(name)
        elif step.value is not None and step.value not in step.search.values:
            raise WorkflowValidationError(
                FailureCategory.POLICY, path, "Choose a reviewed search value."
            )


def _validate_navigation(step_id: str, url: str | None, workflow: Workflow) -> None:
    if not url:
        raise WorkflowValidationError(
            FailureCategory.SCHEMA,
            f"steps.{step_id}.url",
            "A goto step requires a URL.",
        )

    try:
        validate_url_template(url)
    except ValueError as error:
        raise WorkflowValidationError(
            FailureCategory.SCHEMA,
            f"steps.{step_id}.url",
            str(error),
        ) from error

    violation = request_violation(
        TEMPLATE_PATTERN.sub("input", url),
        "GET",
        workflow.permissions.allowed_domains,
        navigation=True,
    )
    if violation:
        raise WorkflowValidationError(
            FailureCategory.PERMISSION,
            f"steps.{step_id}.url",
            violation.message,
        )

    for name in TEMPLATE_PATTERN.findall(url):
        definition = workflow.inputs.get(name)
        if definition is not None and not definition.required:
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                f"steps.{step_id}.url",
                f"URL template input '{name}' must be declared as required.",
            )


def _validate_paging_outputs(workflow: Workflow, producers: dict) -> set[str]:
    statuses = set()
    expected = {"pages_read": "integer", "complete": "boolean", "stop_reason": "string"}
    for step in workflow.steps:
        if step.paging is None:
            continue
        path = f"steps.{step.id}.paging"
        if (step.paging.mode or step.paging.continuation) and (
            [s.action for s in workflow.steps] != [StepAction.GOTO, StepAction.EXTRACT_RECORDS]
            or workflow.permissions.downloads
        ):
            raise WorkflowValidationError(
                FailureCategory.POLICY,
                path,
                "In-place paging requires one goto and one extract_records without downloads.",
            )
        limit_input = step.paging.max_pages_input
        if limit_input is not None:
            definition = workflow.inputs.get(limit_input)
            if (
                definition is None
                or definition.type != "integer"
                or definition.required
                or definition.sensitive
                or schema_field_name_error(limit_input)
                or any(
                    limit_input in TEMPLATE_PATTERN.findall(value or "")
                    for action in workflow.steps
                    for value in (
                        action.url,
                        action.selector,
                        action.value,
                        action.text,
                        action.key,
                    )
                )
                or sum(
                    s.paging is not None and s.paging.max_pages_input == limit_input
                    for s in workflow.steps
                )
                != 1
            ):
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA,
                    path,
                    "A page-limit input must be a unique optional public integer, "
                    "used only to lower this step's reviewed page limit.",
                )
        output = workflow.outputs.get(step.id)
        if (
            not isinstance(output, StructuredOutput)
            or output.type != "array"
            or step.record is None
            or step.record.duplicates != "deduplicate"
            or step.record.unique_by is None
        ):
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                path,
                "Paging requires an array and deduplicate with an explicit stable unique_by key.",
            )
        for condition in step.paging.filters:
            field = output.record_fields.get(condition.field)
            if (
                condition.field not in step.record.fields
                or field is None
                or field.sensitive
                or not condition.accepts(field.type)
            ):
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA,
                    path,
                    "Choose a public field and a compatible typed listing filter.",
                )
        if step.paging.mode or step.paging.continuation:
            count = workflow.inputs.get("count")
            if (
                count is None
                or count.type != "integer"
                or count.required
                or count.sensitive
                or limit_input == "count"
                or "count" in TEMPLATE_PATTERN.findall(workflow.steps[0].url or "")
            ):
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA,
                    path,
                    "Declare count as an optional public integer used only for the result limit.",
                )
        name = step.paging.status_output
        status = workflow.outputs.get(name)
        if name in producers or name in statuses:
            raise WorkflowValidationError(
                FailureCategory.SCHEMA, path, "Paging status outputs must have one unique owner."
            )
        fields = expected
        if step.paging.continuation:
            fields = {**expected, "next_cursor": "string"}
            cursor = workflow.inputs.get("cursor")
            token = (
                status.record_fields.get("next_cursor")
                if isinstance(status, StructuredOutput)
                else None
            )
            if (
                not cursor
                or cursor.type != "string"
                or cursor.required
                or not cursor.sensitive
                or cursor.min_length
                or "cursor" in TEMPLATE_PATTERN.findall(workflow.steps[0].url or "")
                or not token
                or not token.sensitive
                or not token.nullable
                or (workflow.permissions.frame_reads and not step.paging.mode)
            ):
                raise WorkflowValidationError(
                    FailureCategory.SCHEMA,
                    path,
                    "Continuation needs an optional sensitive cursor string and a nullable "
                    "sensitive next_cursor string, both reserved for paging.",
                )
        if (
            not isinstance(status, StructuredOutput)
            or status.type != "object"
            or {k: v.type for k, v in status.record_fields.items()} != fields
            or any(v.nullable for k, v in status.record_fields.items() if k in expected)
        ):
            raise WorkflowValidationError(
                FailureCategory.SCHEMA,
                path,
                "Declare status_output as an object with required pages_read (integer), "
                "complete (boolean), and stop_reason (string) fields.",
            )
        statuses.add(name)
    return statuses
