"""Launch Chromium with its sandbox enabled for every browser session."""

from collections.abc import Sequence

from playwright.async_api import Browser, Playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

LAUNCH_MESSAGES = {
    "chromium_missing": "Chromium is not installed. Run 'uv run playwright install chromium'.",
    "chromium_startup": (
        "Could not start sandboxed Chromium. Run as a non-root user and check that your "
        "system allows Chromium to use its sandbox."
    ),
    "chromium_arguments": "Remove Chromium arguments that disable sandbox protections.",
}

_SANDBOX_DISABLING_FLAGS = frozenset(
    {
        "--disable-gpu-sandbox",
        "--disable-namespace-sandbox",
        "--disable-seccomp-filter-sandbox",
        "--disable-setuid-sandbox",
        "--no-sandbox",
        "--no-sandbox-and-elevated",
        "--single-process",
    }
)


class ChromiumLaunchError(Exception):
    """A startup diagnostic safe to show without raw browser logs."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(LAUNCH_MESSAGES[code])


async def launch_chromium(
    playwright: Playwright,
    *,
    headless: bool,
    channel: str | None = None,
    args: Sequence[str] = (),
) -> Browser:
    switches = {arg.strip().partition("=")[0].lower() for arg in args}
    if switches & _SANDBOX_DISABLING_FLAGS:
        raise ChromiumLaunchError("chromium_arguments")
    try:
        return await playwright.chromium.launch(
            headless=headless, chromium_sandbox=True, channel=channel, args=list(args) or None
        )
    except PlaywrightTimeoutError:
        raise
    except PlaywrightError as error:
        code = (
            "chromium_missing" if "Executable doesn't exist" in str(error) else "chromium_startup"
        )
        raise ChromiumLaunchError(code) from None
