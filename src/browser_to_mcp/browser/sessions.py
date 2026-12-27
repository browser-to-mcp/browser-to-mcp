"""A browser belongs to one invocation and can open exactly one context."""

from contextlib import AsyncExitStack

from playwright.async_api import Browser, BrowserContext, Playwright

from browser_to_mcp.browser_policy import BrowserBoundary

from .lifecycle import close_resource


class BrowserSession:
    def __init__(self, playwright: Playwright, browser: Browser, resources: AsyncExitStack):
        self.playwright = playwright
        self.browser = browser
        self._resources = resources
        self._used = False
        self.closed = False

    async def context(self, boundary: BrowserBoundary) -> BrowserContext:
        self._claim()
        context = await boundary.create_context(self.browser)
        self._resources.push_async_callback(close_resource, context)
        self._resources.callback(boundary.close)
        return context

    async def discovery_context(self) -> BrowserContext:
        """Native WebMCP metadata discovery has its own, non-workflow context."""
        self._claim()
        context = await self.browser.new_context()
        self._resources.push_async_callback(close_resource, context)
        return context

    def _claim(self):
        if self.closed or self._used:
            raise RuntimeError("A browser session cannot be reused.")
        self._used = True
