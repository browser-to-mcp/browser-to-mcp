"""Map reviewed JSON keys to workflow outputs, without browser text coercion."""

from browser_to_mcp.http_lookup.client import check_restrictions, fetch_json
from browser_to_mcp.models import OutputValue, Workflow
from browser_to_mcp.structured_outputs import OutputValidationError, validate_outputs


async def lookup(workflow: Workflow, url: str) -> dict[str, OutputValue]:
    data = await fetch_json(
        url,
        workflow.permissions.allowed_domains,
        timeout_seconds=workflow.http.timeout_seconds,
        mapped_keys=workflow.http.fields.values(),
    )
    mapped = {name: data[key] for name, key in workflow.http.fields.items() if key in data}
    try:
        return validate_outputs(workflow, mapped, typed_json=True)
    except OutputValidationError:
        # A malformed reply can hide a challenge under an unfamiliar key.
        check_restrictions(str(data))
        raise
