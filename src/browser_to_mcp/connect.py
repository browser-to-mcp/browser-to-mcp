"""Configure local MCP clients without hand-editing a user's configuration file."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def add_connect_parser(subparsers):
    parser = subparsers.add_parser(
        "connect", help="Register local MCP servers in the active Codex profile."
    )
    parser.add_argument("client", choices=["codex"])
    parser.add_argument("--jobs-directory", type=Path, default=Path(".browser-to-mcp-jobs"))
    parser.add_argument("--library-directory", type=Path, default=Path(".browser-to-mcp-library"))
    parser.add_argument("--only", choices=["jobs", "library"], help="Register just this server.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Print the configuration without running Codex."
    )


def mcp_servers(jobs: Path, library: Path) -> dict:
    """Use the same absolute paths in the dashboard and in installed clients."""
    executable = str(Path(sys.executable).with_name("browser-to-mcp"))
    jobs, library = jobs.absolute(), library.absolute()
    servers = {
        "build_jobs": {
            "command": executable,
            "args": ["jobs", "--directory", str(jobs), "server"],
        },
        "published_tools": {
            "command": executable,
            "args": [
                "library",
                "--directory",
                str(library),
                "server",
                "--trace-dir",
                str(library / "traces"),
            ],
        },
    }
    # Clients can launch from any directory with a minimal environment.
    if browsers := os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        if browsers != "0":
            browsers = str(Path(browsers).absolute())
        servers["published_tools"]["env"] = {"PLAYWRIGHT_BROWSERS_PATH": browsers}
    return servers


class CodexError(ValueError):
    pass


def _codex(*args: str) -> str:
    try:
        result = subprocess.run(
            ["codex", "mcp", *args], capture_output=True, text=True, timeout=30, check=True
        )
    except FileNotFoundError:
        raise CodexError(
            "Install the Codex CLI or use 'connect codex --dry-run' for manual setup."
        ) from None
    except (OSError, subprocess.SubprocessError):
        # Other clients' settings and credentials can appear in Codex output.
        raise CodexError(f"codex mcp {args[0]} failed. Check 'codex mcp list' and retry.") from None
    return result.stdout


def _pending(servers: dict) -> dict:
    """Preflight every name before making the first change."""
    try:
        entries = json.loads(_codex("list", "--json"))
        if not isinstance(entries, list):
            raise TypeError
        existing = {entry["name"]: entry for entry in entries}
    except (json.JSONDecodeError, KeyError, TypeError):
        raise CodexError("Cannot read 'codex mcp list --json'. Check your Codex version.") from None

    pending = {}
    for name, desired in servers.items():
        if name not in existing:
            pending[name] = desired
            continue
        current = existing[name]
        transport = current.get("transport") or {}
        if (
            not isinstance(transport, dict)
            or current.get("enabled") is not True
            or transport.get("type") != "stdio"
            or transport.get("command") != desired["command"]
            or transport.get("args") != desired["args"]
            or (transport.get("env") or {}) != desired.get("env", {})
        ):
            raise CodexError(
                f"Codex already has a different or disabled '{name}' entry. "
                f"Review 'codex mcp get {name}' and remove it before switching."
            )
    return pending


def run_connect(args) -> int:
    config = mcp_servers(args.jobs_directory, args.library_directory)
    servers = {}
    if args.only != "jobs":
        servers["browser-to-mcp"] = config["published_tools"]
    if args.only != "library":
        servers["browser-to-mcp-jobs"] = config["build_jobs"]
    if args.dry_run:
        print(json.dumps({"mcpServers": servers}, indent=2))
        return 0

    try:
        pending = _pending(servers)
        for name, item in pending.items():
            options = []
            for key, value in item.get("env", {}).items():
                options.extend(["--env", f"{key}={value}"])
            _codex("add", name, *options, "--", item["command"], *item["args"])
            print(f"Added {name} to Codex.")
    except CodexError as error:
        print(error, file=sys.stderr)
        return 2
    if pending:
        print("Restart Codex to load the new servers.")
    else:
        print("Already connected to Codex.")
    return 0
