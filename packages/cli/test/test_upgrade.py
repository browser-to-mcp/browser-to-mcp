"""Replace a globally installed package without re-registering either server."""

import asyncio
import json
import os
import shutil
import sys
import tomllib
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from builder_site import expected_books, nested_books, proposal, task
from builder_site import serve as serve_products
from evaluation_site import serve, suite
from installed_cli import command, copy_package, install, session
from test_managed_mcp import call, poll

from browser_to_mcp.evaluation.service import digest
from browser_to_mcp.library.store import Library


def connect(cli, project, env):
    if not shutil.which("codex"):
        # CI without the Codex CLI still exercises exactly the two exported commands.
        preview = command(cli, "connect", "codex", "--dry-run", cwd=project, env=env)
        return json.loads(preview)["mcpServers"]
    command(cli, "connect", "codex", cwd=project, env=env)
    return {
        name: json.loads(command("codex", "mcp", "get", name, "--json", cwd=project, env=env))[
            "transport"
        ]
        for name in ("browser-to-mcp-jobs", "browser-to-mcp")
    }


async def managed_catalog(config, project, env, base):
    """Test the installed jobs server before publishing to the isolated project."""
    url = base + "/catalog?q=notebook&color=all"
    bindings = {
        "query": {"location": "query", "key": "q"},
        "color": {"location": "query", "key": "color"},
    }
    inputs = {
        "query": {"description": "Query", "example": "notebook"},
        "color": {"description": "Color", "example": "all"},
    }
    async with session(config["browser-to-mcp-jobs"], project, env) as client:
        for disposable in (True, False):
            definition = task(base) | dict(
                start_url=url, inputs={} if disposable else inputs, name="catalog_check"
            )
            initial = await call(
                client,
                "start_task_build_job",
                request_key=str(uuid4()),
                task=definition,
                retrieve=disposable,
                temporary=disposable,
                budgets={"browser_actions": 7},
            )
            job_id = initial["id"]
            assert (await poll(client, job_id))["state"] == "waiting_for_input"
            question = await call(client, "read_task_context", job_id=job_id)
            context = question.pop("context")
            assert context["strategy"]["paging"] == "numbered"
            plan = proposal() | {"area": "#results", "bindings": {} if disposable else bindings}
            await call(client, "submit_task_proposal", **question, proposal=plan)
            ready = await poll(client, job_id)
            assert ready["usage"]["model_requests"] == 0
            if disposable:
                assert ready["state"] == "completed" and not ready["artifact"]
                assert [row["title"] for row in ready["execution"]["result"]] == [
                    "Blue Notebook",
                    "Green Notebook",
                ]
                continue
            assert ready["state"] == "ready_for_review", ready
            await call(
                client,
                "answer_build_job",
                job_id=job_id,
                value="keep",
                question_id=ready["question"]["id"],
                revision=ready["revision"],
            )
            assert (await poll(client, job_id))["state"] == "completed"
            return project / ".browser-to-mcp-jobs" / ready["artifact"]["filename"]


async def check_nested_catalog(client):
    """After restart, verify the whole nested list and reject a missing final row."""
    with serve_products() as (site, base):
        # This script would remove the target if HTML-only reads executed site code.
        script = '<script>document.querySelector("#catalog").remove()</script>'
        for condition in ("complete", "short_selector", "changed_page"):
            site.markup = nested_books() + script
            site.hits.clear()
            initial = await call(
                client,
                "start_task_build_job",
                request_key=str(uuid4()),
                task=task(base, max_pages=1, max_items=500) | {"inputs": {}},
                retrieve=True,
                temporary=True,
                static_only=True,
                budgets={"browser_actions": 7},
            )
            job_id = initial["id"]
            waiting = await poll(client, job_id)
            assert waiting["state"] == "waiting_for_input", waiting
            question = await call(client, "read_task_context", job_id=job_id)
            context = question.pop("context")
            groups = context["untrusted_page"]["sampled_groups"]
            assert [g["count"] for g in groups] == [5, 276, 5, 5, 5, 5, 5]
            plan = proposal(paged=False) | {"bindings": {}}
            plan["record"]["rows"] = (
                "li:nth-child(-n+275)" if condition == "short_selector" else "li"
            )
            if condition == "changed_page":
                site.markup = nested_books(275) + script
            await call(client, "submit_task_proposal", **question, proposal=plan)
            done = await poll(client, job_id)
            assert done["temporary"] and not done["artifact"]
            assert done["usage"]["model_requests"] == 0
            assert site.hits == ["/books/?q=notebook"] * 2
            if condition != "complete":
                assert (
                    done["state"] == "failed" and done["error"]["code"] == "listing_incomplete"
                ), done
                assert not done.get("preview") and "result" not in done["execution"]
                continue
            assert done["state"] == "completed", done
            run = done["execution"]
            proof = run["verification"]
            assert run["status"] == "completed" and proof["stage"] == "execution"
            assert proof["request_satisfied"] is True and proof["requested_count"] is None
            assert run["verified_count"] == proof["unique_records"] == 276
            assert run["result"] == expected_books(base)


