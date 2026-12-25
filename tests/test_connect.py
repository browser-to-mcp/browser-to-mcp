"""Exercise Codex registration without touching the developer's profile."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from browser_to_mcp.cli import build_parser, run
from browser_to_mcp.connect import mcp_servers


@pytest.fixture
def codex(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    command = Mock(return_value=subprocess.CompletedProcess([], 0, stdout="[]"))
    monkeypatch.setattr("browser_to_mcp.connect.subprocess.run", command)
    return command


def test_preview_uses_absolute_server_paths_without_invoking_codex(codex, tmp_path, capsys):
    assert run(["connect", "codex", "--dry-run", "--jobs-directory", "custom jobs"]) == 0
    config = json.loads(capsys.readouterr().out)["mcpServers"]
    jobs = config["browser-to-mcp-jobs"]
    library = config["browser-to-mcp"]
    assert Path(jobs["command"]).is_absolute()
    assert jobs["command"] == library["command"]
    parser = build_parser()
    job_args = parser.parse_args(jobs["args"])
    library_args = parser.parse_args(library["args"])
    assert job_args.jobs_command == library_args.library_command == "server"
    assert job_args.directory == tmp_path / "custom jobs"
    assert library_args.directory == tmp_path / ".browser-to-mcp-library"
    assert library_args.trace_dir == library_args.directory / "traces"
    assert not list(tmp_path.iterdir())
    codex.assert_not_called()


def test_only_library_uses_argv_and_forwards_just_the_browser_path(
    codex, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "custom browsers")
    monkeypatch.setenv("OPENAI_API_KEY", "never-copy-this")
    directory = "tools $(echo hello)"
    assert run(["connect", "codex", "--only", "library", "--library-directory", directory]) == 0
    inspect, add = codex.call_args_list
    assert inspect.args[0] == ["codex", "mcp", "list", "--json"]
    argv = add.args[0]
    assert argv[:7] == [
        "codex",
        "mcp",
        "add",
        "browser-to-mcp",
        "--env",
        f"PLAYWRIGHT_BROWSERS_PATH={tmp_path / 'custom browsers'}",
        "--",
    ]
    assert str(tmp_path / directory) in argv
    assert not add.kwargs.get("shell")
    assert "never-copy-this" not in str(argv) + capsys.readouterr().out


def test_existing_entries_are_idempotent_and_partial_setup_can_resume(codex, tmp_path, capsys):
    config = mcp_servers(tmp_path / ".browser-to-mcp-jobs", tmp_path / ".browser-to-mcp-library")
    entries = [
        {"name": name, "enabled": True, "transport": {"type": "stdio", **config[key]}}
        for name, key in (
            ("browser-to-mcp", "published_tools"),
            ("browser-to-mcp-jobs", "build_jobs"),
        )
    ]
    codex.return_value.stdout = json.dumps(entries[:1])
    assert run(["connect", "codex"]) == 0
    assert codex.call_count == 2
    assert codex.call_args.args[0][3] == "browser-to-mcp-jobs"
    codex.reset_mock()
    codex.return_value.stdout = json.dumps(entries)
    assert run(["connect", "codex"]) == 0
    assert "Already connected" in capsys.readouterr().out
    codex.assert_called_once()


@pytest.mark.parametrize(
    "entry",
    [
        {"enabled": True, "transport": {"type": "streamable_http", "url": "private"}},
        {"enabled": False, "transport": {"type": "stdio"}},
        {"enabled": True, "transport": {"type": "stdio", "command": "/some/other/project"}},
    ],
)
def test_conflict_on_second_name_blocks_all_writes(codex, capsys, entry):
    codex.return_value.stdout = json.dumps([{"name": "browser-to-mcp-jobs", **entry}])
    assert run(["connect", "codex"]) == 2
    captured = capsys.readouterr()
    assert "browser-to-mcp-jobs" in captured.err
    assert "private" not in captured.err
    assert captured.out == ""
    codex.assert_called_once()


@pytest.mark.parametrize("output", ["secret", "{}", "[{}]", "null"])
def test_unknown_codex_output_fails_closed(codex, output, capsys):
    codex.return_value.stdout = output
    assert run(["connect", "codex"]) == 2
    assert "secret" not in capsys.readouterr().err
    codex.assert_called_once()


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError(),
        subprocess.TimeoutExpired("codex", 30),
        subprocess.CalledProcessError(1, "codex", stderr="secret"),
    ],
)
def test_cli_failure_is_actionable_without_printing_codex_output(codex, failure, capsys):
    codex.side_effect = failure
    assert run(["connect", "codex", "--only", "jobs"]) == 2
    result = capsys.readouterr()
    assert "codex" in result.err.lower()
    assert "secret" not in result.err
    codex.assert_called_once()


@pytest.mark.parametrize("customized", [False, True])
def test_managed_upgrade_keeps_project_and_rejects_custom_tool_rules(
    tmp_path, monkeypatch, codex, customized
):
    for name in ("previous", "current"):
        root = tmp_path / "runtime home" / name
        (root / "bin").mkdir(parents=True)
        (root / ".browser-to-mcp-managed").touch()
    previous = tmp_path / "runtime home/previous/bin/browser-to-mcp"
    current = tmp_path / "runtime home/current/bin/browser-to-mcp"
    monkeypatch.setattr("sys.executable", str(current.with_name("python")))
    args = ["jobs", "--directory", str(tmp_path / ".browser-to-mcp-jobs"), "server"]
    entry = dict(
        name="browser-to-mcp-jobs",
        enabled=True,
        transport=dict(type="stdio", command=str(previous), args=args),
    )
    detail = dict(entry, disabled_tools=["start_task_build_job"] if customized else None)
    codex.side_effect = [
        subprocess.CompletedProcess([], 0, stdout=json.dumps(value))
        for value in [[entry], detail, ""]
    ]
    code = run(["connect", "codex", "--only", "jobs"])
    if customized:
        assert code == 2 and codex.call_count == 2
    else:
        assert code == 0
        assert codex.call_args.args[0] == [
            "codex",
            "mcp",
            "add",
            "browser-to-mcp-jobs",
            "--",
            str(current),
            *args,
            "--managed",
        ]


def test_jobs_server_receives_only_the_explicit_browser_cache(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "browser cache")
    monkeypatch.setenv("OPENAI_API_KEY", "NEVER-SEND")
    jobs = mcp_servers(tmp_path / "jobs", tmp_path / "library")["build_jobs"]
    assert jobs["args"][-2:] == ["server", "--managed"]
    assert jobs["env"] == {"PLAYWRIGHT_BROWSERS_PATH": str(tmp_path / "browser cache")}
