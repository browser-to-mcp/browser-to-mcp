"""Exercise cancellation and the single deadline independently of network speed."""

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from lookup_site import EXPECTED, check

from browser_to_mcp import replay
from browser_to_mcp.replay import PlaywrightReplayEngine, WorkflowExecutionError, replay_workflow


async def wait_forever(*args):
    await asyncio.Event().wait()


def test_step_timeout_with_budget_runs_browser_once(loaded, launches):
    loaded.workflow.http.timeout_seconds = 0.02
    with patch("browser_to_mcp.http_lookup.client._request", wait_forever):
        result = asyncio.run(replay_workflow(loaded, ["item=book-42"]))
    launches.assert_awaited_once()
    check(result.outputs, EXPECTED["book-42"])
    assert [a.outcome for a in result.attempts] == ["timeout", "completed"]


@pytest.mark.parametrize("failure", ["connection_refused", "timeout"])
def test_unavailable_api_uses_one_reviewed_browser_attempt(loaded, launches, failure):
    async def fail(request):
        if failure == "timeout":
            raise httpx.ConnectTimeout("private endpoint")
        try:
            raise ConnectionRefusedError("private endpoint")
        except ConnectionRefusedError as exc:
            raise httpx.ConnectError("connection failed") from exc

    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", side_effect=fail) as get:
        result = asyncio.run(replay_workflow(loaded, ["item=book-42"]))
    get.assert_awaited_once()
    launches.assert_awaited_once()
    check(result.outputs, EXPECTED["book-42"])
    assert [a.outcome for a in result.attempts] == [failure, "completed"]


def test_refused_connection_with_implicit_transport_context(loaded, launches):
    async def refuse(request):
        try:
            try:
                raise ConnectionRefusedError("private endpoint")
            except ConnectionRefusedError as refusal:
                raise OSError("no connections") from refusal
        except OSError:
            raise httpx.ConnectError("unavailable") from None

    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", side_effect=refuse) as get:
        result = asyncio.run(replay_workflow(loaded, ["item=book-42"]))
    get.assert_awaited_once()
    launches.assert_awaited_once()
    assert [a.outcome for a in result.attempts] == ["connection_refused", "completed"]


def test_read_timeout_does_not_erase_a_restriction(loaded, launches):
    class SlowDenial(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"status":429}'
            raise httpx.ReadTimeout("private endpoint")

    response = httpx.Response(200, stream=SlowDenial())
    with (
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", return_value=response),
        pytest.raises(WorkflowExecutionError) as error,
    ):
        asyncio.run(replay_workflow(loaded, ["item=book-42"]))
    assert response.is_closed
    assert [a.outcome for a in error.value.attempts] == ["restricted"]
    launches.assert_not_called()


@pytest.mark.parametrize("timeout", ["asyncio", "httpx"])
def test_close_timeout_does_not_erase_a_denial(loaded, launches, timeout):
    class SlowClose(httpx.AsyncByteStream):
        async def aclose(self):
            if timeout == "asyncio":
                await wait_forever()
            raise httpx.ReadTimeout("private endpoint")

    loaded.workflow.http.timeout_seconds = 0.1

    response = httpx.Response(403, stream=SlowClose())
    with (
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", return_value=response),
        pytest.raises(WorkflowExecutionError) as error,
    ):
        asyncio.run(replay_workflow(loaded, ["item=book-42"]))
    assert response.is_closed
    assert [a.outcome for a in error.value.attempts] == ["restricted"]
    launches.assert_not_called()


def test_caller_deadline_preempts_http(loaded, launches, tmp_path):
    with (
        patch("browser_to_mcp.http_lookup.client._request", wait_forever),
        pytest.raises(WorkflowExecutionError) as error,
    ):
        asyncio.run(replay_workflow(loaded, ["item=book-42"], tmp_path, timeout_seconds=0.02))
    launches.assert_not_called()
    assert [a.outcome for a in error.value.attempts] == ["deadline"]
    assert "overall timeout" in error.value.message


def test_reviewed_deadline_also_controls_fallback(loaded, launches):
    loaded.workflow.http.timeout_seconds = 0.01
    loaded.workflow.http.total_timeout_seconds = 0.05
    with (
        patch("browser_to_mcp.http_lookup.client._request", wait_forever),
        patch.object(PlaywrightReplayEngine, "_run", wait_forever),
        pytest.raises(WorkflowExecutionError) as error,
    ):
        asyncio.run(replay_workflow(loaded, ["item=book-42"]))
    assert [a.outcome for a in error.value.attempts] == ["timeout", "deadline"]


@pytest.mark.parametrize("method", ["http", "playwright"])
def test_cancellation_stops_and_records_active_method(loaded, launches, tmp_path, method):
    async def run():
        started = asyncio.Event()

        async def block(*args):
            started.set()
            await wait_forever()

        target = (
            patch.object(replay, "lookup", block)
            if method == "http"
            else patch.object(PlaywrightReplayEngine, "_run", block)
        )
        with target:
            task = asyncio.create_task(replay_workflow(loaded, ["item=missing"], tmp_path))
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    launches.assert_not_called()
    trace = json.loads(next(Path(tmp_path).glob("*.json")).read_text())
    assert trace["outputs"] == {}
    assert "final_method" not in trace
    assert trace["attempts"][-1]["method"] == method
    assert trace["attempts"][-1]["outcome"] == "cancelled"


@pytest.mark.parametrize(
    "prefix",
    [
        b'{"message":"login required"',
        b'{"status":429}',
        b'{"statusCode":403',
        b'{"message":"rate_limit_exceeded"}',
        b'  \n <form><input type="password">',
    ],
)
def test_restriction_seen_before_stall_blocks_fallback(loaded, launches, prefix):
    class StalledBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b" "
            yield prefix
            await wait_forever()

    loaded.workflow.http.timeout_seconds = 0.1
    response = httpx.Response(200, stream=StalledBody())
    with (
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", return_value=response),
        pytest.raises(WorkflowExecutionError) as error,
    ):
        asyncio.run(replay_workflow(loaded, ["item=book-42"]))
    assert response.is_closed
    assert [a.outcome for a in error.value.attempts] == ["restricted"]
    launches.assert_not_called()
