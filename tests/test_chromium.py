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
    manager = SimpleNamespace(start=AsyncMock(return_value=playwright))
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
    launch.assert_awaited_once_with(
        headless=False, chromium_sandbox=True, channel=None, args=None
    )
    stop.assert_awaited_once()
