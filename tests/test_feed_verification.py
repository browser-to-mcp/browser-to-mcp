"""A reviewed title feed requires a completed check of the current document."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout

from browser_to_mcp import listing_reads
from browser_to_mcp.access.detection import SIGNAL_KEYS, Navigation
from browser_to_mcp.browser_policy import BrowserBoundary
from browser_to_mcp.listing_reads import Profile, Read, session

CLEAR = dict.fromkeys(SIGNAL_KEYS, False)


@pytest.fixture
def boundary(monkeypatch):
    profile = Profile(
        "example",
        "https://example.test/jobs",
        (Read("https://example.test/feed", "fetch"),),
        ("roles",),
        "title",
        10,
        "a",
    )
    monkeypatch.setattr(listing_reads, "PROFILES", (profile,))
    reads = session.ListingSession(profile, AsyncMock(), batches=1)
    boundary = BrowserBoundary(["example.test"], reads=reads, feed_only=True, requests_left=1)
    boundary.access.document(200)
    boundary.page = Mock(url=profile.page, evaluate=AsyncMock(return_value=CLEAR))
    boundary.page.is_closed.return_value = False
    boundary.page.locator.return_value.count = AsyncMock(return_value=0)
    return boundary


def assert_no_feed(boundary):
    boundary.reads.factory.new_context.assert_not_awaited()
    assert boundary.requests_left == 1
    assert not boundary.reads.pending and not boundary.reads.titles


@pytest.mark.parametrize("phase", ["signals", "locator"])
def test_stalled_page_check_cancels_pending_work(boundary, monkeypatch, phase):
    cancelled = False

    async def stall(*args):
        nonlocal cancelled
        try:
            await asyncio.Future()
        finally:
            cancelled = True

    monkeypatch.setattr(session, "PAGE_CHECK_SECONDS", 0.01)
    operation = boundary.page.evaluate if phase == "signals" else boundary.page.locator().count
    operation.side_effect = stall
    with pytest.raises(ValueError, match="Feed unavailable"):
        asyncio.run(boundary.reads.read_titles(boundary))
    assert cancelled
    assert boundary.failure.code == "page_check_timeout"
    assert "timed out" in boundary.diagnostic().explain(boundary.failure.message)
    assert_no_feed(boundary)


@pytest.mark.parametrize(
    "signal, count, code",
    [
        (BrowserTimeout("PRIVATE"), 0, "page_check_timeout"),
        (BrowserError("PRIVATE"), 0, "page_check_failed"),
        (None, 0, "page_check_failed"),
        (CLEAR, BrowserTimeout("PRIVATE"), "page_check_timeout"),
        (CLEAR, BrowserError("PRIVATE"), "page_check_failed"),
        (CLEAR, None, "page_check_failed"),
        (CLEAR, 1, "restricted_page"),
        ({}, 0, "page_check_failed"),
        (CLEAR | {"password": "PRIVATE"}, 0, "page_check_failed"),
        (CLEAR | {"password": True, "loginPrompt": True}, 0, "restricted_page"),
        (CLEAR | {"verificationHeading": True, "verificationTitle": True}, 0, "restricted_page"),
    ],
)
def test_failed_page_checks_are_private_and_fail_closed(boundary, signal, count, code):
    boundary.page.evaluate.side_effect = [signal]
    boundary.page.locator().count.side_effect = [count]
    with pytest.raises(ValueError, match="Feed unavailable"):
        asyncio.run(boundary.reads.read_titles(boundary))
    assert boundary.failure.code == code
    assert "PRIVATE" not in boundary.diagnostic().explain(boundary.failure.message)
    assert_no_feed(boundary)


def test_same_url_navigation_invalidates_an_inflight_check(boundary):
    def navigate():
        boundary.access = Navigation("example.test", status=200)
        return 0

    boundary.page.locator().count.side_effect = navigate
    with pytest.raises(ValueError):
        asyncio.run(boundary.reads.read_titles(boundary))
    assert boundary.failure.code == "blocked_navigation"
    assert_no_feed(boundary)


def test_caller_cancellation_is_never_reclassified(boundary):
    boundary.page.locator().count.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(boundary.reads.read_titles(boundary))
    assert boundary.failure is None
    assert_no_feed(boundary)


def test_completed_check_allows_one_reviewed_read(boundary):
    client = boundary.reads.factory.new_context.return_value
    response = client.fetch.return_value
    response.status = 200
    response.headers = {"content-type": "application/json"}
    response.body.return_value = b'{"roles":[{"title":"Developer"}]}'
    assert asyncio.run(boundary.reads.read_titles(boundary)) == [{"title": "Developer"}]
    client.fetch.assert_awaited_once()
    client.dispose.assert_awaited_once()
    assert boundary.requests_left == 0
    assert boundary.failure is None


@pytest.mark.parametrize("case", ["timeout", "login", "revoked", "navigation", "replaced_tab"])
def test_unverified_final_page_withholds_rows(boundary, monkeypatch, case):
    client = boundary.reads.factory.new_context.return_value
    response = client.fetch.return_value
    response.status = 200
    response.headers = {"content-type": "application/json"}
    response.body.return_value = b'{"roles":[{"title":"Developer"}]}'
    if case == "timeout":
        boundary.page.evaluate.side_effect = [CLEAR, BrowserTimeout("PRIVATE")]
    elif case == "login":
        boundary.page.locator().count.side_effect = [0, 1]
    elif case == "revoked":
        client.dispose.side_effect = lambda: monkeypatch.setattr(listing_reads, "PROFILES", ())
    elif case == "replaced_tab":
        client.dispose.side_effect = lambda: setattr(boundary, "page", Mock(url=boundary.page.url))
    else:
        client.dispose.side_effect = lambda: setattr(boundary, "access", Navigation(status=200))
    with pytest.raises(ValueError):
        asyncio.run(boundary.reads.read_titles(boundary))
    client.fetch.assert_awaited_once()
    client.dispose.assert_awaited_once()
    assert boundary.failure and "PRIVATE" not in boundary.failure.message
