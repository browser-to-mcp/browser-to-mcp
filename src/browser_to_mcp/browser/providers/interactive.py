"""A dedicated local window for explicit recording and selection sessions."""

import os
import sys

from browser_to_mcp.chromium import ChromiumLaunchError, launch_chromium

from .base import Capabilities


class InteractiveChromium:
    capabilities = Capabilities(
        environment="local",
        sandboxed=True,
        isolated=True,
        requires_display=True,
    )

    def preflight(self) -> None:
        if sys.platform.startswith("linux") and not (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
        ):
            raise ChromiumLaunchError("chromium_display")

    async def launch(self, playwright):
        return await launch_chromium(playwright, headless=False)
