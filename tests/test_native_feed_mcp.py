"""Offline MCP execution with Chromium request and response events in place of a network."""

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import test_feed_mcp
from playwright.async_api import Error as PlaywrightError

from browser_to_mcp import listing_reads, replay
from browser_to_mcp.browser.providers.local import LocalChromium
from browser_to_mcp.listing_reads import Read, native

ORIGIN = "https://jobs.example.test"
FEED = "https://feeds.example.test/PRIVATE-feed"
PROFILE = replace(test_feed_mcp.PROFILE, requests=(Read(FEED, "fetch"),))
DATA = b'{"roles":[{"title":"Engineer","internal":"PRIVATE"},{"title":"Engineer"}]}'
native_server = test_feed_mcp.server


@pytest.fixture(autouse=True)
def cross_origin(monkeypatch):
    monkeypatch.setattr(test_feed_mcp, "PROFILE", PROFILE)


class Chromium:
    """Pause each request twice. Only an explicitly continued request reaches the server."""

    def __init__(self, case, monkeypatch):
        self.case = case
        self.monkeypatch = monkeypatch
        self.handlers = {}
        self.calls = []
        self.allowed = []
        self.blocked = []
        self.detach = AsyncMock()

    def on(self, event, handler):
        self.handlers[event] = handler

    async def send(self, method, params=None):
        self.calls.append((method, params))
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "top"}}}
        if method == "Fetch.continueRequest":
            self.allowed.append(params["requestId"])
        if method == "Fetch.failRequest":
            self.blocked.append(params["requestId"])
        if method == "Fetch.takeResponseBodyAsStream":
            assert params["requestId"] == "feed"
            return {"stream": "json"}
        if method == "IO.read":
            assert params["handle"] == "json"
            if self.case == "revoked_in_flight":
                self.monkeypatch.setattr(listing_reads, "PROFILES", ())
            data = b'{"invalid":"PRIVATE"}' if self.case == "malformed" else DATA
            chunk = data[: params["size"]]
            return {
                "base64Encoded": True,
                "data": base64.b64encode(chunk).decode(),
                "eof": len(chunk) == len(data),
            }
        return {}

    async def request(self, key, kind, url):
        headers = {}
        if kind == "Fetch":
            headers = {"Origin": ORIGIN, "Sec-Fetch-Mode": "cors"}
            if self.case == "credentials":
                headers["Cookie"] = "id=PRIVATE"
        event = {
            "requestId": key,
            "frameId": "top",
            "resourceType": kind,
            "request": {"url": url, "method": "GET", "headers": headers},
        }
        pause = self.handlers["Fetch.requestPaused"]
        await pause(event)
        if key not in self.allowed:
            assert key in self.blocked
            return None
        response = {"Content-Type": "text/html", "Set-Cookie": "id=PRIVATE"}
        if kind == "Fetch":
            response["Content-Type"] = "application/json"
            response["Access-Control-Allow-Origin"] = "null" if self.case == "cors" else ORIGIN
        status = 200
        if self.case == key:
            status = 403
            response["cf-mitigated"] = "challenge"
        if self.case == "denied" and key == "page":
            status = 403
        if self.case == "redirect" and key == "page":
            status = 302
            response["Location"] = "https://elsewhere.example.test/PRIVATE"
        await pause(
            {
                **event,
                "responseStatusCode": status,
                "responseHeaders": [{"name": k, "value": v} for k, v in response.items()],
            }
        )
        return None if key in self.blocked else Mock(status=status, url=url)


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "page",
        "feed",
        "denied",
        "revoked",
        "revoked_in_flight",
        "redirect",
        "credentials",
        "cors",
        "malformed",
        "oversize",
    ],
)
def test_cross_origin_feed_mcp(native_server, case, monkeypatch):
    cdp = Chromium(case, monkeypatch)
    if case == "oversize":
        monkeypatch.setattr(native, "MAX_BYTES", len(DATA) - 1)
    playwright = Mock(request=AsyncMock())
    browser = Mock(version="test", new_context=AsyncMock(), close=AsyncMock())
    context = browser.new_context.return_value
    context.on = Mock()
    context.new_cdp_session.return_value = cdp
    page = Mock(context=context, url="about:blank")
    page.is_closed.return_value = False
    page.locator.return_value.count = AsyncMock(return_value=0)
    request = Mock(url=FEED, response=AsyncMock())

    async def new_page():
        await context.on.call_args.args[1](page)
        return page

    async def goto(url, **kwargs):
        assert url == PROFILE.page
        response = await cdp.request("page", "Document", url)
        if not response:
            raise PlaywrightError("PRIVATE navigation error")
        page.url = url
        if case == "revoked":
            monkeypatch.setattr(listing_reads, "PROFILES", ())
        if case == "success":
            await cdp.request("extra", "Script", ORIGIN + "/PRIVATE.js")
        return response

    @asynccontextmanager
    async def expect_request(predicate, **kwargs):
        assert predicate(request)
        future = asyncio.get_running_loop().create_future()
        future.set_result(request)
        yield SimpleNamespace(value=future)

    async def evaluate(script, url=None):
        if url is None:
            return dict(
                verificationHeading=False,
                verificationTitle=False,
                loginPrompt=False,
                password=False,
                widget=False,
            )
        assert url == FEED
        request.response.return_value = await cdp.request("feed", "Fetch", url)

    context.new_page.side_effect = new_page
    page.goto, page.expect_request, page.evaluate = goto, expect_request, evaluate

    # Exercise the real browser manager and its usage counters without launching Chromium.
    driver = AsyncMock()
    driver.__aenter__.return_value = playwright
    monkeypatch.setattr(replay, "async_playwright", Mock(return_value=driver))
    monkeypatch.setattr(LocalChromium, "launch", AsyncMock(return_value=browser))
    result = asyncio.run(native_server.call_tool("read_titles", {}))
    payload = result.structuredContent
    raw = Path(payload["trace_path"]).read_text()
    assert "PRIVATE" not in raw and "PRIVATE" not in result.model_dump_json()
    trace = json.loads(raw)
    assert trace["metadata"]["feed_transport"] == "chromium"
    assert trace["metadata"]["usage"] == {
        "local_browser_launches": 1,
        "hosted_browser_requests": 0,
        "model_requests": 0,
    }
    browser.close.assert_awaited_once()
    driver.__aexit__.assert_awaited_once()
    assert browser.new_context.await_args.kwargs["java_script_enabled"] is False
    context.route.assert_not_awaited()
    context.new_cdp_session.assert_awaited_once_with(page)
    context.close.assert_awaited_once()
    playwright.request.new_context.assert_not_awaited()
    streamed = case in {"success", "malformed", "revoked_in_flight", "oversize"}
    feed_sent = streamed or case in {"feed", "cors"}
    assert cdp.allowed == (["page", "feed"] if feed_sent else ["page"])
    methods = [method for method, _ in cdp.calls]
    assert (
        methods.count("Fetch.takeResponseBodyAsStream")
        == methods.count("IO.close")
        == int(streamed)
    )
    for method, params in cdp.calls:
        if method == "Fetch.continueRequest":
            assert params["interceptResponse"] is True
        if method in {"Fetch.continueRequest", "Fetch.continueResponse", "Fetch.fulfillRequest"}:
            assert "PRIVATE" not in repr(params)
    releases = [p for method, p in cdp.calls if method == "Fetch.fulfillRequest"]
    if case == "success":
        assert not result.isError and payload["outputs"] == {"result": [{"title": "Engineer"}]}
        assert "extra" in cdp.blocked
        assert len(releases) == 1 and releases[0]["requestId"] == "feed"
        assert releases[0]["body"] == ""
        assert trace["verification"]["result"]["evidence"] == "feed_order"
        return
    assert result.isError and trace["outputs"] == {} and not releases
    assert trace["verification"]["result"]["returned"] == 0
    if case in {"page", "feed", "denied"}:
        target = "feed" if case == "feed" else "page"
        assert target in cdp.blocked and payload["category"] == "permission"
        code = "access_denied" if case == "denied" else "verification_required"
        assert f"[{code}, execution" in payload["message"]
        assert f"{target} attempts=1, retries=0" in payload["message"]
        assert "403" in payload["message"] and "cf-mitigated" not in raw
