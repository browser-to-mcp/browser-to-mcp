"""Approve a search once, upgrade the npm build and replay by name and task."""

import asyncio
import json
import os
import shutil
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import pytest
from builder_site import serve
from installed_cli import command, copy_package, install, session
from job_board import BOARD, build, expected, keep, plan, prepare_checks
from mcp import McpError, types
from saved_search_report import RESTARTS, saved_search_report

from browser_to_mcp.evaluation.service import digest
from browser_to_mcp.library.store import Library
from browser_to_mcp.runtime.usage import ReplayUsage
from browser_to_mcp.tracing import WorkflowTrace

LIBRARY_TOOLS = ["job_search", "run_saved_task"]


def installed(tmp_path, project, prefix):
    cli = prefix / "bin/browser-to-mcp"
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("BROWSER_TO_MCP_", "OPENAI_", "KERNEL_", "PYTHONPATH"))
    }
    env.update(
        CODEX_HOME=str(tmp_path / "codex"),
        BROWSER_TO_MCP_HOME=str(tmp_path / "runtime"),
        BROWSER_TO_MCP_UV=shutil.which("uv"),
    )
    # Relabel a private copy to simulate the previous version without a registry download.
    install(copy_package(tmp_path / "previous"), prefix, "0.0.0", env)
    preview = command(cli, "connect", "codex", "--dry-run", cwd=project, env=env)
    return cli, env, json.loads(preview)["mcpServers"]


async def draft(entry, project, env, site, base):
    site.markup = BOARD
    site.styles["/board.css"] = "article { display: block }"
    async with session(entry, project, env) as client:
        saved = await build(client, base, static_only=True, temporary=False)
        assert saved["execution"]["result"] == expected(base)
        assert site.hits == ["/jobs", "/jobs"]
        await keep(client, saved)
    return project / ".browser-to-mcp-jobs" / saved["artifact"]["filename"]


def approve(cli, project, env, source, site, base):
    cases = project / "checks.json"
    cases.write_text(json.dumps(plan(base)))
    pin = digest(source.read_bytes())
    suite_pin = digest(cases.read_bytes())

    def enable(flag):
        return json.loads(
            command(
                cli,
                "library",
                "enable",
                source,
                cases,
                "--candidate-sha256",
                pin,
                "--suite-sha256",
                suite_pin,
                flag,
                cwd=project,
                env=env,
            )
        )

    preview = enable("--dry-run")
    assert preview["checks"] == ["jobs", "empty", "broken"]
    assert preview["domains"] == ["127.0.0.1"] and preview["static_only"] is True
    assert not {"resource_hosts", "frame_reads", "read_profile", "details"} & preview.keys()
    prepare_checks(site)
    approved = enable("--approve")
    assert approved["status"] == "enabled" and approved["version"] == 1
    assert site.hits == ["/jobs"] * 3
    site.mode = "normal"
    (loaded,) = Library(project / ".browser-to-mcp-library").published()
    assert loaded.publication.candidate_sha256 == pin
    assert loaded.publication.version == approved["version"]
    return loaded


def check_trace(path, loaded, site, outcome):
    trace = WorkflowTrace.model_validate_json(path.read_bytes())
    meta = trace.metadata
    assert meta.run_id == path.stem
    assert meta.publication == asdict(loaded.publication)
    assert meta.manifest_digest == loaded.manifest_digest
    assert meta.browser_name == "chromium"
    assert meta.usage == ReplayUsage(
        local_browser_launches=1, hosted_browser_requests=0, model_requests=0
    )
    assert site.hits == ["/jobs"]
    assert trace.verification["result"].stop_reason == outcome
    if outcome == "first_page":
        assert trace.status == "completed" and trace.error is None
        assert trace.verification["result"].request_satisfied is True
        assert trace.verification["result"].returned == 2
    else:
        assert trace.status == "failed" and trace.error and trace.outputs == {}
        assert trace.verification["result"].request_satisfied is None
    return trace


async def cancel_search(client, site, traces):
    before = set(traces.glob("*.json"))
    site.hits.clear()
    site.mode = "stall"
    # A single in-flight call. Cancelling the Python task alone never notifies the server.
    request_id = client._request_id
    pending = asyncio.create_task(client.call_tool("job_search", {}))
    try:
        async with asyncio.timeout(30):
            while not site.hits:
                if pending.done():
                    pytest.fail(f"Search stopped before navigation: {pending.result()}")
                await asyncio.sleep(0.05)
            await client.send_notification(
                types.ClientNotification(
                    types.CancelledNotification(
                        params=types.CancelledNotificationParams(requestId=request_id)
                    )
                )
            )
            with pytest.raises(McpError, match="Request cancelled"):
                await pending
            # The SDK can acknowledge cancellation before the browser finishes closing.
            while not (added := set(traces.glob("*.json")) - before):
                await asyncio.sleep(0.05)
            (path,) = added
            return path
    finally:
        site.release.set()
        if not pending.done():
            pending.cancel()
            with suppress(asyncio.CancelledError):
                await pending


