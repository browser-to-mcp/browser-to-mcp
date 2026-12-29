"""Pack and exercise the CLI in a private npm prefix."""

import json
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

CLI = Path(__file__).resolve().parents[1]


def command(*args, cwd, env):
    return subprocess.run(
        args, cwd=cwd, env=env, check=True, stdout=subprocess.PIPE, text=True, timeout=150
    ).stdout


def copy_package(tmp_path):
    package = tmp_path / "package"
    shutil.copytree(CLI / "dist", package / "dist")
    shutil.copyfile(CLI / "package.json", package / "package.json")
    (package / "scripts").mkdir()
    shutil.copy(CLI / "scripts/postinstall.mjs", package / "scripts")
    return package


def install(package, prefix, version, env, *, scripts=False, local=False):
    # Give the same tested bundle distinct versions without editing the checkout.
    if version is not None:
        for path in (package / "package.json", package / "dist/engine/manifest.json"):
            data = json.loads(path.read_text())
            path.write_text(json.dumps({**data, "version": version}))
    name = command("npm", "pack", "--ignore-scripts", "--silent", cwd=package, env=env).strip()
    return command(
        "npm",
        "install",
        "--prefix",
        prefix,
        *(["--global"] if not local else []),
        *(["--foreground-scripts", "--ignore-scripts=false"] if scripts else ["--ignore-scripts"]),
        "--offline",
        "--no-audit",
        "--no-fund",
        package / name,
        cwd=package,
        env=env,
    )


@asynccontextmanager
async def session(entry, cwd, env, *, expected_version=None):
    params = StdioServerParameters(
        command=entry["command"], args=entry["args"], cwd=cwd, env={**env, **entry["env"]}
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        info = await client.initialize()
        if expected_version is not None:
            assert info.serverInfo.version == expected_version
        yield client
