"""Task lookup must fail closed before any browser, builder or provider can start."""

import asyncio
import json
from pathlib import Path

import pytest
from evaluation_site import candidate, serve, write_candidate
from pydantic import ValidationError
from test_matching import BASE, listing, request

from browser_to_mcp.library import store
from browser_to_mcp.library.matching import ListingTask
from browser_to_mcp.server import create_server


def call(server, task, **options):
    return asyncio.run(server.call_tool("run_saved_task", {"task": task, **options}))


@pytest.fixture
def library(tmp_path, monkeypatch):
    # The installed-package journey tests the full evaluation and approval path.
    monkeypatch.delenv("BROWSER_TO_MCP_LAUNCHER", raising=False)
    monkeypatch.setattr(store, "snapshot", lambda directory: "{}")
    monkeypatch.setattr(store, "verify", lambda *args: None)
    return store.Library(tmp_path / "library")


def publish(library, data, tool_id=None):
    path = write_candidate(library.directory / "example.yaml", data)
    info = library.import_draft(path, origin="controlled search", tool_id=tool_id)
    tool = info["tool"]["id"]
    version = info["version"]["version"]
    reviewed = library.attach_tests(tool, version, library.directory, store.digest(b"plan"))
    library.activate(
        tool,
        version,
        revision=reviewed["tool"]["revision"],
        candidate_sha256=reviewed["version"]["sha"],
        approve=True,
    )
    return tool


def app(library):
    return create_server(
        library.published(), trace_dir=library.directory / "traces", library=library
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"order": "price"},
        {"inputs": {"query": "red"}},
        {"inputs": {**request()["inputs"], "unknown": "private_value"}},
        {"count": True},
        {"count": 0},
        {"duplicates": "keep"},
        {"start_url": "https://user:private_value@example.org/", "inputs": {}},
        {"start_url": "https://example.org/?token=private_value", "inputs": {}},
    ],
)
def test_invalid_task_rejected_without_echoing_values(library, changes):
    task = request() | changes
    with pytest.raises(ValidationError):
        ListingTask(**task)
    result = call(app(library), task)
    assert result.isError and result.structuredContent["status"] == "invalid_task"
    assert "private_value" not in str(result)


def test_no_match_ignores_drafts_and_paged_workflows(library):
    publish(library, candidate(BASE))
    path = write_candidate(library.directory / "draft.yaml", listing())
    library.import_draft(path, origin="unapproved")
    before = library.list()
    result = call(app(library), request())
    assert result.structuredContent["status"] == "no_match"
    assert result.structuredContent["reasons"] == ["scope"]
    assert "draft" in result.structuredContent["message"]
    assert library.list() == before and not (library.directory / "traces").exists()


def test_choose_then_pin_version_and_never_replace_it(library):
    with serve() as site:
        publish(library, listing(site.base, "first"))
        selected = publish(library, listing(site.base, "second"))
        server = app(library)
        task = request(site.base)
        reply = call(server, task)
        assert reply.structuredContent["status"] == "choose"
        options = reply.structuredContent["matches"]
        assert [opt["workflow"] for opt in options] == ["first", "second"]
        pin = options[1]["selection"]
        assert pin["version"] == 1 and pin["tool_id"] == selected
        assert not site.hits
        assert call(server, task, selection=pin | {"manifest_digest": "bad"}).isError
        assert call(server, task | {"count": 25}, selection=pin).isError
        assert not site.hits

        replay = call(server, task, selection=pin)
        assert not replay.isError and replay.structuredContent["workflow"] == "second"
        assert len(site.hits) == 1
        # Even identical workflow bytes under a new version require a fresh lookup.
        publish(library, listing(site.base, "second"), tool_id=selected)
        for current in (server, app(library)):
            stale = call(current, task, selection=pin)
            assert stale.isError and stale.structuredContent["status"] == "unavailable"
            assert "outputs" not in stale.structuredContent
        assert len(site.hits) == 1


def test_fresh_inputs_and_verified_prefix_preserve_first_page_trace(library):
    with serve() as site:
        publish(library, listing(site.base))
        server = app(library)
        task = request(site.base)
        lookup = call(server, task, lookup_only=True)
        pin = lookup.structuredContent["matches"][0]["selection"]
        assert not site.hits
        task["inputs"]["query"] = "all"
        replay = call(server, task | {"count": 1}, selection=pin)
        data = replay.structuredContent
        assert not replay.isError and not data["partial"]
        assert len(data["outputs"]["products"]) == 1
        report = data["verification"]["products"]
        assert report["request_satisfied"] and report["returned"] == 1
        assert report["requested_count"] == 1 and report["source_exhausted"] is None
        trace = json.loads(Path(data["trace_path"]).read_text())
        assert trace["outputs"]["products"][:1] == data["outputs"]["products"]
        assert len(trace["outputs"]["products"]) == 3
        short = call(server, request(site.base) | {"count": 2})
        assert short.structuredContent["partial"]
        assert short.meta["verification"]["products"]["returned"] == 1
        assert short.meta["verification"]["products"]["request_satisfied"] is False
        assert len(site.hits) == 2


def test_retirement_between_match_and_replay_stops_the_request(library, monkeypatch):
    tool = publish(library, listing())
    server = app(library)
    check = library.is_current

    def retire_after_lookup(loaded):
        available = check(loaded)
        if available:
            library.retire(tool, revision=library.list()[0]["revision"])
        return available

    monkeypatch.setattr(library, "is_current", retire_after_lookup)
    result = call(server, request())
    assert result.isError and result.structuredContent["status"] == "unavailable"
    assert "outputs" not in result.structuredContent
    assert not (library.directory / "traces").exists()


def test_task_lookup_is_library_only_and_cannot_shadow_a_tool(library):
    publish(library, listing(name="run_saved_task"))
    server = app(library)
    tools = asyncio.run(server.list_tools())
    assert [tool.name for tool in tools] == ["run_saved_task", "run-saved-task"]
    lookup = asyncio.run(
        server.call_tool("run-saved-task", {"task": request(), "lookup_only": True})
    )
    assert lookup.structuredContent["status"] == "matched"
    assert not asyncio.run(create_server([]).list_tools())
