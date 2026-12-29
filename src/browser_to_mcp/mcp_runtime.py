"""Identify the engine serving this MCP session, including an npm rollback."""

import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from browser_to_mcp.codex_runtime import runtime_version


def engine_version() -> str:
    # The launcher can be newer than the engine it started after a setup failure.
    executable = Path(sys.executable).with_name("browser-to-mcp")
    if (executable.parents[1] / ".browser-to-mcp-managed").is_file():
        if active := runtime_version(str(executable)):
            return active
    try:
        return version("browser-to-mcp")
    except PackageNotFoundError:
        return "unknown"


def versioned_server(**options) -> FastMCP:
    server = FastMCP(**options)
    # FastMCP 1.x does not expose this constructor argument. Without it the
    # SDK sends its own package version in initialize.serverInfo.version.
    server._mcp_server.version = engine_version()
    return server
