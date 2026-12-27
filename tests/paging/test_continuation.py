"""Continuation is a short-lived position, never an input URL or a new browser grant."""

import asyncio
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from paging_site import contract, write_contract

from browser_to_mcp.loader import Publication
from browser_to_mcp.models import MAX_LISTING_SCAN_ROWS
from browser_to_mcp.operations import continuation
from browser_to_mcp.replay import WorkflowExecutionError, replay_workflow
from browser_to_mcp.validation import WorkflowValidationError


def resumable(site, *, dynamic=False):
    data = contract(site.base, style="load_more" if dynamic else "query")
    data["inputs"].update(
        count=dict(type="integer", required=False),
        cursor=dict(type="string", required=False, sensitive=True),
    )
    paging = data["steps"][1]["paging"]
    paging.update(continuation=True, max_pages_input="limit")
    data["inputs"]["limit"] = dict(type="integer", required=False)
    if dynamic:
        del paging["page_path"]
        paging.update(mode="load_more", next_selector="button.more")
    data["outputs"]["collection"]["properties"]["next_cursor"] = dict(
        type="string", nullable=True, sensitive=True
    )
    return data


def run(loaded, tmp_path, *args):
    return asyncio.run(replay_workflow(loaded, list(args), tmp_path / "traces"))


@pytest.mark.parametrize("dynamic", [False, True])
def test_resume_matches_uninterrupted_and_traces_hide_tokens(paging_site, tmp_path, dynamic):
    loaded = write_contract(tmp_path / "plan.yaml", resumable(paging_site, dynamic=dynamic))
    full = run(loaded, tmp_path, "case=full", "count=3")
    first = run(loaded, tmp_path, "case=full", "count=2")
    token = first.outputs["collection"]["next_cursor"]
    assert token and "http" not in token and token not in Path(first.trace_path).read_text()
    tail = run(loaded, tmp_path, "case=full", "count=2", "cursor=" + token)
    assert tail.outputs["collection"]["next_cursor"] is None
    assert tail.outputs["collection"]["complete"]
    assert token not in Path(tail.trace_path).read_text()
    assert first.outputs["products"] + tail.outputs["products"] == full.outputs["products"]


def test_invalid_scope_expiry_and_tampering_never_navigate(paging_site, tmp_path, monkeypatch):
    loaded = write_contract(tmp_path / "plan.yaml", resumable(paging_site))
    first = run(loaded, tmp_path, "case=full", "count=1")
    token = first.outputs["collection"]["next_cursor"]
    altered = ("A" if token[0] != "A" else "B") + token[1:]
    before = paging_site.hits.copy()

    def reject(plan=loaded, case="full", count=1, cursor=token, limit=20):
        with pytest.raises(WorkflowExecutionError) as error:
            run(
                plan,
                tmp_path,
                f"case={case}",
                f"count={count}",
                f"limit={limit}",
                "cursor=" + cursor,
            )
        assert error.value.category == "input" and error.value.path == "inputs.cursor"
        assert not error.value.actions and paging_site.hits == before

    reject(case="other")
    reject(count=2)
    reject(limit=1)
    reject(cursor=altered)
    reject(cursor="https://example.org/")
    reject(replace(loaded, publication=Publication("roles", 2, "different")))
    for change in ("version", "policy", "url"):
        plan = loaded.workflow.model_copy(deep=True)
        if change == "version":
            plan.version += 1
        elif change == "policy":
            plan.permissions.allowed_domains.append("example.org")
        else:
            plan.steps[0].url += "&new=1"
        reject(replace(loaded, workflow=plan))
    monkeypatch.setattr(continuation, "_TTL_SECONDS", -1)
    expired = run(loaded, tmp_path, "case=full", "count=1")
    before = paging_site.hits.copy()
    reject(cursor=expired.outputs["collection"]["next_cursor"])


def test_drift_in_the_same_batch_does_not_return_the_wrong_page(paging_site, tmp_path, monkeypatch):
    import paging_site as fixture

    loaded = write_contract(tmp_path / "plan.yaml", resumable(paging_site))
    first = run(loaded, tmp_path, "case=full", "count=1")
    token = first.outputs["collection"]["next_cursor"]
    products = list(fixture.PRODUCTS)
    products[0] = ("blue", "Updated title", "£12.50")
    monkeypatch.setattr(fixture, "PRODUCTS", products)
    with pytest.raises(WorkflowExecutionError) as failure:
        run(loaded, tmp_path, "case=full", "count=1", "cursor=" + token)
    report = failure.value.verification["products"]
    assert report.stop_reason == "source_changed" and report.returned == 0
    assert not paging_site.hits[("full", 2)]


