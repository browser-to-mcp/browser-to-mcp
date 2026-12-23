"""Check the same sandboxed Chromium startup path as the dashboard and CLI."""

import asyncio

from browser_to_mcp.chromium import ChromiumLaunchError, check_chromium

if __name__ == "__main__":
    try:
        asyncio.run(check_chromium())
    except ChromiumLaunchError as error:
        raise SystemExit(f"{error.code} — {error}") from None
