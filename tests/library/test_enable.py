"""A starter needs the same independent checks and explicit approval as every other tool."""

import asyncio
import json
import os
import sys
from io import StringIO
from unittest.mock import AsyncMock

import pytest
from evaluation_site import candidate, serve, suite, write_candidate
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from browser_to_mcp.cli import run
from browser_to_mcp.evaluation.service import digest
from browser_to_mcp.library.store import Library


@pytest.fixture
def activation(tmp_path):
    with serve() as site:
        source = write_candidate(tmp_path / "catalog.yaml", candidate(site.base))
        plan = tmp_path / "plan.json"
        plan.write_text(json.dumps(suite(site.base)))
        directory = tmp_path / "private library"
        args = [
            "library",
            "--directory",
            str(directory),
            "enable",
            str(source),
            str(plan),
            "--candidate-sha256",
            digest(source.read_bytes()),
            "--suite-sha256",
            digest(plan.read_bytes()),
        ]
        yield directory, source, plan, args


def test_preview_and_refusal_have_no_side_effects(activation, monkeypatch, capsys):
    directory, _, _, args = activation
    evaluate = AsyncMock()
    monkeypatch.setattr("browser_to_mcp.library.enable.evaluate", evaluate)
    assert run([*args, "--dry-run"]) == 0
    review = json.loads(capsys.readouterr().out)
    assert review["status"] == "preview"
    assert review["domains"] == ["127.0.0.1"]
    assert review["checks"]
    monkeypatch.setattr("sys.stdin", StringIO("yes\n"))
    assert run(args) == 2
    assert "--approve" in capsys.readouterr().err
    assert not directory.exists()
    evaluate.assert_not_awaited()


@pytest.mark.parametrize("changed", ["workflow", "plan"])
def test_modified_files_rejected_before_browsing(activation, changed, monkeypatch):
    directory, source, plan, args = activation
    target = source if changed == "workflow" else plan
    target.write_bytes(target.read_bytes() + b"\n")
    evaluate = AsyncMock()
    monkeypatch.setattr("browser_to_mcp.library.enable.evaluate", evaluate)
    assert run([*args, "--approve"]) == 2
    assert not directory.exists()
    evaluate.assert_not_awaited()


def test_approved_starter_reuses_identical_draft_and_reconnects_once(
    activation, monkeypatch, capsys
):
    directory, source, _, args = activation
    library = Library(directory)
    original = library.import_draft(source, origin="previous manual import")
    assert run([*args, "--approve"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "enabled"
    [published] = library.published()
    assert published.workflow.name == result["tool"]
    assert published.publication.tool_id == original["tool"]["id"]
    assert published.publication.version == result["version"] == 1
    evaluate = AsyncMock()
    monkeypatch.setattr("browser_to_mcp.library.enable.evaluate", evaluate)
    assert run([*args, "--approve"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "already_enabled"
    evaluate.assert_not_awaited()
    history = library.history(published.publication.tool_id)
    assert [item["action"] for item in history] == ["import", "tested", "publish"]


def test_conflict_is_not_overwritten(activation, monkeypatch):
    directory, source, _, args = activation
    library = Library(directory)
    modified = directory / "custom.yaml"
    modified.write_bytes(source.read_bytes() + b"\n# customized\n")
    library.import_draft(modified, origin="my own workflow")
    evaluate = AsyncMock()
    monkeypatch.setattr("browser_to_mcp.library.enable.evaluate", evaluate)
    assert run([*args, "--approve"]) == 2
    assert library.published() == ()
    assert library.list()[0]["latest"] == 1
    evaluate.assert_not_awaited()


def test_failed_live_check_cannot_create_a_tool(activation, capsys):
    directory, _, plan, args = activation
    data = json.loads(plan.read_text())
    expected = data["cases"][0]["expected"]["outputs"]
    expected["products"][0]["title"] = "different product"
    plan.write_text(json.dumps(data))
    args[-1] = digest(plan.read_bytes())
    assert run([*args, "--approve"]) == 2
    assert "Nothing was published" in capsys.readouterr().err
    assert Library(directory).list() == []


def test_interactive_decline_after_checks_leaves_library_empty(activation, monkeypatch, capsys):
    directory, _, _, args = activation
    terminal = StringIO("yes\nno\n")
    monkeypatch.setattr(terminal, "isatty", lambda: True)
    monkeypatch.setattr("sys.stdin", terminal)
    assert run(args) == 2
    output = capsys.readouterr()
    assert "Publish '" in output.err
    assert "Cancelled" in output.err
    assert Library(directory).list() == []


def test_interactive_approval_makes_the_reviewed_workflow_callable_over_mcp(
    activation, monkeypatch, capsys, tmp_path
):
    directory, source, plan, args = activation
    case = json.loads(plan.read_text())["cases"][0]
    terminal = StringIO("yes\nyes\n")
    monkeypatch.setattr(terminal, "isatty", lambda: True)
    monkeypatch.setattr("sys.stdin", terminal)
    assert run(args) == 0
    enabled = json.loads(capsys.readouterr().out)
    assert enabled["status"] == "enabled"

    trace_dir = tmp_path / "traces"
    server = StdioServerParameters(
        command=sys.executable,
        args=[
            "-c",
            "from browser_to_mcp.cli import main; main()",
            "library",
            "--directory",
            str(directory),
            "server",
            "--trace-dir",
            str(trace_dir),
        ],
        env={k: os.environ[k] for k in ("PLAYWRIGHT_BROWSERS_PATH",) if k in os.environ},
    )

    async def invoke():
        async with stdio_client(server) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tool, lookup = (await session.list_tools()).tools
            assert lookup.name == "run_saved_task"
            assert tool.name == enabled["tool"]
            return await session.call_tool(tool.name, case["inputs"])

    response = asyncio.run(invoke())
    assert not response.isError
    assert response.structuredContent["outputs"] == case["expected"]["outputs"]
    publication = response.meta["publication"]
    assert publication["version"] == enabled["version"] == 1
    assert publication["candidate_sha256"] == digest(source.read_bytes())
    [trace] = trace_dir.glob("*.json")
    saved = json.loads(trace.read_text())
    assert saved["metadata"]["publication"] == publication
    assert "verification" not in response.structuredContent
    assert response.meta["verification"] == saved["verification"]
    assert response.meta["verification"]["products"]["stage"] == "execution"
