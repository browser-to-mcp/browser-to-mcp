import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from lookup_site import EXPECTED, check, contract, write
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from browser_to_mcp import load_workflow
from browser_to_mcp.cli import run
from browser_to_mcp.replay import WorkflowExecutionError, replay_workflow


async def call(directory, item):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[
            str(Path(__file__).with_name("lookup_site.py")),
            "server",
            "--workflow-dir",
            str(directory),
            "--trace-dir",
            str(directory / "traces"),
        ],
        env={k: os.environ[k] for k in ["PLAYWRIGHT_BROWSERS_PATH"] if k in os.environ},
    )
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert [tool.name for tool in tools] == ["catalog_lookup"]
            return await session.call_tool("catalog_lookup", {"item": item})


@pytest.mark.parametrize(
    "item,source",
    [
        ("book-42", "http"),
        ("book-43", "http"),
        ("book-42", "playwright"),
        ("book-43", "playwright"),
        ("invalid", "playwright"),
        ("wrong", "playwright"),
        ("broken", None),
    ],
)
def test_cli_and_mcp(tmp_path, site, launches, capsys, item, source, monkeypatch):
    # Exercise the very same IDs and contracts when only the response changes.
    if source == "playwright" and item in EXPECTED:
        monkeypatch.setattr(site, "incomplete", True)
    path = write(tmp_path, contract(site))
    code = run(
        ["replay", str(path), "--trace-dir", str(tmp_path / "traces"), "--input", f"item={item}"]
    )
    output = capsys.readouterr()
    assert code == (0 if source else 1), output
    cli = json.loads(output.out if source else output.err)
    assert launches.await_count == int(source != "http")
    mcp = asyncio.run(call(tmp_path, item))
    assert mcp.isError == (source is None), mcp
    assert mcp.meta.get("final_method") == source
    for summary in (cli, mcp.meta):
        if source == "http":
            assert "recovery" not in summary
        else:
            recovery = summary["recovery"]
            assert recovery["reason"] == "malformed_response"
            assert recovery["strategies"] == ["http", "playwright"]
            assert recovery["remaining"]["attempts"] == 0
            assert recovery["remaining"]["wall_seconds"] >= 0
            assert recovery["outcome"] == ("completed" if source else "failed")
            assert "private-response-data" not in str(recovery)
    for result in (cli, mcp.structuredContent):
        text = Path(result["trace_path"]).read_text()
        assert "private-response-data" not in text
        assert "catalog.example.org" not in text
        trace = json.loads(text)
        attempts = trace["attempts"]
        assert trace.get("final_method") == source
        assert trace["schema_version"] == 4
        assert all(a["duration_seconds"] >= 0 for a in attempts)
        if source:
            expected = EXPECTED.get(item, EXPECTED["book-42"])
            check(result["outputs"], expected)
            check(trace["outputs"], expected)
            assert [a["status"] for a in trace["assertions"]] == ["passed"] * 4
        else:
            assert trace["outputs"] == {} and trace["screenshots"] == []
            assert "HTTP failed at outputs.price" in result["message"]
            assert "Playwright failed" in result["message"]
            assert "private-response-data" not in result["message"]
        if source == "http":
            assert len(attempts) == 1 and trace["actions"] == []
            assert trace["metadata"]["browser_name"] == "none"
        else:
            assert [a["method"] for a in attempts] == ["http", "playwright"]
            assert attempts[0]["outcome"] == (
                "invalid_json" if item == "invalid" else "invalid_output"
            )
            assert len(trace["actions"]) == 5
    assert sum(p.startswith("/books/") for p, h in site.requests) == (0 if source == "http" else 2)
    api = [h for p, h in site.requests if p.startswith("/api/")]
    assert len(api) == 2
    assert all(h["Host"] == f"catalog.example.org:{site.server_port}" for h in api)
    assert all("Cookie" not in h and "Authorization" not in h for h in api)


@pytest.mark.parametrize(
    "item",
    [
        "302",
        "401",
        "403",
        "407",
        "429",
        "500",
        "login",
        "challenge",
        "slow",
        "stalled",
        "oversize",
        "api-error",
        "server-error",
    ],
)
def test_stops_before_browser(loaded, launches, site, item, tmp_path):
    if item == "stalled":
        loaded.workflow.http.timeout_seconds = 0.5
    with pytest.raises(WorkflowExecutionError) as failure:
        asyncio.run(replay_workflow(loaded, [f"item={item}"], tmp_path))
    launches.assert_not_called()
    assert [req[0] for req in site.requests] == [f"/api/{item}"]
    text = Path(failure.value.trace_path).read_text()
    assert "private-response-data" not in text
    trace = json.loads(text)
    assert "final_method" not in trace and not trace["outputs"]
    assert len(trace["attempts"]) == 1
    if item == "stalled":
        assert trace["attempts"][0]["outcome"] == "restricted"
    assert trace["attempts"][0]["outcome"] in {
        "restricted",
        "redirect",
        "http_status",
        "too_large",
        "api_error",
    }


def array_contract(site):
    raw = contract(site)
    raw["steps"] = raw["steps"][:2]
    raw["steps"][1].update(
        id="books",
        action="extract_records",
        selector="main",
        record={
            "rows": "article",
            "empty_selector": ".empty",
            "fields": {"name": {"selector": "a"}},
        },
    )
    raw["outputs"] = {
        "books": {
            "type": "array",
            "max_items": 1,
            "allow_empty": True,
            "items": {"type": "object", "properties": {"name": {"type": "string"}}},
        }
    }
    raw["success"] = [dict(id="shape", field="books", assertion="output_matches_schema")]
    raw["http"]["fields"] = {"books": "results"}
    return raw


def test_explicit_empty_list(tmp_path, site, launches):
    loaded = load_workflow(write(tmp_path, array_contract(site)))
    result = asyncio.run(replay_workflow(loaded, ["item=empty"]))
    assert result.outputs == {"books": []}
    launches.assert_not_called()


def test_browser_denial_cannot_return_a_valid_looking_book(loaded, launches):
    with pytest.raises(WorkflowExecutionError, match="unsuccessful response") as error:
        asyncio.run(replay_workflow(loaded, ["item=browser-denied"]))
    launches.assert_awaited_once()
    assert [a.outcome for a in error.value.attempts] == ["invalid_output", "failed"]


def test_offline_evaluation_fixture_never_sends_http(tmp_path, site, launches):
    loaded = load_workflow(write(tmp_path, array_contract(site)))
    html = "<main><article><a>From the fixture</a></article></main>"
    result = asyncio.run(replay_workflow(loaded, ["item=empty"], evaluation_html=html))
    launches.assert_awaited_once()
    assert result.outputs == {"books": [{"name": "From the fixture"}]}
    assert site.requests == []


@pytest.mark.parametrize("item", EXPECTED)
def test_cli_and_mcp_browser_only_baseline(tmp_path, site, launches, capsys, item):
    raw = contract(site)
    del raw["http"]
    path = write(tmp_path, raw)
    args = ["replay", str(path), "--trace-dir", str(tmp_path / "traces"), "--input", f"item={item}"]
    assert run(args) == 0
    cli = json.loads(capsys.readouterr().out)
    mcp = asyncio.run(call(tmp_path, item))
    assert not mcp.isError
    launches.assert_awaited_once()
    for result in (cli, mcp.structuredContent):
        check(result["outputs"], EXPECTED[item])
        trace = json.loads(Path(result["trace_path"]).read_text())
        assert "attempts" not in trace and "final_method" not in trace
        assert len(trace["actions"]) == 5
    assert not any(path.startswith("/api/") for path, _ in site.requests)