def catalog_plan(base):
    # Keep independent expected values. Builder drafts use the output name "result".
    plan = suite(base)
    for case in plan["cases"]:
        expected = case["expected"]
        if "outputs" in expected:
            outputs = expected["outputs"]
            outputs["result"] = outputs.pop("products")
        else:
            expected["path"] = expected["path"].replace("outputs.products.", "outputs.result.")
    return plan


def test_upgrade_in_place(tmp_path):
    package = copy_package(tmp_path)
    project = tmp_path / "original project"
    project.mkdir()
    prefix = tmp_path / "npm prefix"
    cli = prefix / "bin/browser-to-mcp"
    profile = tmp_path / "codex"
    profile.mkdir()
    home = tmp_path / "runtime"
    env = {
        **os.environ,
        "CODEX_HOME": str(profile),
        "BROWSER_TO_MCP_HOME": str(home),
        "BROWSER_TO_MCP_UV": shutil.which("uv"),
    }
    install(package, prefix, "0.0.1-alpha.10", env)
    config = connect(cli, project, env)
    config_file = profile / "config.toml"
    original = config_file.read_bytes() if config_file.exists() else None
    (managed,) = home.glob("managed-*")

    # Even with Chromium cached, run the nested Playwright installer after the
    # initial snapshot. Its imports must leave this runtime eligible for cleanup.
    (first_runtime,) = managed.glob("0.0.1-alpha.10-*")
    command(
        first_runtime / "bin/python",
        "-IB",
        "-m",
        "browser_to_mcp.chromium_install",
        cwd=project,
        env={**env, "PLAYWRIGHT_SKIP_BROWSER_GC": "1"},
    )

    def versions():
        return [
            r["name"].split("-" + sys.platform)[0]
            for r in json.loads((managed / "history.json").read_text())
        ]

    with serve() as site:
        source = asyncio.run(managed_catalog(config, project, env, site.base))
        cases = catalog_plan(site.base)
        plan = project / "cases.json"
        plan.write_text(json.dumps(cases))
        command(
            cli,
            "library",
            "enable",
            source,
            plan,
            "--candidate-sha256",
            digest(source.read_bytes()),
            "--suite-sha256",
            digest(plan.read_bytes()),
            "--approve",
            cwd=project,
            env=env,
        )
        (approved,) = Library(project / ".browser-to-mcp-library").published()
        assert approved.publication.version == 1
        assert approved.publication.candidate_sha256 == digest(source.read_bytes())
        jobs = config["browser-to-mcp-jobs"]
        library = config["browser-to-mcp"]
        offline = {**env, "UV_OFFLINE": "1", "npm_config_offline": "true"}

        def check_active(version):
            # One lease for the Node launcher and one for the live Python server.
            assert len(list(managed.glob(f".use-0.0.1-alpha.{version}-*"))) >= 2

        async def check_jobs(version, *, verify_listing=False):
            async with session(
                jobs, tmp_path, offline, expected_version=f"0.0.1-alpha.{version}"
            ) as client:
                assert "start_task_build_job" in {t.name for t in (await client.list_tools()).tools}
                check_active(version)
                if verify_listing:
                    await check_nested_catalog(client)

        async def check_library(settings, version):
            # A provider call would hit the same local receiver and fail the replay.
            settings = {
                **settings,
                "BROWSER_TO_MCP_MODEL_URL": site.base,
                "BROWSER_TO_MCP_PROVIDER": "llama_cpp",
            }

            async with session(
                library, tmp_path, settings, expected_version=f"0.0.1-alpha.{version}"
            ) as client:
                assert [t.name for t in (await client.list_tools()).tools] == [
                    "catalog_check",
                    "run_saved_task",
                ]
                check_active(version)
                for case in cases["cases"][:2]:
                    result = await client.call_tool("catalog_check", case["inputs"])
                    assert not result.isError
                    assert result.meta["publication"] == asdict(approved.publication)
                    assert result.structuredContent["manifest_digest"] == approved.manifest_digest
                    assert result.structuredContent["outputs"] == case["expected"]["outputs"]
                    assert result.structuredContent["duration_seconds"] > 0

        async def exercise():
            async with session(jobs, tmp_path, env) as original_jobs:
                await check_library(env, 10)
                traces = project / ".browser-to-mcp-library/traces"
                original_traces = {p: p.read_bytes() for p in traces.rglob("*") if p.is_file()}
                assert original_traces
                install(package, prefix, "0.0.1-alpha.11", offline)
                await check_library({**offline, "BROWSER_TO_MCP_UV": str(tmp_path / "missing")}, 10)
                assert versions() == ["0.0.1-alpha.10"]
                assert not list(managed.glob("0.0.1-alpha.11-*"))
                await asyncio.gather(check_jobs(11), check_library(offline, 11))
                assert versions() == ["0.0.1-alpha.11", "0.0.1-alpha.10"]
                install(package, prefix, "0.0.1-alpha.12", offline)
                await asyncio.gather(check_jobs(12), check_library(offline, 12))
                assert versions() == ["0.0.1-alpha.12", "0.0.1-alpha.11", "0.0.1-alpha.10"]
                assert (await original_jobs.list_tools()).tools
            await check_jobs(12, verify_listing=True)
            assert versions() == ["0.0.1-alpha.12", "0.0.1-alpha.11"]
            assert not list(managed.glob("0.0.1-alpha.10-*"))
            assert all(p.read_bytes() == before for p, before in original_traces.items())
            assert site.posts == []

        asyncio.run(exercise())
    if original is not None:
        assert config_file.read_bytes() == original
    assert source.exists() and plan.exists()


