"""Bounded retries apply to a single anonymous read, never to an action."""

import asyncio
import logging
from email.utils import formatdate
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout

from browser_to_mcp.access import retry, transport
from browser_to_mcp.browser_policy import BrowserBoundary


@pytest.mark.parametrize(
    ("status", "headers", "body", "seconds"),
    [
        (200, {}, b"", None),
        (301, {}, b"", None),
        (401, {}, b"", None),
        (403, {}, b"", 2),
        (403, {}, b"Forbidden", None),
        (403, {"retry-after": "1"}, b"", None),
        (408, {}, b"", 2),
        (429, {}, b"", None),
        (429, {"retry-after": "3"}, b"Too Many Requests", 3),
        (429, {"retry-after": "10"}, b"", 10),
        (429, {"retry-after": "11"}, b"", None),
        (429, {"retry-after": "-2"}, b"", None),
        (429, {"retry-after": "invalid"}, b"", None),
        (500, {}, b"", None),
        (502, {}, b"Bad Gateway", 2),
        (503, {}, b"503 Service Unavailable", 2),
        (503, {}, b"Verify you are human", None),
        (503, {"retry-after": "120"}, b"", None),
        (504, {}, b"", 2),
    ],
)
def test_response_policy(status, headers, body, seconds):
    assert retry.delay(1, status, headers, body) == seconds
    assert retry.delay(3, status, headers, body) is None


@pytest.mark.parametrize("header", sorted(retry.STOP_HEADERS))
def test_explicit_restriction_wins_over_an_empty_status(header):
    for status in (403, 503):
        assert retry.delay(1, status, {header: "private"}) is None


def test_wait_for_http_date(monkeypatch):
    monkeypatch.setattr(retry.time, "time", lambda: 100.5)
    assert retry.delay(1, 429, {"retry-after": formatdate(105, usegmt=True)}) == 5
    assert retry.delay(2, 503, {"retry-after": "1"}) == 5


def reply(status):
    return SimpleNamespace(
        status=status,
        headers={"content-length": "0"},
        headers_array=[{"name": "Content-Length", "value": "0"}],
        body=AsyncMock(return_value=b""),
        dispose=AsyncMock(),
    )


@pytest.fixture
def listing(monkeypatch):
    boundary = BrowserBoundary(["example.org"], requests_left=2)
    boundary.page = SimpleNamespace(is_closed=lambda: False, url="https://example.org/list")
    sleep = AsyncMock()
    monkeypatch.setattr(
        transport,
        "asyncio",
        SimpleNamespace(get_running_loop=asyncio.get_running_loop, sleep=sleep),
    )
    return boundary, sleep


@pytest.mark.parametrize("status", [200, 503, 403])
def test_three_attempts_share_one_budget(listing, status, caplog):
    boundary, sleep = listing
    first, last = reply(503), reply(status)
    send = AsyncMock(side_effect=[first, BrowserError("ECONNRESET PRIVATE"), last])
    with caplog.at_level(logging.INFO, logger=retry.__name__):
        assert asyncio.run(transport.fetch_public(boundary, send, timeout_ms=30000)) is last
    assert [v.args[0] for v in sleep.await_args_list] == [2, 5]
    assert "PRIVATE" not in caplog.text
    assert boundary.requests_left == 0 and send.await_count == 3
    assert [event.kind for event in boundary.access.events] == ["retry_2", "retry_3"]
    first.dispose.assert_awaited_once()
    last.dispose.assert_not_awaited()


@pytest.mark.parametrize("stop", ["deadline", "closed", "budget", "access", "changed", "cancel"])
def test_recheck_before_dispatch(listing, stop):
    boundary, sleep = listing
    first = reply(503)
    send = AsyncMock(return_value=first)
    url = boundary.page.url

    def interrupt(_):
        if stop == "closed":
            boundary.closing = True
        elif stop == "access":
            boundary.access.verification = True
        elif stop == "changed":
            boundary.page.url += "/next"
        elif stop == "cancel":
            raise asyncio.CancelledError

    if stop == "budget":
        boundary.requests_left = 0
    sleep.side_effect = interrupt
    timeout = 1000 if stop == "deadline" else 30000
    read = transport.fetch_public(boundary, send, timeout_ms=timeout, page_url=url)
    if stop == "cancel":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(read)
        first.dispose.assert_awaited_once()
    else:
        assert asyncio.run(read) is first
    if stop in {"deadline", "budget"}:
        sleep.assert_not_awaited()
    send.assert_awaited_once()


def test_only_retry_known_connection_failures(listing):
    boundary, sleep = listing
    send = AsyncMock(side_effect=[BrowserTimeout("timeout"), BrowserError("certificate error")])
    with pytest.raises(BrowserError, match="certificate error"):
        asyncio.run(transport.fetch_public(boundary, send, timeout_ms=30000))
    sleep.assert_awaited_once_with(2)
    assert send.await_count == 2


def test_one_recheck_after_empty_403_even_if_the_next_error_is_transient(listing):
    boundary, sleep = listing
    final = reply(502)
    send = AsyncMock(side_effect=[reply(403), final])
    assert asyncio.run(transport.fetch_public(boundary, send, timeout_ms=30000)) is final
    sleep.assert_awaited_once_with(2)
    assert boundary.requests_left == 1


