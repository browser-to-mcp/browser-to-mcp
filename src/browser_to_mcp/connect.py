"""Configure local MCP clients without hand-editing a user's configuration file."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from browser_to_mcp.codex_runtime import diagnose, same_install


def add_connect_parser(subparsers):
    parser = subparsers.add_parser(
        "connect", help="Register local MCP servers in the active Codex profile."
    )
    parser.add_argument("client", choices=["codex"])
    parser.add_argument("--jobs-directory", type=Path, default=Path(".browser-to-mcp-jobs"))
    parser.add_argument("--library-directory", type=Path, default=Path(".browser-to-mcp-library"))
    parser.add_argument("--trace-dir", type=Path, help="Trace directory for the library server.")
    parser.add_argument("--only", choices=["jobs", "library"], help="Register just this server.")
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="Update existing managed registrations only. Preview with --migrate --dry-run.",
    )
    preview = parser.add_mutually_exclusive_group()
    preview.add_argument(
        "--check", action="store_true", help="Check existing registrations without changing Codex."
    )
    preview.add_argument(
        "--dry-run",
        action="store_true",
        help="Print configuration offline, or with --migrate inspect Codex without making changes.",
    )


def _launcher() -> list[str]:
    """The npm CLI supplies absolute Node and package paths, independent of PATH."""
    value = os.environ.get("BROWSER_TO_MCP_LAUNCHER")
    if value:
        command = json.loads(value)
        if (
            isinstance(command, list)
            and len(command) == 2
            and all(isinstance(path, str) and Path(path).is_absolute() for path in command)
            and Path(command[1]).parts[-2:] == ("dist", "index.js")
        ):
            return command
        raise ValueError("Invalid npm launcher paths.")
    return [str(Path(sys.executable).with_name("browser-to-mcp"))]


def mcp_servers(jobs: Path, library: Path, trace_dir: Path | None = None) -> dict:
    """Use the same absolute paths in the dashboard and in installed clients."""
    executable, *prefix = _launcher()
    jobs, library = jobs.absolute(), library.absolute()
    servers = {
        "build_jobs": {
            "command": executable,
            "args": [*prefix, "jobs", "--directory", str(jobs), "server", "--managed"],
        },
        "published_tools": {
            "command": executable,
            "args": [
                *prefix,
                "library",
                "--directory",
                str(library),
                "server",
                "--trace-dir",
                str(trace_dir.absolute() if trace_dir is not None else library / "traces"),
            ],
        },
    }
    # Clients can launch from any directory with a minimal environment.
    env = {}
    if prefix and (home := os.environ.get("BROWSER_TO_MCP_HOME")):
        env["BROWSER_TO_MCP_HOME"] = home
    if browsers := os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        if browsers != "0":
            browsers = str(Path(browsers).absolute())
        env["PLAYWRIGHT_BROWSERS_PATH"] = browsers
    if env:
        for server in servers.values():
            server["env"] = env.copy()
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


def _matches_saved_entry(name: str, transport: dict | None) -> bool:
    """Codex get omits settings such as required that add would erase."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        with (home / "config.toml").open("rb") as profile:
            servers = tomllib.load(profile).get("mcp_servers", {})
    except FileNotFoundError:
        return transport is None
    except (OSError, ValueError):
        return False
    if not isinstance(servers, dict):
        return False
    if transport is None:
        return name not in servers
    expected = {"command": transport["command"], "args": transport["args"]}
    if transport.get("env"):
        expected["env"] = transport["env"]
    return servers.get(name) == expected


def _can_upgrade(name: str, existing: dict, desired: dict) -> bool:
    """Do not replace another project, a disabled server or user-customized settings."""
    current = existing["transport"]
    args = desired["args"]
    if args[0] not in {"jobs", "library"}:
        args = args[1:]  # npm starts Node with the package entry point first.
    env = desired.get("env", {})
    previous_env = current.get("env") or {}
    if previous_env != env and previous_env != {
        key: value for key, value in env.items() if key != "BROWSER_TO_MCP_HOME"
    }:
        return False
    if current.get("args") != args and not (
        name == "browser-to-mcp-jobs" and current.get("args") == args[:-1]
    ):
        return False
    if not same_install(current.get("command")):
        return False
    # 'list' omits tool restrictions. Check the complete entry before replacing it.
    try:
        entry = json.loads(_codex("get", name, "--json"))
    except json.JSONDecodeError:
        return False
    return (
        isinstance(entry, dict)
        and entry.get("name") == name
        and entry.get("enabled") is True
        and entry.get("transport") == current
        and current.keys() <= {"type", "command", "args", "env", "env_vars", "cwd"}
        and not current.get("env_vars")
        and current.get("cwd") is None
        and all(
            value is None
            for key, value in entry.items()
            if key not in {"name", "enabled", "transport"}
        )
        and _matches_saved_entry(name, current)
    )


