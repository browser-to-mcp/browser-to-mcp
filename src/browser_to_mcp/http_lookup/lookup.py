"""Map reviewed JSON keys to workflow outputs, without browser text coercion."""

from browser_to_mcp.http_lookup.client import LookupError, check_restrictions, fetch_json
from browser_to_mcp.http_lookup.listing import endpoints, project
from browser_to_mcp.models import OutputValue, Workflow
from browser_to_mcp.structured_outputs import OutputValidationError, validate_outputs


async def lookup(workflow: Workflow, url: str, *, choice=None) -> dict[str, OutputValue]:
    config = workflow.http
    if workflow.http_listing:
        approved = endpoints(workflow).get(choice) if config.choices else config.url
        if not approved or url != approved:
            raise LookupError("blocked_destination", "The reviewed listing URL changed.")
    data = await fetch_json(
        url,
        workflow.permissions.allowed_domains,
        timeout_seconds=workflow.http.timeout_seconds,
        mapped_keys=workflow.http.fields.values(),
        listing_only=workflow.http_listing,
        root_array=bool(config.projection and "$" in config.fields.values()),
    )
    try:
        if config.projection:
            mapped = project(workflow, data, config.choices[choice] if config.choices else {})
        else:
            mapped = {name: data[key] for name, key in config.fields.items() if key in data}
        return validate_outputs(workflow, mapped, typed_json=True)
    except OutputValidationError:
        # A malformed reply can hide a challenge under an unfamiliar key.
        check_restrictions(str(data))
        raise
