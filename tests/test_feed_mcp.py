"""Run the MCP tool through the real route and feed policy with in-memory browser I/O."""

import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Error as PlaywrightError

from browser_to_mcp import listing_reads, replay
from browser_to_mcp.browser.sessions import BrowserSession
from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.listing_reads import Profile, Read, session
from browser_to_mcp.server import create_server

PROFILE = Profile(
    "example",
    "https://jobs.example.test/PRIVATE-page",
    (Read("https://jobs.example.test/PRIVATE-feed", "fetch"),),
    ("roles",),
    "title",
    25,
    ":scope",
)


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setattr(listing_reads, "PROFILES", (PROFILE,))
    step = dict(
        risk="read_only", idempotency="safe", confirmation="never", timeout_seconds=10, retry="none"
    )
    source = dict(
        name="read_titles",
        description="Read titles in feed order",
        version=1,
        manifest={"version": 1},
        risk="read_only",
        permissions=dict(
            allowed_domains=["jobs.example.test"], read_profile=PROFILE.key, feed_only=True
        ),
        inputs={},
        steps=[
            dict(step, id="open", action="goto", url=PROFILE.page),
            dict(
                step,
                id="result",
                action="extract_records",
                selector="main",
                record=dict(
                    rows="article",
                    fields={"title": {"selector": ":scope"}},
                    unique_by="title",
                    duplicates="deduplicate",
                ),
            ),
        ],
        outputs=dict(
            result=dict(
                type="array",
                items=dict(type="object", properties={"title": {"type": "string"}}),
                max_items=25,
            )
        ),
        success=[dict(id="check_result", assertion="output_not_empty", field="result")],
    )
    loaded, _ = check_candidate(json.dumps(source))
    return create_server([loaded], tmp_path / "traces")


def response(denied, mime, data):
    headers = {"content-type": mime, "set-cookie": "id=PRIVATE"}
    if denied:
        headers["cf-mitigated"] = "challenge"
    return Mock(
        status=403 if denied else 200,
        headers=headers,
        headers_array=[dict(name=k, value=v) for k, v in headers.items()],
        body=AsyncMock(return_value=b"PRIVATE" if denied else data),
        dispose=AsyncMock(),
    )


@pytest.mark.parametrize("case", ["success", "page", "feed", "timeout"])
def test_mcp_feed_execution(server, case, monkeypatch):
    document = response(case == "page", "text/html", b"<main></main>")
    feed = response(case == "feed", "application/json", b'{"roles":[{"title":"Developer"}]}')
    playwright = Mock(request=AsyncMock())
    client = playwright.request.new_context.return_value
    client.fetch.return_value = feed
    browser = Mock(version="test", new_context=AsyncMock())
    context = browser.new_context.return_value
    context.on = Mock()
    flags = dict(
        widget=False,
        password=False,
        loginPrompt=False,
        verificationHeading=False,
        verificationTitle=False,
    )
    page = Mock(url=PROFILE.page, evaluate=AsyncMock(return_value=flags))
    page.is_closed.return_value = False
    page.locator.return_value.count = AsyncMock(return_value=0)
    if case == "timeout":
        monkeypatch.setattr(session, "PAGE_CHECK_SECONDS", 0.01)
        page.locator.return_value.count.side_effect = asyncio.Event().wait

    route = AsyncMock()
    route.request = Mock(
        frame=page.main_frame,
        url=PROFILE.page,
        method="GET",
        resource_type="document",
        post_data_buffer=None,
        all_headers=AsyncMock(return_value={}),
    )
    route.request.is_navigation_request.return_value = True
    route.fetch.return_value = document

    async def new_page():
        await context.on.call_args.args[1](page)
        return page

    async def goto(url, **kwargs):
        assert url == PROFILE.page
        await context.route.await_args.args[1](route)
        if route.abort.await_count:
            raise PlaywrightError("PRIVATE navigation failed")
        return document

    context.new_page.side_effect = new_page
    page.goto = goto

    @asynccontextmanager
    async def open_browser(**kwargs):
        async with AsyncExitStack() as stack:
            yield BrowserSession(playwright, browser, stack)

    monkeypatch.setattr(replay, "open_browser", open_browser)
    result = asyncio.run(server.call_tool("read_titles", {}))
    payload = result.structuredContent
    raw = Path(payload["trace_path"]).read_text()
    assert "PRIVATE" not in raw and "PRIVATE" not in result.model_dump_json()
    trace = json.loads(raw)
    assert trace["metadata"]["feed_transport"] == "isolated_http"
    report = trace["verification"]["result"]
    route.fetch.assert_awaited_once()
    document.dispose.assert_awaited_once()
    context.close.assert_awaited_once()
    if case in {"page", "timeout"}:
        playwright.request.new_context.assert_not_awaited()
        client.fetch.assert_not_awaited()
    else:
        client.fetch.assert_awaited_once()
        assert client.fetch.await_args.args == (PROFILE.requests[0].url,)
        client.dispose.assert_awaited_once()
    if case == "success":
        assert not result.isError and payload["outputs"] == {"result": [{"title": "Developer"}]}
        assert report["evidence"] == "feed_order" and report["returned"] == 1
        return
    assert result.isError and trace["outputs"] == {}
    assert report["returned"] == 0
    assert trace["error"]["message"] == payload["message"]
    assert payload["path"] == ("steps.open" if case == "page" else "steps.result")
    if case == "timeout":
        assert payload["category"] == "runtime" and "page_check_timeout" in payload["message"]
        assert report["stop_reason"] == "failed"
    else:
        assert payload["category"] == "permission" and report["stop_reason"] == "blocked"
        assert f"{case} attempts=1, retries=0" in payload["message"]
        assert "indication=verification_required" in payload["message"]
        assert "[verification_required, execution" in payload["message"]
        if case == "page":
            assert "The page requires verification" in payload["message"]
            assert "HTTP response 403" in payload["message"]
        else:
            assert "The approved feed requires verification" in payload["message"]
            assert "HTTP response 200" in payload["message"]
            assert "resource HTTP 403" in payload["message"]
        assert "cf-mitigated" not in raw and "set-cookie" not in raw
        assert "challenge" not in raw and "The script or data changed" not in raw
        (document if case == "page" else feed).body.assert_not_awaited()