def test_global_postinstall_migrates_only_known_legacy_servers(tmp_path, capfd):
    package = copy_package(tmp_path)
    prefix = tmp_path / "global prefix"
    profile = tmp_path / "codex"
    profile.mkdir()
    config = profile / "config.toml"
    home = tmp_path / "my runtime"
    env = {
        **os.environ,
        "CI": "true",
        "CODEX_HOME": str(profile),
        "BROWSER_TO_MCP_HOME": str(home),
        "BROWSER_TO_MCP_UV": shutil.which("uv"),
    }

    def upgrade(version, **options):
        capfd.readouterr()
        install(package, prefix, f"0.0.1-alpha.{version}", env, scripts=True, **options)
        return capfd.readouterr().err

    # Fresh install, then a user with a working legacy setup in another folder.
    upgrade(7)
    assert not config.exists() and not home.exists()
    home.mkdir(mode=0o700)
    legacy = home / "0.0.1-alpha.7-linux-x64-0123456789abcdef"
    (legacy / "bin").mkdir(parents=True)
    (legacy / ".browser-to-mcp-managed").touch()
    old = legacy / "bin/browser-to-mcp"
    old.write_text("legacy placeholder")
    project = tmp_path / "my project"
    project.mkdir()
    workflow = project / "example.yaml"
    workflow.write_text("private workflow")
    original = f'''[mcp_servers.unrelated]
command = "leave-me-alone"

[mcp_servers.browser-to-mcp]
command = "{old}"
args = ["library", "--directory", "{project}/tools", "server", "--trace-dir", "{project}/logs"]

[mcp_servers.browser-to-mcp-jobs]
command = "{old}"
args = ["jobs", "--directory", "{project}/jobs", "server"]
env.PLAYWRIGHT_BROWSERS_PATH = "{project}/cache"
'''
    config.write_text(original)
    upgrade(8, local=True)
    install(package, prefix, "0.0.1-alpha.9", env)
    assert config.read_text() == original and not list(home.glob("managed-*"))

    # A failed runtime bootstrap must not strand a working Codex installation.
    broken = {**env, "BROWSER_TO_MCP_UV": str(tmp_path / "missing")}
    install(package, prefix, "0.0.1-alpha.9.1", broken, scripts=True)
    assert "connect codex --check" in capfd.readouterr().err
    assert config.read_text() == original and old.exists()

    conflict = original + 'env.SECRET_SETTING = "never-print-this"\n'
    config.write_text(conflict)
    warnings = upgrade(10)
    assert "connect codex --check" in warnings and "never-print-this" not in warnings
    assert config.read_text() == conflict
    config.write_text(original)
    notice = upgrade(11)
    if not shutil.which("codex"):
        # Minimal CI images lack Codex. Unit tests also cover the migration with a fake CLI.
        assert "connect codex --check" in notice and config.read_text() == original
        return

    assert "Fully quit and reopen Codex" in notice
    migrated = config.read_bytes()
    entries = tomllib.loads(migrated.decode())["mcp_servers"]
    assert entries["unrelated"] == {"command": "leave-me-alone"}
    for name, before in tomllib.loads(original)["mcp_servers"].items():
        if name == "unrelated":
            continue
        server = entries[name]
        assert Path(server["command"]).name == "node"
        expected = [str(prefix / "lib/node_modules/browser-to-mcp/dist/index.js"), *before["args"]]
        if name.endswith("-jobs"):
            expected.append("--managed")
        assert server["args"] == expected
        assert server["env"] == {**before.get("env", {}), "BROWSER_TO_MCP_HOME": str(home)}
    assert "Fully quit and reopen Codex" in upgrade(12)
    assert config.read_bytes() == migrated
    assert workflow.read_text() == "private workflow" and old.read_text() == "legacy placeholder"

    async def verify():
        for name in ("browser-to-mcp", "browser-to-mcp-jobs"):
            async with session(entries[name], tmp_path, env) as client:
                tools = {t.name for t in (await client.list_tools()).tools}
                if name.endswith("-jobs"):
                    assert "start_task_build_job" in tools
                else:
                    assert tools == {"run_saved_task"}

    asyncio.run(verify())
