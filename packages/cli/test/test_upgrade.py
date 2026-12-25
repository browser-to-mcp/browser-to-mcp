"""Replace a globally installed package without re-registering either server."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from browser_to_mcp.evaluation.service import digest

CLI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLI.parents[1] / "tests/evaluation"))
from evaluation_site import candidate, serve, suite, write_candidate  # noqa: E402


def command(*args, cwd, env):
    return subprocess.run(
        args, cwd=cwd, env=env, check=True, stdout=subprocess.PIPE, text=True, timeout=150
    ).stdout


def install(package, prefix, version, env):
    # Give the same tested bundle distinct versions without editing the checkout.
    for path in (package / "package.json", package / "dist/engine/manifest.json"):
        data = json.loads(path.read_text())
        path.write_text(json.dumps({**data, "version": version}))
    name = command("npm", "pack", "--ignore-scripts", "--silent", cwd=package, env=env).strip()
    command(
        "npm",
        "install",
        "--prefix",
        prefix,
        "--global",
        "--ignore-scripts",
        "--offline",
        "--no-audit",
        "--no-fund",
        package / name,
        cwd=package,
        env=env,
    )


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


@asynccontextmanager
async def session(entry, cwd, env):
    params = StdioServerParameters(
        command=entry["command"], args=entry["args"], cwd=cwd, env={**env, **entry["env"]}
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        yield client


def test_upgrade_in_place(tmp_path):
    package = tmp_path / "package"
    shutil.copytree(CLI / "dist", package / "dist")
    shutil.copyfile(CLI / "package.json", package / "package.json")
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
        source = write_candidate(project / "example.yaml", candidate(site.base))
        plan = project / "cases.json"
        plan.write_text(json.dumps(suite(site.base)))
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
        case = suite(site.base)["cases"][0]
        jobs = config["browser-to-mcp-jobs"]
        library = config["browser-to-mcp"]
        offline = {**env, "UV_OFFLINE": "1", "npm_config_offline": "true"}

        def check_active(version):
            # One lease for the Node launcher and one for the live Python server.
            assert len(list(managed.glob(f".use-0.0.1-alpha.{version}-*"))) >= 2

        async def check_jobs(version):
            async with session(jobs, tmp_path, offline) as client:
                assert "start_task_build_job" in {t.name for t in (await client.list_tools()).tools}
                check_active(version)

        async def check_library(settings, version):
            async with session(library, tmp_path, settings) as client:
                assert [t.name for t in (await client.list_tools()).tools] == ["catalog_check"]
                check_active(version)
                result = await client.call_tool("catalog_check", case["inputs"])
                assert not result.isError
                assert result.structuredContent["outputs"] == case["expected"]["outputs"]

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
            await check_jobs(12)
            assert versions() == ["0.0.1-alpha.12", "0.0.1-alpha.11"]
            assert not list(managed.glob("0.0.1-alpha.10-*"))
            assert all(p.read_bytes() == before for p, before in original_traces.items())

        asyncio.run(exercise())
    if original is not None:
        assert config_file.read_bytes() == original
    assert source.exists() and plan.exists()
