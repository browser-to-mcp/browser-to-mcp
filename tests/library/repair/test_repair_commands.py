"""Exercise the owner commands, cancellation and alternate entry points."""

import asyncio
import json

import pytest
from repair_site import CHANGED, call, propose

from browser_to_mcp.cli import run
from browser_to_mcp.interface.service import Interface, InterfaceError
from browser_to_mcp.library.enable import _matching_version
from browser_to_mcp.library.store import Library, LibraryError
from browser_to_mcp.repair import checks, service


def cli(library, capsys, *args, status=0):
    assert (
        run(["library", "--directory", str(library.directory), "repair", *map(str, args)]) == status
    )
    out = capsys.readouterr()
    return json.loads(out.out if status == 0 else out.err)


def test_cli_walkthrough_uses_original_answers_and_explicit_plan(published, shop, capsys, tmp_path):
    library, original = published
    shop.page = CHANGED
    path = call(library, original, shop.base, broken=True)
    folder = tmp_path / "private"
    result = cli(library, capsys, "inspect", path, "--export", folder)
    tool, revision = result["tool_id"], result["revision"]
    assert result["category"] == "layout_change" and result["version"] == 1
    assert not folder.stat().st_mode & 0o077
    case, candidate = folder / "case.json", folder / "candidate.json"
    body = json.loads(candidate.read_text())
    fields = body["steps"][-1]["record"]["fields"]
    fields["price_text"]["selector"] = ".price, .cost"
    candidate.write_text(json.dumps(body))
    args = (
        "propose",
        path,
        candidate,
        case,
        "--revision",
        revision,
        "--confirm-layout",
        "--attempt-limit",
        1,
        "--max-seconds",
        60,
    )
    assert cli(library, capsys, *args, status=2)["status"] == "error"  # empty fixture
    assert library.list()[0]["latest"] == 1
    payload = json.loads(case.read_text())
    payload["fixture_html"] = CHANGED
    case.write_text(json.dumps(payload))
    draft = cli(library, capsys, *args)
    assert draft["state"] == "draft"
    assert draft["changes"]["permissions"] == [] and draft["budget"]["attempt"] == 1
    assert draft == cli(library, capsys, "review", tool, 2)
    assert shop.requests == ["/catalog"]
    result = cli(
        library,
        capsys,
        "test",
        tool,
        2,
        "--revision",
        draft["tool"]["revision"],
        "--plan-sha256",
        draft["plan_sha256"],
        "--approve-plan",
    )
    assert result["state"] == "tested" and len(result["checks"]) == 4
    assert result["tool"]["live"] == 1
    stopped = cli(library, capsys, "cancel", tool, 2, "--revision", result["tool"]["revision"])
    assert stopped["state"] == "cancelled"
    assert library.published()[0].publication.version == 1
    assert shop.requests == ["/catalog"] * 2


def test_other_test_paths_cannot_spend_repair_budget(published, shop, tmp_path):
    library, original = published
    shop.page = CHANGED
    failure = call(library, original, shop.base, broken=True)
    draft = propose(library, failure, shop.base, CHANGED)
    tool = draft["tool"]["id"]
    app = Interface(tmp_path / "ui", tmp_path / "jobs", library.directory, start_worker=False)
    try:
        with pytest.raises(InterfaceError, match="repair test"):
            app.dispatch(
                "evaluate",
                {"tool_id": tool, "version": 2, "approved_plan": True, "suite": draft["plan"]},
            )
    finally:
        app.close()
    library.retire(tool, revision=draft["tool"]["revision"])
    with pytest.raises(LibraryError, match="repair test"):
        _matching_version(
            library, original["tool"]["name"], draft["version"]["sha"], draft["plan_sha256"]
        )
    assert service.inspect_failure(library, failure)["category"] == "revoked"
    assert shop.requests == ["/catalog"]


def test_cancel_running_check_and_reject_duplicate_execution(published, shop, monkeypatch):
    library, original = published
    shop.page = CHANGED
    failure = call(library, original, shop.base, broken=True)
    draft = propose(library, failure, shop.base, CHANGED)
    tool = draft["tool"]["id"]
    revision = draft["tool"]["revision"]
    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def pending(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    monkeypatch.setattr(checks, "replay_workflow", pending)

    async def test_once():
        return await service.test_repair(
            library,
            tool,
            2,
            revision=revision,
            plan_sha256=draft["plan_sha256"],
            approved_plan=True,
        )

    async def exercise():
        task = asyncio.create_task(test_once())
        await asyncio.wait_for(started.wait(), timeout=5)
        with pytest.raises(LibraryError, match="stale"):
            await test_once()
        service.cancel(Library(library.directory), tool, 2, revision=revision)
        with pytest.raises(LibraryError, match="cancelled"):
            await asyncio.wait_for(task, timeout=5)
        assert cleaned.is_set()

    asyncio.run(exercise())
    assert service.review(library, tool, 2)["state"] == "cancelled"
    assert shop.requests == ["/catalog"]
    assert library.published()[0].publication.version == 1


def test_preflight_error_never_leaks_message_or_exports_workflow(tmp_path, capsys):
    library = Library(tmp_path / "tools")
    path = tmp_path / "failure.json"
    path.write_text(json.dumps({"category": "input", "message": "private-value"}))
    result = cli(library, capsys, "inspect", path)
    assert result["category"] == "invalid_input" and not result["repairable"]
    assert "private-value" not in json.dumps(result)
    target = tmp_path / "copy"
    cli(library, capsys, "inspect", path, "--export", target, status=2)
    assert not target.exists()


def test_timed_out_attempt_cleans_up_and_stays_spent(published, shop, monkeypatch):
    library, original = published
    shop.page = CHANGED
    failure = call(library, original, shop.base, broken=True)
    for invalid in (0, 301, True):
        with pytest.raises(LibraryError):
            propose(library, failure, shop.base, CHANGED, max_seconds=invalid)
    draft = propose(library, failure, shop.base, CHANGED, max_seconds=1, attempt_limit=1)
    tool = draft["tool"]["id"]
    cleanup = []

    async def pending(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cleanup.append(True)

    monkeypatch.setattr(checks, "replay_workflow", pending)
    with pytest.raises(LibraryError, match="time limit"):
        asyncio.run(
            service.test_repair(
                library,
                tool,
                2,
                revision=draft["tool"]["revision"],
                plan_sha256=draft["plan_sha256"],
                approved_plan=True,
            )
        )
    assert cleanup == [True] and shop.requests == ["/catalog"]
    assert service.review(library, tool, 2)["state"] == "failed"
    with pytest.raises(LibraryError, match="budget exhausted"):
        propose(library, failure, shop.base, CHANGED)
    assert library.published()[0].publication.version == 1