@pytest.mark.parametrize(
    ("statuses", "headers", "body", "reason"),
    [
        ([403], {}, b"PRIVATE", "403 response was not empty"),
        ([403], {"set-cookie": "PRIVATE"}, b"", "response headers prevent retry"),
        ([403, 403], {}, b"", "a 403 after a retry is final"),
        ([502, 403], {}, b"", "a 403 after a retry is final"),
        ([502, 503, 403], {}, b"", "a 403 after a retry is final"),
    ],
)
@pytest.mark.parametrize("target", ["page", "feed"])
def test_denied_read_reports_attempts_without_response_data(
    listing, statuses, headers, body, reason, target
):
    boundary, _ = listing
    responses = [reply(status) for status in statuses]
    responses[-1].headers.update(headers)
    responses[-1].headers_array.extend({"name": k, "value": v} for k, v in headers.items())
    responses[-1].body.return_value = body
    send = AsyncMock(side_effect=responses)
    url = boundary.page.url if target == "feed" else None
    response = asyncio.run(transport.fetch_public(boundary, send, timeout_ms=30000, page_url=url))
    if target == "feed":
        boundary.access.document(200)
        boundary.access.dependency("https://data.example.org/PRIVATE", response.status)
    else:
        boundary.access.document(response.status)
    message = boundary.diagnostic().explain("failed")
    assert send.await_count == len(statuses)
    assert f"{target} attempts={len(statuses)}, retries={len(statuses) - 1}" in message
    assert reason in message and "PRIVATE" not in message


def test_profile_removed_before_retry(listing, monkeypatch):
    boundary, sleep = listing
    rule = SimpleNamespace(key="example", page=boundary.page.url)
    boundary.reads = SimpleNamespace(profile=rule)
    monkeypatch.setattr(transport.listing_reads, "matches", lambda *_: False)
    send = AsyncMock(return_value=reply(503))
    with pytest.raises(BrowserError):
        asyncio.run(transport.fetch_public(boundary, send, timeout_ms=30000, page_url=rule.page))
    assert boundary.failure.code == "listing_response"
    sleep.assert_awaited_once_with(2)
    send.assert_awaited_once()


@pytest.mark.parametrize("target", ["page", "feed"])
@pytest.mark.parametrize(
    ("headers", "indication"),
    [
        ({}, "unknown"),
        ({"cf-mitigated": "challenge"}, "verification_required"),
        ({"cf-mitigated": "PRIVATE"}, "unknown"),
        ({"www-authenticate": "Basic realm=PRIVATE"}, "authentication_requested"),
        ({"x-kernel-proxy-error": "network_policy_denied"}, "provider_denied"),
        ({"set-cookie": "PRIVATE", "x-PRIVATE": "PRIVATE"}, "unknown"),
    ],
)
def test_feed_only_denial_reports_only_fixed_signals(listing, target, headers, indication):
    boundary, sleep = listing
    boundary.feed_only = True
    denied = reply(403)
    denied.headers.update(headers)
    denied.headers_array.extend({"name": k, "value": v} for k, v in headers.items())
    send = AsyncMock(return_value=denied)
    url = boundary.page.url if target == "feed" else None
    assert (
        asyncio.run(transport.fetch_public(boundary, send, timeout_ms=30000, page_url=url))
        is denied
    )
    send.assert_awaited_once()
    sleep.assert_not_awaited()
    denied.body.assert_not_awaited()
    boundary.access.document(200 if url else 403)
    if url:
        boundary.access.dependency("https://data.example.org/PRIVATE", 403)
    message = boundary.diagnostic().explain("failed")
    assert f"{target} attempts=1, retries=0" in message
    assert "feed-only reads stop on 403" in message
    assert "body=empty" in message and f"indication={indication}" in message
    assert "PRIVATE" not in message
    assert all(key not in message for key in headers)
    if indication in {"verification_required", "provider_denied"}:
        assert f"[{indication}, execution" in message
    else:
        assert ("[blocked_dependency," if url else "[access_denied,") in message


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ([], "unknown_length"),
        ([("content-length", "3")], "nonzero_or_invalid"),
        ([("content-length", "0"), ("content-length", "0")], "duplicate_headers"),
        ([("transfer-encoding", "chunked"), ("content-length", "0")], "unknown_length"),
    ],
)
def test_unconfirmed_empty_denial_is_final(listing, fields, expected):
    boundary, sleep = listing
    denied = reply(403)
    denied.headers = dict(fields)
    denied.headers_array = [{"name": k, "value": v} for k, v in fields]
    send = AsyncMock(return_value=denied)
    assert asyncio.run(transport.fetch_public(boundary, send, timeout_ms=30000)) is denied
    send.assert_awaited_once()
    denied.body.assert_not_awaited()
    sleep.assert_not_awaited()
    assert f"body={expected}" in boundary.access.denial.detail


@pytest.mark.parametrize("initial", [[], [502]])
def test_challenge_always_stops_without_reading_body(listing, initial):
    boundary, sleep = listing
    denied = reply(403)
    denied.headers["cf-mitigated"] = "challenge"
    denied.headers_array.append({"name": "cf-mitigated", "value": "challenge"})
    send = AsyncMock(side_effect=[*(reply(status) for status in initial), denied])
    assert asyncio.run(transport.fetch_public(boundary, send, timeout_ms=30000)) is denied
    denied.body.assert_not_awaited()
    assert send.await_count == len(initial) + 1
    assert sleep.await_count == len(initial)
    boundary.access.document(403)
    message = boundary.diagnostic().explain("failed")
    assert "[verification_required, execution" in message
    assert f"page attempts={len(initial) + 1}, retries={len(initial)}" in message
    assert "HTTP response 403" in message and "cf-mitigated" not in message
