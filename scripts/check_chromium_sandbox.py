"""Fail early if the CI runner cannot start the project's sandboxed Chromium."""

import asyncio

from playwright.async_api import async_playwright

from browser_to_mcp.chromium import launch_chromium


async def main() -> None:
    async with async_playwright() as playwright:
        browser = await launch_chromium(playwright, headless=True)
        try:
            await browser.new_page()
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
