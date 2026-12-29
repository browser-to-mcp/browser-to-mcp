"""Inspect Codex launch paths without executing commands from the user's profile."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

_RUNTIME = re.compile(
    r"(\d+\.\d+\.\d+(?:-[\w.-]+)?)-(?:darwin|linux)-(?:arm64|x64)-"
    r"[0-9a-f]{16}(?:-[a-zA-Z0-9]{6})?"
)


def _runtime_path(previous: str | None) -> Path | None:
    """Recognize the expected layout for diagnosis, even if an old runtime was deleted."""
    if not isinstance(previous, str) or "\0" in previous:
        return None
    old = Path(previous)
    if not old.is_absolute() or old.parts[-2:] != ("bin", "browser-to-mcp"):
        return None
    return old


def runtime_version(command: str | None) -> str | None:
    binary = _runtime_path(command)
    match = _RUNTIME.fullmatch(binary.parent.parent.name) if binary else None
    return match[1] if match else None


def same_install(previous: str | None) -> bool:
    """A matching version string alone never authorizes an automatic migration."""
    new = Path(sys.executable)
    if previous == str(new.with_name("browser-to-mcp")):
        return True
    old = _runtime_path(previous)
    owner = new.parent.parent.parent
    root = owner.parent if re.fullmatch(r"managed-[0-9a-f]{24}", owner.name) else owner
    # macOS can normalize /var to /private/var for the Python executable.
    # Accept only the configured spelling of this same private runtime home.
    homes = {owner, root}
    if override := os.environ.get("BROWSER_TO_MCP_HOME"):
        home = Path(override)
        if home.is_absolute() and not home.is_symlink() and home.resolve() == root:
            homes.add(home)
    return (
        old is not None
        and old.parent.parent.parent in homes
        and old.parent.parent.name != ".."
        and not old.parent.parent.is_symlink()
        and not old.parent.is_symlink()
        and not old.is_symlink()
        and not (old.parent.parent / ".browser-to-mcp-managed").is_symlink()
        and (old.parent.parent / ".browser-to-mcp-managed").is_file()
        and (new.parent.parent / ".browser-to-mcp-managed").is_file()
    )


def _option(args: list, key: str) -> str | None:
    if isinstance(args, list) and key in args:
        index = args.index(key) + 1
        if index < len(args):
            return args[index]
    return None


def diagnose(entry: dict, desired: dict, version: str | None) -> dict:
    command = entry.get("command")
    args = entry.get("args", [])
    expected = Path(sys.executable).with_name("browser-to-mcp")
    configured = None
    configured_path = None
    missing = None
    binary = _runtime_path(command)
    launcher_mismatch = bool(
        command
        and not binary
        and (
            command != desired["command"]
            or not isinstance(args, list)
            or args[:1] != desired["args"][:1]
        )
    )
    env = entry.get("env") or {}
    home_mismatch = bool(command) and (
        not isinstance(env, dict)
        or env.get("BROWSER_TO_MCP_HOME") != desired.get("env", {}).get("BROWSER_TO_MCP_HOME")
    )
    if binary:
        configured = runtime_version(command)
        if same_install(command):
            configured_path = str(binary)
        if configured or configured_path:
            missing = not (binary.is_file() and os.access(binary, os.X_OK))
    elif command and not launcher_mismatch and not home_mismatch and version:
        # This is what the registered launcher resolves on the next restart.
        configured = version
        configured_path = str(expected)
        missing = not (
            os.access(command, os.X_OK) and Path(args[0]).is_file() and os.access(expected, os.X_OK)
        )
    return {
        "expected_version": version,
        "expected_executable": str(expected),
        "configured_version": configured,
        "configured_executable": configured_path,
        "missing_executable": missing,
        "launcher_mismatch": launcher_mismatch,
        "runtime_home_mismatch": home_mismatch,
        "project_mismatch": any(
            _option(args, key) != _option(desired["args"], key)
            for key in ("--directory", "--trace-dir")
            if _option(args, key) is not None
        ),
    }
