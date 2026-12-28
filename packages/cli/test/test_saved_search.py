"""Install the npm build in isolation, approve once and check ten fresh MCP calls."""

import asyncio
import json
import os
import shutil
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path

import pytest
from builder_site import serve
from installed_cli import command, copy_package, install, session
from job_board import BOARD, build, expected, keep, plan, prepare_checks
from mcp import McpError, types

from browser_to_mcp.evaluation.service import digest
from browser_to_mcp.library.store import Library
from browser_to_mcp.runtime.usage import ReplayUsage
from browser_to_mcp.tracing import WorkflowTrace


def installed(tmp_path, project):
    prefix = tmp_path / "npm prefix"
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
    install(copy_package(tmp_path), prefix, None, env)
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
    print(
        json.dumps(
            dict(
                run=meta.run_id,
                version=meta.publication["version"],
                outcome=outcome,
                jobs=trace.verification["result"].returned if trace.error is None else None,
                seconds=round(meta.duration_seconds, 3),
                **meta.usage.model_dump(),
            )
        )
    )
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


async def exercise(entry, project, env, site, base, loaded):
    traces = project / ".browser-to-mcp-library/traces"
    publication = asdict(loaded.publication)
    paths = set()
    for number in range(1, 11):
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
            assert [t.name for t in (await client.list_tools()).tools] == ["job_search"]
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
    assert set(traces.glob("*.json")) == paths
    print(f"All {len(paths)} searches matched the current page in order.")

    site.markup = None
    async with session(entry, project, env) as client:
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
        path = await cancel_search(client, site, traces)
        trace = check_trace(path, loaded, site, "cancelled")
        assert "cancelled" in trace.error.message
        assert [t.name for t in (await client.list_tools()).tools] == ["job_search"]


def test_installed_saved_search(tmp_path):
    project = tmp_path / "fresh project"
    project.mkdir()
    cli, env, config = installed(tmp_path, project)
    with serve() as (site, base):
        source = asyncio.run(draft(config["browser-to-mcp-jobs"], project, env, site, base))
        loaded = approve(cli, project, env, source, site, base)
        offline = {**env, "UV_OFFLINE": "1", "npm_config_offline": "true"}
        asyncio.run(exercise(config["browser-to-mcp"], project, offline, site, base, loaded))
