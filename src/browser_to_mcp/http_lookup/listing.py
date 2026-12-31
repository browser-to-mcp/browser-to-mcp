"""Closed URL choices and bounded field paths for a single public response."""

import re

from browser_to_mcp.http_lookup.client import _check_envelope
from browser_to_mcp.http_lookup.policy import validate_endpoint
from browser_to_mcp.models import Workflow
from browser_to_mcp.structured_outputs import OutputValidationError
from browser_to_mcp.url_templates import TEMPLATE_PATTERN, validate_url_template

# No traversal, wildcards or arbitrary indexing. [] unwraps exactly one item.
_PATH = re.compile(r"[a-zA-Z_][a-zA-Z_0-9-]*(?:\[\])?")
_TOKEN = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}")


def endpoints(workflow: Workflow) -> dict[str, str]:
    """Review the finite set in full before using any one binding."""
    config = workflow.http
    validate_url_template(config.url)
    keys = set(TEMPLATE_PATTERN.findall(config.url))
    if not keys or len(workflow.inputs) != 1:
        raise ValueError("Bind one input to a nonempty set of endpoint choices.")
    definition = next(iter(workflow.inputs.values()))
    if definition.type != "string" or definition.sensitive or not definition.required:
        raise ValueError("Endpoint choices require a public, required string input.")
    result = {}
    for label, values in config.choices.items():
        if (
            not _TOKEN.fullmatch(label)
            or len(label) < (definition.min_length or 1)
            or set(values) != keys
            or any(not _TOKEN.fullmatch(value) for value in values.values())
        ):
            raise ValueError("Review every label and bind every endpoint placeholder.")
        url = TEMPLATE_PATTERN.sub(lambda match: values[match[1]], config.url)
        if len(url) > 4096 or url in result.values():
            raise ValueError("Use distinct, bounded listing endpoints.")
        validate_endpoint(url, workflow.permissions.allowed_domains, listing_only=True)
        result[label] = url
    return result


def validate_projection(workflow: Workflow) -> None:
    config = workflow.http
    projection = config.projection
    output = next(iter(workflow.outputs.values()))
    if set(projection.columns) != set(output.record_fields):
        raise ValueError("Map exactly the declared JSON columns.")
    if projection.unique_by is not None:
        key = output.record_fields.get(projection.unique_by)
        if not key or key.nullable or projection.duplicates == "keep":
            raise ValueError("Duplicate checks require a non-nullable identity column.")
    for path in (*config.fields.values(), *projection.columns.values(), *projection.require):
        if path == "$":
            continue
        if (
            len(path) > 128
            or len(path.split(".")) > 8
            or not all(_PATH.fullmatch(part) for part in path.split("."))
        ):
            raise ValueError("Use $ or a bounded JSON path of named keys.")
    keys = set(TEMPLATE_PATTERN.findall(config.url))
    for value in projection.require.values():
        if isinstance(value, str) and ("{{" in value or "}}" in value):
            match = TEMPLATE_PATTERN.fullmatch(value)
            if not match or match[1] not in keys:
                raise ValueError("A row check must name a reviewed endpoint placeholder.")


def _select(item, path, location):
    if path == "$":
        return item
    for part in path.split("."):
        key = part.removesuffix("[]")
        if not isinstance(item, dict) or key not in item:
            raise OutputValidationError(location, "Missing JSON path.")
        item = item[key]
        if part != key:
            if not isinstance(item, list) or len(item) != 1:
                raise OutputValidationError(location, "Expected exactly one nested item.")
            item = item[0]
        if isinstance(item, dict):
            _check_envelope(item, ())
    return item


def project(workflow, data, bindings):
    config = workflow.http
    projection = config.projection
    ((name, path),) = config.fields.items()
    location = f"outputs.{name}"
    items = _select(data, path, location)
    if not isinstance(items, list) or not 1 <= len(items) <= workflow.outputs[name].max_items:
        raise OutputValidationError(location, "Expected a nonempty array within the row limit.")
    rows = []
    for index, item in enumerate(items):
        row = f"{location}.{index}"
        if isinstance(item, dict):
            _check_envelope(item, ())
        for field, expected in projection.require.items():
            actual = _select(item, field, row)
            if isinstance(expected, str) and (match := TEMPLATE_PATTERN.fullmatch(expected)):
                expected = bindings[match[1]]
                if type(actual) is int:
                    actual = str(actual)
            if type(actual) is not type(expected) or actual != expected:
                raise OutputValidationError(row, "A required JSON value did not match.")
        rows.append(
            {
                column: _select(item, key, f"{row}.{column}")
                for column, key in projection.columns.items()
            }
        )
    return {name: rows}
