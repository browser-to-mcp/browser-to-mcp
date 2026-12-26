"""Move only existing, recognizable Codex registrations to this npm launcher."""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

from browser_to_mcp.codex_runtime import runtime_version
from browser_to_mcp.connect import CodexError, _action, _apply, _existing, _launcher

SERVERS = {"browser-to-mcp": "library", "browser-to-mcp-jobs": "jobs"}


def _desired(kind: str, saved: dict, launcher: list[str]) -> dict:
    """Keep absolute data locations and cache settings independent of npm's cwd."""
    if not isinstance(saved, dict):
        raise CodexError("Invalid server configuration.")
    args = saved.get("args")
    env = saved.get("env", {})
    if (
        saved.keys() - {"command", "args", "env"}
        or not isinstance(args, list)
        or not all(isinstance(arg, str) for arg in args)
        or not isinstance(env, dict)
        or not all(isinstance(value, str) for value in env.values())
        or env.keys() - {"BROWSER_TO_MCP_HOME", "PLAYWRIGHT_BROWSERS_PATH"}
    ):
        raise CodexError("Custom Codex settings.")
    if [saved.get("command"), *args[:1]] == launcher:
        args = args[1:]
    if (
        len(args) < 4
        or args[:2] != [kind, "--directory"]
        or not Path(args[2]).is_absolute()
        or args[3] != "server"
    ):
        raise CodexError("Unknown server arguments.")
    if kind == "library":
        if len(args) != 6 or args[4] != "--trace-dir" or not Path(args[5]).is_absolute():
            raise CodexError("Unknown trace settings.")
    elif args[4:] not in ([], ["--managed"]):
        raise CodexError("Unknown worker settings.")
    else:
        args = [*args[:4], "--managed"]

    browser = env.get("PLAYWRIGHT_BROWSERS_PATH")
    if browser is not None and browser != "0" and not Path(browser).is_absolute():
        raise CodexError("Relative browser cache.")
    home = os.environ.get("BROWSER_TO_MCP_HOME")
    if "BROWSER_TO_MCP_HOME" in env and env["BROWSER_TO_MCP_HOME"] != home:
        raise CodexError("Different runtime home.")
    if home:
        env = {**env, "BROWSER_TO_MCP_HOME": home}
    desired = {"command": launcher[0], "args": [launcher[1], *args]}
    if env:
        desired["env"] = env
    return desired


def migrate() -> str:
    launcher = _launcher()
    if len(launcher) != 2:
        raise CodexError("Missing npm launcher.")
    config = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    info = config.lstat()
    if (
        not config.is_file()
        or config.is_symlink()
        or info.st_uid != os.getuid()
        or info.st_mode & 0o022
    ):
        raise CodexError("Unsafe Codex profile.")
    before = config.read_bytes()
    saved = tomllib.loads(before.decode()).get("mcp_servers", {})
    if not isinstance(saved, dict):
        raise CodexError("Invalid Codex profile.")
    targets = {
        name: _desired(kind, saved[name], launcher)
        for name, kind in SERVERS.items()
        if name in saved
    }
    if not targets:
        return "absent"
    existing = _existing()
    pending = {}
    for name, desired in targets.items():
        action = _action(name, existing.get(name), desired)
        if action == "current":
            continue
        if action != "migrate" or not runtime_version(saved[name].get("command")):
            raise CodexError("Unrecognized legacy server.")
        pending[name] = desired
    if not pending:
        return "current"
    if config.read_bytes() != before:
        raise CodexError("Codex settings changed during upgrade.")
    _apply(pending, existing, verify_saved=True)
    return "migrated"


if __name__ == "__main__":
    try:
        print(migrate())
    except (OSError, ValueError):
        # Never send configuration, command arguments or credentials to npm logs.
        sys.exit(1)
