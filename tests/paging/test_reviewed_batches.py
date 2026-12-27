"""Receiver totals must still agree when the last batch is a different size."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

from browser_to_mcp import listing_reads
from browser_to_mcp.access.detection import Navigation


def test_changed_total_is_not_a_verified_end():
    rule = listing_reads.PROFILES[0]
    client = AsyncMock()
    response = client.fetch.return_value
    response.status = 200
    response.headers = {"content-type": "application/json", "access-control-allow-origin": "*"}
    response.body.return_value = b'{"total":19,"data":[{"job_name":"One"}]}'
    factory = AsyncMock()
    factory.new_context.return_value = client
    session = listing_reads.start_session(rule.key, rule.page, factory, 2)
    session.scripts.clear()
    session.total = 21
    session.pages = 1
    session.titles = ["role"] * 18
    session.advance()
    read = rule.requests[1]
    route = AsyncMock()
    route.request = MagicMock(
        method=read.method,
        resource_type=read.resource,
        url=read.url,
        post_data_buffer=read.body.encode(),
        headers={"content-type": "application/json"},
    )
    route.request.frame.url = rule.page
    boundary = MagicMock(access=Navigation(), access_stop=False, failure=None, closing=False)
    boundary.check_access = AsyncMock()
    asyncio.run(session.handle(route, boundary))
    boundary.deny.assert_called_once_with("listing_response")
    route.fulfill.assert_not_called()
    assert session.pages == 1
