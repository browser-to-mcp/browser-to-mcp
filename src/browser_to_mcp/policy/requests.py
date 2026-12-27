"""Decide before dispatch. An observed request is never a new permission."""

from browser_to_mcp.listing_reads.contracts import canonical, parse_json


def matches(read, request):
    if (
        request.url != read.url
        or request.resource_type != read.resource
        or request.method != read.method
    ):
        return False
    data = request.post_data_buffer
    if read.body is None:
        return data is None
    mime = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if not data or len(data) > 16384 or mime != "application/json":
        return False
    try:
        return canonical(parse_json(data)) == read.body
    except (ValueError, RecursionError, OverflowError):
        return False


def refusal(request, profile):
    if request.resource_type in {"fetch", "xhr"}:
        if request.method != "GET" or any(
            request.url.partition("?")[0] == r.url.partition("?")[0] for r in profile.requests
        ):
            return "listing_operation"
    elif request.method != "GET":
        return "write_request"
    return None