async def replay_by_task(client, site, base, loaded, traces, report):
    task = {
        "start_url": base + "/jobs",
        "fields": {"title": {}, "job_url": {"link_path_prefix": "/jobs/"}},
        "unique_by": "job_url",
        "static_only": True,
    }
    site.markup = BOARD
    site.hits.clear()
    before = set(traces.glob("*.json"))
    lookup = await client.call_tool("run_saved_task", {"task": task, "lookup_only": True})
    assert not lookup.isError, lookup
    assert lookup.structuredContent["status"] == "matched"
    assert site.hits == [] and set(traces.glob("*.json")) == before
    report.lookup_checked = True

    # A changed title with the same links and count must come from a fresh read.
    site.markup = BOARD.replace("Designer", "Researcher", 1)
    result = await client.call_tool("run_saved_task", {"task": task})
    assert not result.isError, result
    assert result.meta["publication"] == asdict(loaded.publication)
    data = result.structuredContent
    assert data["status"] == "executed" and data["reused"] is True
    assert data["manifest_digest"] == loaded.manifest_digest
    assert data["outputs"] == {"result": expected(base, "Researcher")}
    assert data["elapsed_seconds"] > 0
    assert datetime.fromisoformat(data["fetched_at"]).tzinfo == UTC
    path = Path(data["trace_path"])
    assert set(traces.glob("*.json")) - before == {path}
    trace = check_trace(path, loaded, site, "first_page")
    assert trace.outputs == data["outputs"]
    assert result.meta["verification"]["result"] == trace.verification["result"].model_dump()
    report.record("by_task", trace)

    # A later denial must never return the previously successful rows.
    site.hits.clear()
    site.markup = None
    site.mode = "blocked"
    failure = await client.call_tool("run_saved_task", {"task": task})
    assert failure.isError and failure.meta["publication"] == asdict(loaded.publication)
    error = failure.structuredContent
    assert error["category"] == "permission" and "HTTP response 403" in error["message"]
    assert "outputs" not in error
    report.record("task_denied", check_trace(Path(error["trace_path"]), loaded, site, "blocked"))


async def exercise(entry, project, env, site, base, loaded, report):
    traces = project / ".browser-to-mcp-library/traces"
    publication = asdict(loaded.publication)
    paths = set()
    for number in range(1, RESTARTS + 1):
        title = f"Engineer {number}"
        site.markup = BOARD.replace("Designer", title, 1).replace(
            "/jobs/1", f"/jobs/{100 + number}"
        )
        rows = [
            {"title": title, "job_url": f"{base}/jobs/{100 + number}"},
            {"title": "Designer", "job_url": base + "/jobs/2"},
        ]
        site.hits.clear()
        async with session(entry, project, env) as client:
            assert [t.name for t in (await client.list_tools()).tools] == LIBRARY_TOOLS
            result = await client.call_tool("job_search", {})
            assert not result.isError, result
            assert result.meta["publication"] == publication
            data = result.structuredContent
            assert data["manifest_digest"] == loaded.manifest_digest
            assert data["outputs"] == {"result": rows}
            path = Path(data["trace_path"])
            assert path.parent == traces and path not in paths
            paths.add(path)
            trace = check_trace(path, loaded, site, "first_page")
            assert trace.outputs == data["outputs"]
            report.record("by_name", trace)
    assert set(traces.glob("*.json")) == paths
    print(f"All {len(paths)} searches matched the current page in order.")

    jobs = project / ".browser-to-mcp-jobs/jobs.sqlite3"
    before = digest(jobs.read_bytes())
    async with session(entry, project, env) as client:
        await replay_by_task(client, site, base, loaded, traces, report)
        assert digest(jobs.read_bytes()) == before
        for mode, outcome in (("broken_board", "failed"), ("blocked", "blocked")):
            site.hits.clear()
            site.mode = mode
            result = await client.call_tool("job_search", {})
            assert result.isError and result.meta["publication"] == publication
            error = result.structuredContent
            assert "outputs" not in error
            if mode == "broken_board":
                assert error["category"] == "assertion"
                assert error["path"] == "outputs.result.0.title"
            else:
                assert error["category"] == "permission"
                assert "HTTP response 403" in error["message"]
            trace = check_trace(Path(error["trace_path"]), loaded, site, outcome)
            assert trace.error.category == error["category"]
            report.record("missing_title" if mode == "broken_board" else "named_denied", trace)
        path = await cancel_search(client, site, traces)
        trace = check_trace(path, loaded, site, "cancelled")
        assert "cancelled" in trace.error.message
        report.record("cancelled", trace)
        assert [t.name for t in (await client.list_tools()).tools] == LIBRARY_TOOLS


def test_installed_saved_search(tmp_path):
    with saved_search_report() as report:
        verify_installed_search(tmp_path, report)


def verify_installed_search(tmp_path, report):
    project = tmp_path / "fresh project"
    project.mkdir()
    prefix = tmp_path / "npm prefix"
    cli, env, config = installed(tmp_path, project, prefix)
    with serve() as (site, base):
        source = asyncio.run(draft(config["browser-to-mcp-jobs"], project, env, site, base))
        loaded = approve(cli, project, env, source, site, base)
        offline = {**env, "UV_OFFLINE": "1", "npm_config_offline": "true"}
        package = copy_package(tmp_path / "current")
        install(package, prefix, None, offline)
        # Reopen the original launcher so a fallback to the previous runtime cannot pass.
        asyncio.run(
            exercise(config["browser-to-mcp"], project, offline, site, base, loaded, report)
        )
        manifest = json.loads((package / "dist/engine/manifest.json").read_text())
        (history,) = Path(env["BROWSER_TO_MCP_HOME"]).glob("managed-*/history.json")
        current, previous = json.loads(history.read_text())
        assert previous["name"].startswith("0.0.0-")
        assert current["name"].startswith(manifest["version"] + "-")
        assert f"-{manifest['revision']}-" in current["name"]
