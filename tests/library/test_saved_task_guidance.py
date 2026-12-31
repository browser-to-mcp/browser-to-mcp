"""The next safe step must reach clients that read only MCP text or structured content."""

import json

import pytest
from test_matching import listing, request
from test_saved_tasks import app, call, publish
from test_saved_tasks import library as library

from browser_to_mcp.library import tasks
from browser_to_mcp.replay import WorkflowExecutionError


def guidance(reply, status):
    data = reply.structuredContent
    assert data["status"] == status
    assert json.loads(reply.content[0].text) == data
    assert data["next_step"] and "private_value" not in str(data)
    assert not {"outputs", "fetched_at"} & data.keys()
    return data


def test_no_approval_or_starter_opens_no_page(library, monkeypatch):
    server = app(library)
    data = guidance(call(server, request()), "no_match")
    assert data["reasons"] == ["empty_library"] and not data["review_commands"]
    assert "dashboard" in data["next_step"] and "restart" in data["next_step"]

    monkeypatch.setattr(tasks, "matching_starters", lambda task: ["books"])
    review = guidance(call(server, request()), "no_match")
    assert review["review_commands"] == ["browser-to-mcp templates enable books --dry-run"]
    assert "dry-run" in review["next_step"]
    assert library.list() == [] and not (library.directory / "traces").exists()


@pytest.mark.parametrize(
    ("change", "reason", "hint"),
    [
        ({"fields": {"title": {}, "product_url": {}, "private_value": {}}}, "fields", "names"),
        ({"count": 11}, "count", "fewer"),
        ({"static_only": True}, "permissions", "approved access"),
        ({"max_pages": 2}, "scope", "max_pages"),
        ({"start_url": request()["start_url"].replace("catalog", "private_value")}, "page", "path"),
    ],
)
def test_incompatible_requests_explain_the_difference(library, change, reason, hint):
    publish(library, listing())
    reply = call(app(library), request() | change)
    assert not reply.isError
    data = guidance(reply, "no_match")
    assert data["reasons"] == [reason]
    assert hint in data["details"][0] and "lookup_only" in data["next_step"]
    assert not (library.directory / "traces").exists()


def test_invalid_or_outdated_selection_never_opens_a_page(library):
    publish(library, listing())
    server = app(library)
    invalid = guidance(call(server, request(), selection={"private_value": 1}), "invalid_task")
    assert "lookup_only" in invalid["next_step"] and "full selection" in invalid["next_step"]
    result = call(server, request(), lookup_only=True)
    pin = result.structuredContent["matches"][0]["selection"]
    pin["tool_id"] = "private_value"
    stale = guidance(call(server, request(), selection=pin), "unavailable")
    assert "Restart" in stale["next_step"] and "lookup_only" in stale["next_step"]
    assert not (library.directory / "traces").exists()


@pytest.mark.parametrize(
    ("category", "message", "expected", "hint"),
    [
        ("permission", "HTTP response 403", "denied", "Stop"),
        ("runtime", "HTTP response 503", "temporary", "availability"),
        ("runtime", "Collection was cancelled.", "cancelled", "cancelled"),
        ("assertion", "Unconfirmed empty result.", "unknown", "could not be verified"),
    ],
)
def test_failed_read_keeps_error_and_explains_without_retry(
    library, monkeypatch, category, message, expected, hint
):
    calls = []

    async def fail(*args, **kwargs):
        calls.append(1)
        raise WorkflowExecutionError(category, "steps.open", message)

    monkeypatch.setattr("browser_to_mcp.server.replay_workflow", fail)
    publish(library, listing())
    reply = call(app(library), request())
    data = guidance(reply, "failed")
    assert reply.isError and len(calls) == 1
    assert data["message"] == message and data["category"] == category
    assert reply.meta["diagnosis"]["category"] == expected
    assert hint in data["next_step"] and "review_commands" not in data


def test_broken_layout_uses_reviewed_diagnosis_without_copying_private_fields(library, monkeypatch):
    async def fail(*args, **kwargs):
        raise WorkflowExecutionError("assertion", "outputs.products.0.title", "Missing title.")

    diagnosis = {
        "category": "layout_change",
        "message": "Confirm the layout change before proposing a repair.",
        "tool_id": "private_value",
        "repairable": True,
    }
    monkeypatch.setattr("browser_to_mcp.server.replay_workflow", fail)
    monkeypatch.setattr("browser_to_mcp.repair.service.failure_guidance", lambda *_: diagnosis)
    publish(library, listing())
    data = guidance(call(app(library), request()), "failed")
    assert data["next_step"] == diagnosis["message"]
    assert data["path"] == "outputs.products.0.title"
