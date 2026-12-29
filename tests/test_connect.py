"""Exercise Codex registration without touching the developer's profile."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from browser_to_mcp.cli import build_parser, run
from browser_to_mcp.codex_runtime import same_install
from browser_to_mcp.codex_upgrade import migrate
from browser_to_mcp.connect import CodexError, mcp_servers


@pytest.fixture
def codex(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    command = Mock(home=tmp_path, return_value=subprocess.CompletedProcess([], 0, stdout="[]"))
    monkeypatch.setattr("browser_to_mcp.connect.subprocess.run", command)
    return command


def save_profile(tmp_path, entries):
    lines = []
    for name, entry in entries.items():
        transport = entry["transport"]
        lines.append(f"[mcp_servers.{name}]")
        for key in ("command", "args"):
            lines.append(f"{key} = {json.dumps(transport[key])}")
        for key, value in transport.get("env", {}).items():
            lines.append(f"env.{key} = {json.dumps(value)}")
    (tmp_path / "config.toml").write_text("\n".join(lines) + "\n")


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
    fake_profile(codex, {})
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
    fake_profile(codex, {entries[0]["name"]: entries[0]})
    assert run(["connect", "codex"]) == 0
    assert codex.call_count == 2
    assert codex.call_args.args[0][3] == "browser-to-mcp-jobs"
    codex.reset_mock()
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
    save_profile(tmp_path, {entry["name"]: entry})
    fake_profile(codex, {entry["name"]: detail})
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


@pytest.fixture
def legacy_entries(tmp_path, monkeypatch, codex):
    home = tmp_path / "runtime home"
    old = home / "0.0.1-alpha.7-linux-x64-0123456789abcdef"
    new = home / ("managed-" + "a" * 24) / "current"
    for runtime in (old, new):
        (runtime / "bin").mkdir(parents=True)
        (runtime / ".browser-to-mcp-managed").touch()
    # The old binary is gone but the owning installation is still identifiable.
    monkeypatch.setattr("sys.executable", str(old / "bin/python"))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "browser cache")
    previous = mcp_servers(tmp_path / ".browser-to-mcp-jobs", tmp_path / ".browser-to-mcp-library")
    previous["build_jobs"]["args"].pop()  # Older versions predate --managed.
    monkeypatch.setattr("sys.executable", str(new / "bin/python"))
    monkeypatch.setenv("BROWSER_TO_MCP_CLI_VERSION", "0.0.1-alpha.8")
    monkeypatch.setenv("BROWSER_TO_MCP_HOME", str(home))
    monkeypatch.setenv(
        "BROWSER_TO_MCP_LAUNCHER", json.dumps(["/bin/node", str(tmp_path / "npm/dist/index.js")])
    )
    entries = {
        "browser-to-mcp": previous["published_tools"],
        "browser-to-mcp-jobs": previous["build_jobs"],
    }
    entries = {
        name: dict(name=name, enabled=True, transport=dict(type="stdio", **item))
        for name, item in entries.items()
    }
    save_profile(tmp_path, entries)
    return entries


def fake_profile(codex, entries, fail_jobs=False):
    def execute(argv, **kwargs):
        op = argv[2]
        result = ""
        if op == "list":
            result = [*entries.values(), {"name": "unrelated", "secret": "unrelated-secret"}]
        elif op == "get":
            result = entries[argv[3]]
        elif op == "add":
            if fail_jobs and argv[3] == "browser-to-mcp-jobs":
                raise subprocess.CalledProcessError(1, argv)
            split = argv.index("--")
            transport = dict(type="stdio", command=argv[split + 1], args=argv[split + 2 :])
            if env := dict(pair.split("=", 1) for pair in argv[5:split:2]):
                transport["env"] = env
            entries[argv[3]] = dict(name=argv[3], enabled=True, transport=transport)
            save_profile(codex.home, entries)
        elif op == "remove":
            del entries[argv[3]]
            save_profile(codex.home, entries)
        return subprocess.CompletedProcess(argv, 0, json.dumps(result))

    codex.side_effect = execute


def test_check_and_migrate_both_npm_servers(tmp_path, legacy_entries, codex, capsys):
    fake_profile(codex, legacy_entries)
    assert run(["connect", "codex", "--check"]) == 0
    output = capsys.readouterr().out
    assert "unrelated-secret" not in output and "unrelated" not in output
    review = json.loads(output)
    assert review["cli_version"] == "0.0.1-alpha.8"
    assert all(call.args[0][2] in {"list", "get"} for call in codex.call_args_list)
    assert run(["connect", "codex"]) == 0
    changes = [call.args[0] for call in codex.call_args_list if call.args[0][2] == "add"]
    assert len(changes) == 2
    for argv in changes:
        server = review["servers"][argv[3]]
        assert server["action"] == "migrate"
        assert server["configured_version"] == "0.0.1-alpha.7"
        assert server["missing_executable"]
        assert not server["project_mismatch"]
        desired = server["desired"]
        assert desired["args"][0] == str(tmp_path / "npm/dist/index.js")
        assert argv[argv.index("--") + 1 :] == ["/bin/node", *desired["args"]]
        assert f"BROWSER_TO_MCP_HOME={tmp_path / 'runtime home'}" in argv
        assert f"PLAYWRIGHT_BROWSERS_PATH={tmp_path / 'browser cache'}" in argv
        assert legacy_entries[argv[3]]["transport"] == {"type": "stdio", **desired}
    codex.reset_mock()
    assert run(["connect", "codex"]) == 0
    codex.assert_called_once()


@pytest.mark.parametrize("custom", ["project", "env", "timeout", "disabled", "tools", "command"])
def test_legacy_conflicts_block_both_writes(legacy_entries, codex, capsys, custom):
    jobs = legacy_entries["browser-to-mcp-jobs"]
    transport = jobs["transport"]
    if custom == "project":
        transport["args"][2] = "/different/project"
    elif custom == "env":
        transport["env"]["API_KEY"] = "never-print"
    elif custom == "timeout":
        jobs["startup_timeout_sec"] = 99
    elif custom == "disabled":
        jobs["enabled"] = False
    elif custom == "tools":
        jobs["enabled_tools"] = []
    elif custom == "command":
        transport["command"] = "/bin/node"
    fake_profile(codex, legacy_entries)
    assert run(["connect", "codex", "--check"]) == 2
    output = capsys.readouterr().out
    assert "never-print" not in output
    report = json.loads(output)["servers"][jobs["name"]]
    assert report["action"] == "conflict"
    assert report["project_mismatch"] == (custom == "project")
    assert run(["connect", "codex"]) == 2
    assert all(call.args[0][2] in {"list", "get"} for call in codex.call_args_list)


@pytest.mark.parametrize("fresh", [False, True])
def test_rollback_first_registration_if_second_fails(tmp_path, legacy_entries, codex, fresh):
    entries = {} if fresh else legacy_entries
    save_profile(tmp_path, entries)
    fake_profile(codex, entries, fail_jobs=True)
    assert run(["connect", "codex"]) == 2
    writes = [c.args[0] for c in codex.call_args_list if c.args[0][2] in {"add", "remove"}]
    first, failed, restore = writes
    assert first[3] == restore[3] == "browser-to-mcp"
    assert failed[3] == "browser-to-mcp-jobs"
    if fresh:
        assert restore[2] == "remove"
    else:
        old = legacy_entries["browser-to-mcp"]["transport"]
        assert restore[2] == "add"
        assert restore[restore.index("--") + 1 :] == [old["command"], *old["args"]]
        assert f"PLAYWRIGHT_BROWSERS_PATH={old['env']['PLAYWRIGHT_BROWSERS_PATH']}" in restore


@pytest.mark.parametrize(
    ("flags", "missing"),
    [([], False), (["--migrate"], False), ([], True)],
    ids=["connect", "migrate", "mixed-add"],
)
def test_connect_preserves_a_concurrent_registration(
    tmp_path, legacy_entries, codex, capsys, flags, missing
):
    library = "browser-to-mcp"
    jobs = "browser-to-mcp-jobs"
    original = legacy_entries[library]
    if missing:
        del legacy_entries[jobs]
    custom = dict(
        name="custom-server",
        enabled=True,
        transport=dict(type="stdio", command="/custom", args=["private-value"]),
    )
    legacy_entries["custom-server"] = custom
    save_profile(tmp_path, legacy_entries)
    fake_profile(codex, legacy_entries)
    execute = codex.side_effect
    writes = []

    def edit_after_first_write(argv, **kwargs):
        result = execute(argv, **kwargs)
        if argv[2] == "add":
            writes.append(argv[3])
            if len(writes) == 1:
                legacy_entries[jobs] = dict(custom, name=jobs)
                save_profile(tmp_path, legacy_entries)
        return result

    codex.side_effect = edit_after_first_write
    assert run(["connect", "codex", *flags]) == 2
    captured = capsys.readouterr()
    assert "changed during setup" in captured.err
    assert "private-value" not in captured.out + captured.err
    assert writes == [library, library]
    assert legacy_entries[library] == original
    assert legacy_entries[jobs] == dict(custom, name=jobs)
    assert legacy_entries["custom-server"] == custom


def test_hidden_custom_setting_prevents_migration(legacy_entries, codex, tmp_path):
    fake_profile(codex, legacy_entries)
    with (tmp_path / "config.toml").open("a") as profile:
        profile.write("required = true\n")
    assert run(["connect", "codex"]) == 2
    assert all(call.args[0][2] in {"list", "get"} for call in codex.call_args_list)


def test_failed_registration_that_already_wrote_is_rolled_back(codex, tmp_path):
    def timeout_after_write(argv, **kwargs):
        if argv[2] == "add":
            command, *args = argv[argv.index("--") + 1 :]
            save_profile(tmp_path, {argv[3]: {"transport": {"command": command, "args": args}}})
            raise subprocess.TimeoutExpired(argv, 30)
        return subprocess.CompletedProcess(argv, 0, "[]")

    codex.side_effect = timeout_after_write
    assert run(["connect", "codex", "--only", "jobs"]) == 2
    assert codex.call_args.args[0][2:] == ["remove", "browser-to-mcp-jobs"]


@pytest.mark.parametrize("server", ["browser-to-mcp", "browser-to-mcp-jobs"])
def test_migrate_only_existing_server_with_custom_paths(
    legacy_entries, server, tmp_path, codex, capsys
):
    entry = legacy_entries[server]
    transport = entry["transport"]
    paths = [
        "--jobs-directory",
        "my jobs",
        "--library-directory",
        "my tools",
        "--trace-dir",
        "custom traces",
    ]
    args = transport["args"]
    args[2] = str(tmp_path / ("my jobs" if server.endswith("-jobs") else "my tools"))
    if "--trace-dir" in args:
        args[-1] = str(tmp_path / "custom traces")
    save_profile(tmp_path, {server: entry})
    fake_profile(codex, {server: entry})
    migrate = ["connect", "codex", "--migrate", *paths]
    assert run([*migrate, "--dry-run"]) == 0
    report = json.loads(capsys.readouterr().out)["servers"]
    assert {data["action"] for data in report.values()} == {"absent", "migrate"}
    change = report[server]
    assert change["before"] == {k: v for k, v in transport.items() if k != "type"}
    assert change["configured_executable"] == transport["command"]
    assert change["expected_version"] == "0.0.1-alpha.8"
    assert change["expected_executable"].endswith("/current/bin/browser-to-mcp")
    assert not change["project_mismatch"]
    assert all(c.args[0][2] in {"list", "get"} for c in codex.call_args_list)
    assert run(migrate) == 0
    (write,) = [c.args[0] for c in codex.call_args_list if c.args[0][2] == "add"]
    assert write[3] == server
    desired = change["desired"]
    assert write[write.index("--") + 1 :] == [desired["command"], *desired["args"]]
    assert args[2] in desired["args"]
    if "--trace-dir" in args:
        assert args[-1] == desired["args"][-1]


def test_migration_does_not_register_anything_in_a_fresh_profile(codex, capsys):
    assert run(["connect", "codex", "--migrate"]) == 0
    assert "No existing registrations" in capsys.readouterr().out
    codex.assert_called_once()


def test_missing_runtime_without_owner_marker_is_reported_but_never_replaced(
    legacy_entries, codex, capsys
):
    old = Path(legacy_entries["browser-to-mcp"]["transport"]["command"])
    old.parent.rmdir()
    (old.parent.parent / ".browser-to-mcp-managed").unlink()
    old.parent.parent.rmdir()
    fake_profile(codex, legacy_entries)
    migrate = ["connect", "codex", "--migrate"]
    assert run([*migrate, "--dry-run"]) == 2
    report = json.loads(capsys.readouterr().out)
    for info in report["servers"].values():
        assert info["action"] == "conflict"
        assert info["missing_executable"] is True
        assert info["configured_version"] == "0.0.1-alpha.7"
        assert "before" not in info
    assert run(migrate) == 2
    assert all(c.args[0][2] == "list" for c in codex.call_args_list)


def test_different_trace_location_is_a_project_conflict(legacy_entries, codex, capsys):
    fake_profile(codex, legacy_entries)
    assert run(["connect", "codex", "--migrate", "--dry-run", "--trace-dir", "elsewhere"]) == 2
    report = json.loads(capsys.readouterr().out)["servers"]["browser-to-mcp"]
    assert report["action"] == "conflict" and report["project_mismatch"]
    assert "before" not in report


def test_isolated_runtime_version_is_visible_without_exposing_or_replacing_it(
    tmp_path, legacy_entries, codex, capsys
):
    entry = legacy_entries["browser-to-mcp"]
    isolated = tmp_path / "separate-home/0.0.1-alpha.1-darwin-arm64-1234567890abcdef"
    (isolated / "bin").mkdir(parents=True)
    (isolated / ".browser-to-mcp-managed").touch()
    entry["transport"]["command"] = str(isolated / "bin/browser-to-mcp")
    save_profile(tmp_path, legacy_entries)
    fake_profile(codex, legacy_entries)
    assert run(["connect", "codex", "--migrate", "--dry-run"]) == 2
    output = capsys.readouterr().out
    assert "separate-home" not in output
    status = json.loads(output)["servers"]["browser-to-mcp"]
    assert status["action"] == "conflict"
    assert status["configured_version"] == "0.0.1-alpha.1"
    assert status["missing_executable"] and status["configured_executable"] is None
    assert run(["connect", "codex", "--migrate"]) == 2
    assert all(c.args[0][2] in {"list", "get"} for c in codex.call_args_list)


@pytest.mark.parametrize("conflict", ["launcher", "runtime_home"])
def test_check_does_not_infer_engine_from_another_installation(
    conflict, tmp_path, legacy_entries, codex, capsys
):
    desired = mcp_servers(tmp_path / ".browser-to-mcp-jobs", tmp_path / "library")
    entry = legacy_entries["browser-to-mcp-jobs"]
    transport = entry["transport"] = {"type": "stdio", **desired["build_jobs"]}
    if conflict == "launcher":
        transport["args"][0] = str(tmp_path / "custom-install/dist/index.js")
    else:
        transport["env"]["BROWSER_TO_MCP_HOME"] = str(tmp_path / "custom-install")
    fake_profile(codex, {entry["name"]: entry})
    assert run(["connect", "codex", "--only", "jobs", "--check"]) == 2
    output = capsys.readouterr().out
    assert "custom-install" not in output
    status = json.loads(output)["servers"][entry["name"]]
    assert status["action"] == "conflict"
    assert status["launcher_mismatch"] is (conflict == "launcher")
    assert status["runtime_home_mismatch"] is (conflict == "runtime_home")
    assert status["configured_version"] is status["configured_executable"] is None
    assert status["missing_executable"] is None
    assert status["project_mismatch"] is False
    assert status["expected_version"] == "0.0.1-alpha.8"
    assert [c.args[0][2] for c in codex.call_args_list] == ["list"]


def test_current_launcher_reports_target_and_detects_missing_script(
    tmp_path, legacy_entries, codex, monkeypatch, capsys
):
    node = tmp_path / "bin/node"
    launcher = tmp_path / "dist/index.js"
    monkeypatch.setenv("BROWSER_TO_MCP_LAUNCHER", json.dumps([str(node), str(launcher)]))
    desired = mcp_servers(tmp_path / ".browser-to-mcp-jobs", tmp_path / "library")
    entry = legacy_entries["browser-to-mcp-jobs"]
    entry["transport"] = {"type": "stdio", **desired["build_jobs"]}
    fake_profile(codex, {entry["name"]: entry})
    engine = Path(sys.executable).with_name("browser-to-mcp")
    for path in (engine, node, launcher):
        path.parent.mkdir(exist_ok=True)
        path.touch(mode=0o700)
    for missing in (False, True):
        if missing:
            launcher.unlink()
        assert run(["connect", "codex", "--check", "--only", "jobs"]) == 0
        report = json.loads(capsys.readouterr().out)["servers"][entry["name"]]
        assert report["configured_version"] == report["expected_version"] == "0.0.1-alpha.8"
        assert report["configured_executable"] == report["expected_executable"] == str(engine)
        assert report["missing_executable"] is missing


@pytest.mark.parametrize("only", ["browser-to-mcp", "browser-to-mcp-jobs", None])
def test_install_migrates_only_existing_servers(tmp_path, legacy_entries, codex, only):
    if only:
        legacy_entries = {only: legacy_entries[only]}
    save_profile(tmp_path, legacy_entries)
    fake_profile(codex, legacy_entries)
    assert migrate() == "migrated"
    assert migrate() == "current"
    writes = [c.args[0][3] for c in codex.call_args_list if c.args[0][2] == "add"]
    assert writes == list(legacy_entries)
    for item in legacy_entries.values():
        server = item["transport"]
        assert server["command"] == "/bin/node"
        assert server["env"]["PLAYWRIGHT_BROWSERS_PATH"] == str(tmp_path / "browser cache")
        assert server["env"]["BROWSER_TO_MCP_HOME"] == str(tmp_path / "runtime home")


@pytest.mark.parametrize("change", ["marker", "args", "env", "settings", "symlink", "concurrent"])
def test_install_aborts_before_changes_to_either_entry(tmp_path, legacy_entries, codex, change):
    config = tmp_path / "config.toml"
    jobs = legacy_entries["browser-to-mcp-jobs"]["transport"]
    if change == "marker":
        (Path(jobs["command"]).parents[1] / ".browser-to-mcp-managed").unlink()
    elif change == "args":
        jobs["args"].append("--unexpected")
    elif change == "env":
        jobs["env"]["OTHER"] = "private"
    save_profile(tmp_path, legacy_entries)
    if change == "settings":
        config.write_text(config.read_text() + "required = true\n")
    elif change == "symlink":
        config.symlink_to(config.rename(tmp_path / "other.toml"))

    fake_profile(codex, legacy_entries)
    execute = codex.side_effect

    def inspect(argv, **kwargs):
        if change == "concurrent" and argv[2] == "list":
            config.write_text(config.read_text() + "# changed while reading\n")
        return execute(argv, **kwargs)

    codex.side_effect = inspect
    with pytest.raises(CodexError):
        migrate()
    assert all(c.args[0][2] in {"list", "get"} for c in codex.call_args_list)


@pytest.mark.parametrize("failure", ["error", "missing_write", "user_edit"])
@pytest.mark.parametrize("command", ["install", "connect", "migrate"])
def test_rollback_only_our_own_changes(tmp_path, legacy_entries, codex, failure, command):
    original = (tmp_path / "config.toml").read_bytes()
    fake_profile(codex, legacy_entries)
    execute = codex.side_effect

    def apply(argv, **kwargs):
        if argv[2:4] == ["add", "browser-to-mcp-jobs"]:
            if failure == "missing_write":
                return subprocess.CompletedProcess(argv, 0, "")
            if failure == "user_edit":
                (tmp_path / "config.toml").write_text("# user edit\n")
            raise subprocess.CalledProcessError(1, argv)
        return execute(argv, **kwargs)

    codex.side_effect = apply
    if command == "install":
        with pytest.raises(CodexError):
            migrate()
    else:
        flags = ["--migrate"] if command == "migrate" else []
        assert run(["connect", "codex", *flags]) == 2
    assert (tmp_path / "config.toml").read_bytes() == (
        b"# user edit\n" if failure == "user_edit" else original
    )


def test_matching_runtime_home_alias_must_be_configured(tmp_path, monkeypatch, legacy_entries):
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    old = Path(legacy_entries["browser-to-mcp"]["transport"]["command"])
    alternate = str(alias / old.relative_to(tmp_path))
    assert not same_install(alternate)
    monkeypatch.setenv("BROWSER_TO_MCP_HOME", str(alias / "runtime home"))
    assert same_install(alternate)
