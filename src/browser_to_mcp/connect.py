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
            "args": ["jobs", "--directory", str(jobs), "server", "--managed"],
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
        for server in servers.values():
            server["env"] = {"PLAYWRIGHT_BROWSERS_PATH": browsers}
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


def _same_install(previous: str, executable: str) -> bool:
    """Recognize a previous version installed by our npm CLI under the same runtime root."""
    if previous == executable:
        return True
    if not isinstance(previous, str):
        return False
    old, new = Path(previous), Path(executable)
    if not old.is_absolute() or old.parts[-2:] != ("bin", "browser-to-mcp"):
        return False
    return (
        old.parent.parent.parent == new.parent.parent.parent
        and (old.parent.parent / ".browser-to-mcp-managed").is_file()
        and (new.parent.parent / ".browser-to-mcp-managed").is_file()
    )


def _can_upgrade(name: str, existing: dict, desired: dict) -> bool:
    """Do not replace another project, a disabled server or user-customized settings."""
    current = existing["transport"]
    args = desired["args"]
    if current.get("args") != args and not (
        name == "browser-to-mcp-jobs" and current.get("args") == args[:-1]
    ):
        return False
    if not _same_install(current.get("command"), desired["command"]):
        return False
    # 'list' omits tool restrictions. Check the complete entry before replacing it.
    try:
        entry = json.loads(_codex("get", name, "--json"))
    except json.JSONDecodeError:
        return False
    return (
        isinstance(entry, dict)
        and entry.get("enabled") is True
        and entry.get("transport") == current
        and not current.get("env_vars")
        and current.get("cwd") is None
        and all(
            entry.get(key) is None
            for key in (
                "enabled_tools",
                "disabled_tools",
                "startup_timeout_sec",
                "tool_timeout_sec",
            )
        )
    )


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
            isinstance(transport, dict)
            and current.get("enabled") is True
            and transport.get("type") == "stdio"
            and (transport.get("env") or {}) == desired.get("env", {})
        ):
            if (
                transport.get("command") == desired["command"]
                and transport.get("args") == desired["args"]
            ):
                continue
            if _can_upgrade(name, current, desired):
                pending[name] = desired
                continue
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
            print(f"Configured {name} in Codex.")
    except CodexError as error:
        print(error, file=sys.stderr)
        return 2
    if pending:
        print("Restart Codex to load the new servers.")
    else:
        print("Already connected to Codex.")
    return 0
