"""The browser starts with sandboxing and keeps launch failures actionable."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Error as PlaywrightError

from browser_to_mcp.chromium import ChromiumLaunchError, launch_chromium
from browser_to_mcp.recorder import session as recorder


@pytest.mark.parametrize("headless", [False, True])
def test_chromium_starts_with_sandboxing(headless):
    launch = AsyncMock()
    playwright = SimpleNamespace(chromium=SimpleNamespace(launch=launch))

    result = asyncio.run(launch_chromium(playwright, headless=headless))

    assert result is launch.return_value
    launch.assert_awaited_once_with(
        headless=headless, chromium_sandbox=True, channel=None, args=None
    )


@pytest.mark.parametrize(
    "flag", ["--no-sandbox", "-no-sandbox", "--disable-seccomp-filter-sandbox"]
)
def test_sandbox_disabling_switch_is_rejected_before_launch(flag):
    launch = AsyncMock()
    playwright = SimpleNamespace(chromium=SimpleNamespace(launch=launch))

    with pytest.raises(ChromiumLaunchError, match="Remove Chromium arguments"):
        asyncio.run(launch_chromium(playwright, headless=True, args=[flag]))

    launch.assert_not_awaited()


def test_recorder_explains_startup_failure_and_closes_playwright(monkeypatch):
    launch = AsyncMock(side_effect=PlaywrightError("Raw Chromium startup logs"))
    stop = AsyncMock()
    playwright = SimpleNamespace(chromium=SimpleNamespace(launch=launch), stop=stop)
    monkeypatch.setenv("DISPLAY", ":1")
    manager = AsyncMock()
    manager.__aenter__.return_value = playwright
    monkeypatch.setattr(recorder, "async_playwright", lambda: manager)

    messages = []

    async def record():
        async with recorder.RecordingSession(
            "https://example.com/", ["example.com"], notify=messages.append
        ) as session:
            assert session.ended.is_set()
            assert session.browser is None
            return await session.finish()

    draft = asyncio.run(record())

    assert draft.status == "partial"
    assert draft.events[0].code == "chromium_startup"
    assert len(messages) == 1
    assert "sandboxed Chromium" in messages[0]
    assert "Raw Chromium" not in messages[0]
    launch.assert_awaited_once_with(headless=False, chromium_sandbox=True, channel=None, args=None)
    manager.__aexit__.assert_awaited_once()


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("No usable sandbox! Permission denied", "chromium_sandbox"),
        ("Failed to move to new namespace: Operation not permitted", "chromium_sandbox"),
        ("FATAL:sandbox/linux/services/credentials.cc:131] Permission denied", "chromium_sandbox"),
        ("Running as root without --no-sandbox is not supported", "chromium_sandbox"),
        ("bootstrap_check_in: Permission denied", "chromium_permissions"),
        ("denied lookup: error = 159: Sandbox restriction", "chromium_permissions"),
        ("deny(1) mach-lookup process", "chromium_permissions"),
        ("process did exit: exitCode=null, signal=SIGTRAP", "chromium_crash"),
        ("EXC_BREAKPOINT (SIGTRAP)", "chromium_crash"),
        ("spawn EACCES", "chromium_permissions"),
        ("Host system is missing dependencies", "chromium_dependencies"),
        ("error while loading shared libraries", "chromium_dependencies"),
        ("Missing X server or $DISPLAY", "chromium_display"),
        ("Executable doesn't exist", "chromium_missing"),
        ("unknown failure", "chromium_startup"),
    ],
)
def test_startup_diagnostic_keeps_logs_private_and_never_retries(message, code):
    launch = AsyncMock(side_effect=PlaywrightError(f"{message} /private/secret"))
    playwright = SimpleNamespace(chromium=SimpleNamespace(launch=launch))
    with pytest.raises(ChromiumLaunchError) as raised:
        asyncio.run(launch_chromium(playwright, headless=True))
    assert raised.value.code == code
    assert "secret" not in str(raised.value)
    assert "--no-sandbox" not in str(raised.value)
    launch.assert_awaited_once_with(headless=True, chromium_sandbox=True, channel=None, args=None)


def test_doctor_reports_missing_browser_without_leaking_paths(monkeypatch, capsys, tmp_path):
    import json

    from browser_to_mcp.cli import run

    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "private-missing-path"))
    assert run(["doctor"]) == 2
    output = capsys.readouterr()
    assert not output.out
    assert "private-missing-path" not in output.err
    result = json.loads(output.err)
    assert result["category"] == "chromium_missing"
    assert "browser-to-mcp init" in result["message"]
    assert "PLAYWRIGHT_BROWSERS_PATH" in result["message"]
    assert "403" not in result["message"]


@pytest.mark.parametrize(
    "details, expected",
    [
        ("Download failed: server returned code 502", "HTTP 502"),
        ("Download failed: ECONNRESET", "HTTPS_PROXY"),
        ("EACCES: denied", "cannot write"),
        ("ENOSPC", "disk space"),
        ("unknown error", "chromium_install"),
        (
            "(playwright chromium v123) (playwright ffmpeg v456) server returned code 403",
            "ffmpeg v456. Download failed (HTTP 403 access denied)",
        ),
    ],
)
def test_managed_installer_diagnostics_do_not_expose_network_data(details, expected):
    from browser_to_mcp.chromium_install import install_diagnostic

    message = install_diagnostic(details + " https://user:secret@example.org/private")
    assert expected in message
    assert all(token not in message for token in ["secret", "private", "example.org", "v123"])


@pytest.mark.parametrize(
    "managed,reason,downloads",
    [
        (True, "Executable doesn't exist", 1),
        (False, "Executable doesn't exist", 0),
        (True, "No usable sandbox", 0),
    ],
)
def test_automatic_install_only_for_missing_managed_browser(
    monkeypatch, managed, reason, downloads
):
    from browser_to_mcp import chromium

    install = AsyncMock()
    monkeypatch.setattr(chromium, "managed_runtime", lambda: managed)
    monkeypatch.setattr(chromium, "install_chromium", install)
    launch = AsyncMock(side_effect=PlaywrightError(reason))
    playwright = SimpleNamespace(chromium=SimpleNamespace(launch=launch))
    with pytest.raises(ChromiumLaunchError):
        asyncio.run(launch_chromium(playwright, headless=True, install_missing=True))
    assert install.await_count == downloads
    assert launch.await_count == 1 + downloads
    assert all(call.kwargs["chromium_sandbox"] for call in launch.await_args_list)