def _existing() -> dict:
    try:
        entries = json.loads(_codex("list", "--json"))
        if not isinstance(entries, list):
            raise TypeError
        result = {entry["name"]: entry for entry in entries}
        if len(result) != len(entries):
            raise TypeError
        return result
    except (json.JSONDecodeError, KeyError, TypeError):
        raise CodexError("Cannot read 'codex mcp list --json'. Check your Codex version.") from None


def _action(name: str, current: dict | None, desired: dict) -> str:
    if current is None:
        return "add"
    transport = current.get("transport")
    if (
        isinstance(transport, dict)
        and current.get("enabled") is True
        and transport.get("type") == "stdio"
    ):
        if (
            transport.get("command") == desired["command"]
            and transport.get("args") == desired["args"]
            and (transport.get("env") or {}) == desired.get("env", {})
        ):
            return "current"
        if _can_upgrade(name, current, desired):
            return "migrate"
    return "conflict"


def _report(actions: dict, existing: dict, servers: dict) -> None:
    version = os.environ.get("BROWSER_TO_MCP_CLI_VERSION")
    report = {}
    for name, action in actions.items():
        entry = existing.get(name, {}).get("transport")
        transport = entry if isinstance(entry, dict) else {}
        report[name] = {
            "action": action,
            **diagnose(transport, servers[name], version),
            "desired": servers[name],
        }
        # Only an exact, reviewed match may expose the old arguments and environment.
        if action == "migrate":
            report[name]["before"] = {
                key: transport[key] for key in ("command", "args", "env") if transport.get(key)
            }
    print(json.dumps({"cli_version": version, "servers": report}, indent=2))


def _add(name: str, item: dict) -> None:
    options = []
    for key, value in (item.get("env") or {}).items():
        options.extend(["--env", f"{key}={value}"])
    _codex("add", name, *options, "--", item["command"], *item["args"])


def _apply(pending: dict, existing: dict) -> None:
    """Restore earlier changes if a later registration fails."""
    changed = []
    try:
        for name, item in pending.items():
            attempted = False
            # A second server may have been edited since we inspected both registrations.
            before = existing[name]["transport"] if name in existing else None
            if not _matches_saved_entry(name, before):
                raise CodexError("Codex registration changed during setup.")
            attempted = True
            _add(name, item)
            if not _matches_saved_entry(name, item):
                raise CodexError("Codex did not save the expected registration.")
            changed.append(name)
    except CodexError:
        # A timed-out Codex process may already have saved its change.
        if attempted and _matches_saved_entry(name, item):
            changed.append(name)
        incomplete = False
        for name in reversed(changed):
            if not _matches_saved_entry(name, pending[name]):
                incomplete = True
                continue
            try:
                if name in existing:
                    _add(name, existing[name]["transport"])
                else:
                    _codex("remove", name)
            except CodexError:
                incomplete = True
        if incomplete:
            raise CodexError(
                "Codex registration failed and rollback was incomplete. Check 'codex mcp list'."
            ) from None
        raise


def run_connect(args) -> int:
    config = mcp_servers(args.jobs_directory, args.library_directory, args.trace_dir)
    servers = {}
    if args.only != "jobs":
        servers["browser-to-mcp"] = config["published_tools"]
    if args.only != "library":
        servers["browser-to-mcp-jobs"] = config["build_jobs"]
    if args.dry_run and not args.migrate:
        print(json.dumps({"mcpServers": servers}, indent=2))
        return 0

    try:
        existing = _existing()
        actions = {name: _action(name, existing.get(name), item) for name, item in servers.items()}
        if args.migrate:
            for name in servers.keys() - existing.keys():
                actions[name] = "absent"
        if args.check or args.dry_run:
            _report(actions, existing, servers)
            return 2 if "conflict" in actions.values() else 0
        for name, action in actions.items():
            if action == "conflict":
                raise CodexError(
                    f"Codex already has a different or disabled '{name}' entry. "
                    f"Review 'codex mcp get {name}' and any custom settings in config.toml."
                )
        pending = {name: servers[name] for name in servers if actions[name] in {"add", "migrate"}}
        _apply(pending, existing)
        for name in pending:
            print(f"Configured {name} in Codex.")
    except CodexError as error:
        print(error, file=sys.stderr)
        return 2
    if pending:
        print("Restart Codex to load the new servers.")
    elif args.migrate:
        print("No existing registrations need migration.")
    else:
        print("Already connected to Codex.")
    return 0
