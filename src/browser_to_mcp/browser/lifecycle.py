"""Drain browser resources in reverse ownership order even on client disconnect."""

import asyncio
from contextlib import AsyncExitStack, suppress

from playwright.async_api import Error as PlaywrightError


async def close_resource(resource):
    # A crashed browser may have already closed the transport.
    with suppress(PlaywrightError):
        await resource.close()


async def drain(resources: AsyncExitStack) -> None:
    cleanup = asyncio.create_task(resources.aclose())
    try:
        await asyncio.shield(cleanup)
    except asyncio.CancelledError:
        # Don't orphan a cleanup task when cancellation arrives during close.
        await cleanup
        raise
