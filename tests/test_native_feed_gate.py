"""Verify the native browser boundary without starting Chromium or visiting any site."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error as BrowserError

from browser_to_mcp import listing_reads
from browser_to_mcp.browser_policy import BrowserBoundary
from browser_to_mcp.jobs.models import JobError
from browser_to_mcp.jobs.runtime import JobBrowser
from browser_to_mcp.listing_reads import Profile, Read
from browser_to_mcp.listing_reads.session import ListingSession

URL = "https://jobs.example.org/jobs"
FEED = "https://data.example.org/list"
PROFILE = Profile("board", URL, (Read(FEED, "fetch"),), ("jobs",), "name", 10, "a")


def request(key="main", kind="Document", url=URL):
    return dict(
        requestId=key,
        resourceType=kind,
        frameId="root",
        request=dict(url=url, method="GET", headers={}),
    )


def response(event, *fields, status=200):
    return event | dict(
        responseStatusCode=status, responseHeaders=[dict(name=k, value=v) for k, v in fields]
    )


def setup(monkeypatch, *, feed=False, budget=2):
    monkeypatch.setattr(listing_reads, "PROFILES", (PROFILE,))
    boundary = BrowserBoundary(
        ["jobs.example.org"],
        document_only=not feed,
        static_prefix=not feed,
        frame_stage="inspection",
        requests_left=budget,
        feed_only=feed,
        reads=ListingSession(PROFILE, AsyncMock(), batches=1) if feed else None,
    )
    boundary.expect_document(URL)
    if not feed:
        boundary.enable_static_listing(URL)
    cdp = AsyncMock(on=Mock())
    cdp.send.return_value = {"frameTree": {"frame": {"id": "root"}}}
    page = Mock(
        url=URL,
        context=AsyncMock(),
        is_closed=Mock(return_value=False),
        evaluate=AsyncMock(return_value={}),
    )
    page.context.new_cdp_session.return_value = cdp
    boundary.page = page
    return boundary, cdp


def methods(cdp):
    return [call.args[0] for call in cdp.send.await_args_list]


def test_title_draft_uses_the_native_gate_before_navigation(monkeypatch):
    boundary, cdp = setup(monkeypatch, feed=True)
    job = JobBrowser(Mock(), boundary.page, boundary, listing=True)

    async def goto(url, **kwargs):
        assert "Fetch.enable" in methods(cdp)
        handler = cdp.on.call_args.args[1]
        await handler(request())
        await handler(response(request(), ("Content-Type", "text/html")))
        return SimpleNamespace(status=200)

    boundary.page.goto = AsyncMock(side_effect=goto)
    asyncio.run(job.goto(URL))
    boundary.page.context.new_cdp_session.assert_awaited_once_with(boundary.page)
    assert boundary.native_listing.document_ready


@pytest.mark.parametrize("case", ["valid", "challenge", "wrong_page", "setup_error", "revoked"])
def test_disposable_static_job_has_one_native_request(monkeypatch, case):
    b, cdp = setup(monkeypatch)
    if case == "setup_error":
        cdp.send.side_effect = BrowserError("PRIVATE")

    async def goto(url, **kwargs):
        handler = cdp.on.call_args.args[1]
        event = request()
        await handler(event)
        if case == "challenge":
            await handler(response(event, ("cf-mitigated", "challenge"), status=403))
            raise BrowserError("PRIVATE")
        await handler(
            response(
                event,
                ("Content-Type", "text/html"),
                ("Link", "PRIVATE"),
                ("Set-Cookie", "PRIVATE"),
                ("Content-Security-Policy", "img-src 'none'"),
            )
        )
        await handler(request("script", "Script", URL + "/app.js"))
        return SimpleNamespace(status=200)

    b.page.goto = AsyncMock(side_effect=goto)
    job = JobBrowser(Mock(), b.page, b, listing=True, static=True)
    if case == "revoked":
        b.close()
    if case == "valid":
        asyncio.run(job.goto(URL))
        assert b.failure is None and b.requests_left == 1
        assert methods(cdp).count("Fetch.continueRequest") == 1
        assert methods(cdp).count("Fetch.failRequest") == 1
        release = next(
            c.args[1] for c in cdp.send.await_args_list if c.args[0] == "Fetch.continueResponse"
        )
        policies = [
            h["value"] for h in release["responseHeaders"] if h["name"] == "Content-Security-Policy"
        ]
        assert len(policies) == 2 and "default-src 'none'" in policies[1]
        assert "PRIVATE" not in repr(release) and "connect-src" not in repr(release)
        return
    with pytest.raises((JobError, BrowserError)):
        asyncio.run(job.goto(URL + "/changed" if case == "wrong_page" else URL))
    if case == "challenge":
        assert "verification_required" in job.diagnostic().explain("failure")
        assert "Fetch.continueResponse" not in methods(cdp)
    else:
        b.page.goto.assert_not_awaited()
        assert "Fetch.continueRequest" not in methods(cdp)


@pytest.mark.parametrize(
    "case",
    [
        "foreign",
        "child",
        "redirected",
        "cookie",
        "authorization",
        "proxy",
        "post",
        "data",
        "entries",
        "budget",
        "second",
        "unexpected",
        "late",
        "duplicate_mime",
        "refresh",
        "attachment",
        "wrong_response",
    ],
)
def test_denied_native_requests_do_not_reach_the_site(monkeypatch, case):
    b, cdp = setup(monkeypatch, budget=0 if case == "budget" else 2)
    native = b.native_listing
    event = request()
    req = event["request"]
    if case == "foreign":
        req["url"] = URL + "?extra=1"
    if case == "child":
        event["frameId"] = "child"
    if case == "redirected":
        event["redirectedRequestId"] = "parent"
    if case in {"cookie", "authorization", "proxy"}:
        req["headers"] = {"Proxy-Authorization" if case == "proxy" else case.title(): "PRIVATE"}
    if case == "post":
        req["method"] = "POST"
    if case == "data":
        req["hasPostData"] = True
    if case == "entries":
        req["postDataEntries"] = [{}]
    if case == "unexpected":
        event = request("data", "Fetch", FEED)
    replies = {
        "duplicate_mime": ("Content-Type", "text/html"),
        "refresh": ("Refresh", "PRIVATE"),
        "attachment": ("Content-Disposition", "attachment"),
        "wrong_response": ("x", "PRIVATE"),
    }

    async def run():
        await native.attach(b.page, URL)
        if case == "second" or case in replies:
            await native.paused(request())
        if case == "late":
            b.close()
        if case in replies:
            if case == "wrong_response":
                event["requestId"] = "alien"
            await native.paused(response(event, ("content-type", "text/html"), replies[case]))
        else:
            await native.paused(event)

    asyncio.run(run())
    assert methods(cdp).count("Fetch.continueRequest") == int(case == "second" or case in replies)
    assert "Fetch.continueResponse" not in methods(cdp)
    assert methods(cdp)[-1] == "Fetch.failRequest"
    assert "PRIVATE" not in repr(cdp.send.await_args_list)


@pytest.mark.parametrize("case", ["premature", "origin", "mode", "repeat", "revoked", "changed"])
def test_feed_requires_live_approval_after_exact_html(monkeypatch, case):
    b, cdp = setup(monkeypatch, feed=True)
    native = b.native_listing

    async def run():
        await native.attach(b.page, URL)
        await native.paused(request())
        await native.paused(response(request(), ("Content-Type", "text/html")))
        native.reading = b.reads.pending = case != "premature"
        event = request("feed", "Fetch", FEED)
        event["request"]["headers"] = {"Origin": native.origin, "Sec-Fetch-Mode": "cors"}
        if case == "origin":
            event["request"]["headers"]["Origin"] = "null"
        if case == "mode":
            event["request"]["headers"]["Sec-Fetch-Mode"] = "no-cors"
        if case == "revoked":
            monkeypatch.setattr(listing_reads, "PROFILES", ())
        if case == "changed":
            b.page.url = URL + "/other"
        if case == "repeat":
            await native.paused(event)
            event["requestId"] = "extra"
        await native.paused(event)

    asyncio.run(run())
    assert b.failure
    assert methods(cdp).count("Fetch.continueRequest") == 1 + int(case == "repeat")
    assert methods(cdp)[-1] == "Fetch.failRequest"
    assert "Fetch.fulfillRequest" not in methods(cdp)
