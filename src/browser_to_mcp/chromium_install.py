"""Install the pinned Playwright build for the npm-managed runtime only."""

import asyncio
import os
import re
import signal
import sys
from contextlib import suppress
from pathlib import Path


class ChromiumInstallError(Exception):
    """A diagnostic that never contains raw installer output."""


def managed_runtime() -> bool:
    return (Path(sys.prefix) / ".browser-to-mcp-managed").is_file()


def install_diagnostic(output: str) -> str:
    status = re.search(r"server returned code (\d{3})\b", output, re.I)
    if status or re.search(r"Download failed|Failed to download", output, re.I):
        builds = re.findall(
            r"\(playwright (chromium(?:-headless-shell)?|ffmpeg) (v\d{1,8})\)", output
        )
        target = " ".join(builds[-1]) if builds else "Playwright browser files"
        reason = f" (HTTP {status[1]})" if status else ""
        if status and status[1] == "403":
            reason = " (HTTP 403 access denied)"
        retry = (
            "Retry the command to install desktop Chromium."
            if target.startswith("chromium ")
            else "Retry 'browser-to-mcp init', then run 'browser-to-mcp doctor'."
        )
        return (
            f"chromium_download — {target}. Download failed{reason}. "
            "Check CDN access, HTTPS_PROXY or an approved PLAYWRIGHT_DOWNLOAD_HOST mirror. "
            "To reuse a compatible cache, set PLAYWRIGHT_BROWSERS_PATH to its root. " + retry
        )
    if re.search("ENOSPC", output, re.I):
        return "chromium_install — No space left for Chromium. Free disk space and retry setup."
    if re.search("EACCES|EPERM|EROFS", output, re.I):
        return (
            "chromium_install — Playwright cannot write to its cache. "
            "Set PLAYWRIGHT_BROWSERS_PATH to a writable directory."
        )
    return (
        "chromium_install — Playwright could not install Chromium. "
        "Check cache permissions, disk space and system dependencies."
    )


async def install_chromium(*, full: bool = False) -> None:
    if not managed_runtime():
        raise ChromiumInstallError("chromium_install — Requires an npm-managed environment.")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-IB",  # Isolated Python ignores PYTHONDONTWRITEBYTECODE from the launcher.
        "-m",
        "playwright",
        "install",
        "--no-progress",
        "--no-shell" if full else "--only-shell",
        "chromium",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        output = bytearray()
        while chunk := await process.stdout.read(65536):
            if len(output) < 1048576:
                output.extend(chunk)
        if await process.wait():
            raise ChromiumInstallError(install_diagnostic(output.decode(errors="replace")))
    finally:
        if process.returncode is None:
            # The installer spawns a Node downloader. Cancel the whole process group.
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()


if __name__ == "__main__":
    try:
        asyncio.run(install_chromium(full="--full" in sys.argv))
    except ChromiumInstallError as error:
        sys.exit(str(error))
