"""Launch Chromium with its sandbox enabled for every browser session."""

from collections.abc import Sequence

from playwright.async_api import Browser, Playwright, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from browser_to_mcp.chromium_install import install_chromium, managed_runtime

LAUNCH_MESSAGES = {
    "chromium_missing": (
        "The required Chromium build is missing from this Playwright cache. "
        "Set PLAYWRIGHT_BROWSERS_PATH to a compatible cache root or run "
        "'browser-to-mcp init' for npm or 'uv run playwright install chromium' "
        "in a Python checkout. If the download was denied, check CDN or proxy access."
    ),
    "chromium_sandbox": (
        "Chromium could not initialize its sandbox. Use a non-root account and a host "
        "that allows sandboxed Chromium. On Linux check whether the host and "
        "container policies permit user namespaces. "
        "Keep the browser sandbox enabled."
    ),
    "chromium_permissions": (
        "The environment denied Chromium startup. Use the connected managed jobs server "
        "instead of starting a worker in an agent shell. Check host browser permissions "
        "with 'browser-to-mcp doctor' in a regular terminal. Keep sandboxing enabled."
    ),
    "chromium_crash": (
        "Sandboxed Chromium exited during startup, before opening a page. Compare "
        "'browser-to-mcp doctor' in a regular terminal with the worker environment. "
        "If only the agent shell fails, use the connected managed jobs server directly. "
        "If the server also fails, check its host policy. Do not disable sandboxing."
    ),
    "chromium_dependencies": (
        "Chromium is missing system libraries. Install the Playwright system dependencies "
        "for Chromium, then run 'browser-to-mcp doctor'."
    ),
    "chromium_display": (
        "Chromium needs a graphical session for this operation. Use a desktop session "
        "or run a headless replay instead."
    ),
    "chromium_startup": (
        "Could not start sandboxed Chromium. Run 'browser-to-mcp doctor' in the same "
        "environment and check browser permissions and system dependencies."
    ),
    "chromium_arguments": "Remove Chromium arguments that disable sandbox protections.",
}

_SANDBOX_DISABLING_FLAGS = frozenset(
    {
        "disable-gpu-sandbox",
        "disable-namespace-sandbox",
        "disable-seccomp-filter-sandbox",
        "disable-setuid-sandbox",
        "no-sandbox",
        "no-sandbox-and-elevated",
        "single-process",
    }
)


class ChromiumLaunchError(Exception):
    """A startup diagnostic safe to show without raw browser logs."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(LAUNCH_MESSAGES[code])


def _launch_failure(message: str) -> str:
    """Classify known errors without exposing Playwright's command line or browser logs."""
    details = message.lower()
    markers = {
        "chromium_missing": ("executable doesn't exist", "executable not found"),
        "chromium_dependencies": (
            "missing dependencies",
            "error while loading shared libraries",
            "library not loaded:",
        ),
        "chromium_display": ("missing x server", "without having a xserver running"),
        "chromium_sandbox": (
            "no usable sandbox",
            "running as root without",
            "failed to move to new namespace",
            "failed to create a user namespace",
            "sandbox initialization failed",
            "fatal:sandbox/linux/services/credentials.cc",
        ),
        "chromium_permissions": (
            "operation not permitted",
            "permission denied",
            "spawn eacces",
            "spawn eperm",
            "sandbox restriction",
            "deny(1) mach-lookup",
        ),
        "chromium_crash": ("signal=sigtrap", "trace/bpt trap", "exc_breakpoint"),
    }
    for code, patterns in markers.items():
        if any(pattern in details for pattern in patterns):
            return code
    return "chromium_startup"


async def launch_chromium(
    playwright: Playwright,
    *,
    headless: bool,
    channel: str | None = None,
    install_missing: bool = False,
    args: Sequence[str] = (),
) -> Browser:
    switches = {arg.strip().lstrip("-/").partition("=")[0].lower() for arg in args}
    if switches & _SANDBOX_DISABLING_FLAGS:
        raise ChromiumLaunchError("chromium_arguments")
    try:
        return await playwright.chromium.launch(
            headless=headless, chromium_sandbox=True, channel=channel, args=list(args) or None
        )
    except PlaywrightTimeoutError:
        raise
    except PlaywrightError as error:
        code = _launch_failure(str(error))
        if not (
            install_missing
            and headless
            and not channel
            and code == "chromium_missing"
            and managed_runtime()
        ):
            raise ChromiumLaunchError(code) from None
    await install_chromium()
    return await launch_chromium(playwright, headless=True, args=args)


async def check_chromium(*, channel: str | None = None) -> str:
    """Exercise the real sandbox with a blank tab. Never navigate to a website."""
    try:
        async with async_playwright() as playwright:
            browser = await launch_chromium(playwright, headless=True, channel=channel)
            try:
                await browser.new_page()
                return browser.version
            finally:
                await browser.close()
    except (PlaywrightError, OSError) as error:
        raise ChromiumLaunchError(_launch_failure(str(error))) from None
