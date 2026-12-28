"""Acquire one isolated browser. Never retry with another provider."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from playwright.async_api import async_playwright

from browser_to_mcp.runtime.usage import count_browser_request

from .lifecycle import close_resource, drain
from .providers.base import Provider
from .providers.interactive import InteractiveChromium
from .providers.local import LocalChromium
from .sessions import BrowserSession


@asynccontextmanager
async def open_browser(
    *,
    interactive: bool = False,
    provider: Provider | None = None,
    playwright_factory=async_playwright,
    deadline: float | None = None,
) -> AsyncIterator[BrowserSession]:
    """The caller owns the overall budget. Never reset it when starting a browser."""
    if provider is None:
        provider = InteractiveChromium() if interactive else LocalChromium()
    capabilities = provider.capabilities
    if capabilities.environment != "local":
        count_browser_request(local=False)
        raise ValueError("Only local execution is supported; hosted execution is unavailable.")
    if not capabilities.sandboxed or not capabilities.isolated:
        raise ValueError("An isolated, sandboxed browser is required.")
    if interactive != capabilities.requires_display:
        raise ValueError("Visible sessions require an explicit interactive request.")
    provider.preflight()
    resources = AsyncExitStack()
    session = None
    try:
        if deadline is not None and deadline <= asyncio.get_running_loop().time():
            raise TimeoutError
        async with asyncio.timeout_at(deadline):
            playwright = await resources.enter_async_context(playwright_factory())
            count_browser_request(local=True)
            browser = await provider.launch(playwright)
            resources.push_async_callback(close_resource, browser)
        session = BrowserSession(playwright, browser, resources)
        yield session
    finally:
        if session is not None:
            session.closed = True
        await drain(resources)