@pytest.mark.parametrize(
    "dynamic,new_rows",
    [
        pytest.param(False, "wxyz", id="numbered"),
        pytest.param(True, "wxyz", id="load_more"),
        pytest.param(True, "x" * MAX_LISTING_SCAN_ROWS, id="truncated_before_checkpoint"),
    ],
)
def test_earlier_batch_cannot_finish_a_resumed_read(
    paging_site, tmp_path, monkeypatch, dynamic, new_rows
):
    import paging_site as fixture

    loaded = write_contract(tmp_path / "plan.yaml", resumable(paging_site, dynamic=dynamic))
    args = ("case=changing", "count=2")
    first = run(loaded, tmp_path, *args)
    assert first.outputs["collection"]["pages_read"] == 2
    token = first.outputs["collection"]["next_cursor"]
    assert token

    # New rows can fill another request, or hit the scan limit with only one unique row.
    original = fixture.markup
    extra = "".join(
        f'<article class="product"><a class="title" title="{name}" href="/products/{name}">'
        f'{name}</a><span class="price">£1.00</span></article>'
        for name in new_rows
    )

    def expanded(query, number, port):
        html = original(query, number, port)
        if number == 1:
            return html.replace('<section id="results">', '<section id="results">' + extra, 1)
        return html

    monkeypatch.setattr(fixture, "markup", expanded)
    with pytest.raises(WorkflowExecutionError) as failure:
        run(loaded, tmp_path, *args, "cursor=" + token)
    report = failure.value.verification["products"]
    assert report.stop_reason == "source_changed" and report.returned == 0
    assert report.request_satisfied is None
    assert failure.value.actions[-1].pages[-1].records_collected == 0


def test_cursor_cannot_be_an_address_or_public_trace_field(paging_site, tmp_path):
    data = resumable(paging_site)
    data["inputs"]["cursor"]["sensitive"] = False
    with pytest.raises(WorkflowValidationError):
        write_contract(tmp_path / "public.yaml", data)
    data = resumable(paging_site)
    data["steps"][0]["url"] += "&start={{cursor}}"
    with pytest.raises(WorkflowValidationError):
        write_contract(tmp_path / "address.yaml", data)


def test_live_stdio_session_resumes_with_the_same_server_key(paging_site, tmp_path):
    folder = tmp_path / "workflows"
    folder.mkdir()
    write_contract(folder / "listing.yaml", resumable(paging_site))

    async def exercise():
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-c",
                "from browser_to_mcp.cli import main; main()",
                "server",
                "--workflow-dir",
                str(folder),
                "--trace-dir",
                str(tmp_path / "traces"),
            ],
            env={k: os.environ[k] for k in ["PLAYWRIGHT_BROWSERS_PATH"] if k in os.environ},
        )
        async with (
            stdio_client(params) as (reader, writer),
            ClientSession(reader, writer) as client,
        ):
            await client.initialize()
            (tool,) = (await client.list_tools()).tools
            args = dict(case="full", count=1)
            first = await client.call_tool(tool.name, args)
            assert not first.isError
            token = first.structuredContent["outputs"]["collection"]["next_cursor"]
            second = await client.call_tool(tool.name, args | dict(cursor=token))
            assert not second.isError
            assert second.structuredContent["outputs"]["products"][0]["title"] == "Green Notebook"
            assert second.meta["verification"]["products"]["stop_reason"] == "requested_count"

    asyncio.run(exercise())


def test_cli_resumes_across_processes_with_a_private_key(paging_site, tmp_path):
    import json
    import secrets
    import subprocess

    directory = tmp_path / "cli"
    directory.mkdir()
    path = directory / "listing.yaml"
    write_contract(path, resumable(paging_site))
    key = secrets.token_hex(32)

    def invoke(*args):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from browser_to_mcp.cli import main; main()",
                "replay",
                str(path),
                "--input",
                "case=full",
                "--input",
                "count=1",
                "--trace-dir",
                str(directory / "traces"),
                *args,
            ],
            env={**os.environ, "BROWSER_TO_MCP_CURSOR_KEY": key},
            check=True,
            timeout=25,
            capture_output=True,
            text=True,
        )
        assert key not in result.stdout and key not in result.stderr
        return json.loads(result.stdout)["outputs"]

    first = invoke()
    token = first["collection"]["next_cursor"]
    second = invoke("--input", "cursor=" + token)
    assert first["products"][0]["title"] == "Blue Notebook"
    assert second["products"][0]["title"] == "Green Notebook"
    assert all(
        token not in t.read_text() and key not in t.read_text()
        for t in (directory / "traces").rglob("*.json")
    )
