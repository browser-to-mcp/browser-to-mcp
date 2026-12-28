"""Independent listings use exactly one reviewed JSON response. No live traffic."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from lookup_site import contract, write

from browser_to_mcp import load_workflow
from browser_to_mcp.cli import run
from browser_to_mcp.evaluation.service import digest, evaluate
from browser_to_mcp.library.store import Library, LibraryError
from browser_to_mcp.replay import PlaywrightReplayEngine, WorkflowExecutionError, replay_workflow
from browser_to_mcp.server import create_server
from browser_to_mcp.tracing import attempt_summary
from browser_to_mcp.validation import WorkflowValidationError

ROWS = [{"title": "The Challenge", "qty": 0}, {"title": "Maps", "qty": 12}]
BODY = json.dumps({"items": ROWS, "ignored": "private-response"}).encode()


def listing():
    return dict(
        name="public_catalog",
        description="Read a fictional catalog",
        version=1,
        risk="read_only",
        manifest={"version": 1},
        permissions={"allowed_domains": ["api.example.org"]},
        inputs={},
        steps=[],
        http=dict(
            listing_only=True,
            url="https://api.example.org/catalog",
            fields={"books": "items"},
            timeout_seconds=2,
            total_timeout_seconds=5,
        ),
        outputs=dict(
            books=dict(
                type="array",
                max_items=2,
                items=dict(properties={"title": {"type": "string"}, "qty": {"type": "integer"}}),
            )
        ),
        success=[dict(id="rows", field="books", assertion="output_matches_schema")],
    )


def reply(body, status=200, media="application/json"):
    return httpx.Response(status, headers={"Content-Type": media}, stream=httpx.ByteStream(body))


@pytest.fixture
def transport():
    with (
        patch("browser_to_mcp.http_lookup.client.resolve_address", return_value="93.184.216.34"),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request") as get,
        patch.object(PlaywrightReplayEngine, "_run", side_effect=AssertionError) as browser,
    ):
        yield get
        browser.assert_not_called()


def test_listing_is_a_separate_reviewed_contract(tmp_path, capsys, transport):
    raw = listing()
    path = write(tmp_path, raw)
    assert run(["dry-run", str(path)]) == 0
    review = json.loads(capsys.readouterr().out)
    assert review["http"] == raw["http"] and review["steps"] == []
    transport.assert_not_called()
    transport.return_value = reply(BODY)
    result = asyncio.run(replay_workflow(load_workflow(path), [], tmp_path))
    transport.assert_awaited_once()
    request = transport.await_args.args[0]
    assert request.method == "GET" and str(request.url) == "https://93.184.216.34/catalog"
    assert request.headers["host"] == "api.example.org"
    assert not {"cookie", "authorization"}.intersection(request.headers)
    assert result.outputs == {"books": ROWS}
    assert result.verification["books"].source_exhausted is None
    trace = Path(result.trace_path).read_text()
    assert "private-response" not in trace and "api.example.org" not in trace
    metadata = json.loads(trace)["metadata"]
    assert metadata["browser_name"] == "none"
    assert "feed_transport" not in metadata
    assert metadata["usage"] == {
        "local_browser_launches": 0,
        "hosted_browser_requests": 0,
        "model_requests": 0,
    }
    raw["http"]["url"] += "/v2"
    assert load_workflow(write(tmp_path, raw)).manifest_digest != review["manifest_digest"]
    old = contract(SimpleNamespace(server_port=8688))
    assert load_workflow(write(tmp_path, old)).manifest_digest == (
        "sha256:7b0b657024804348a253ebcf20ca7a433d4d75d7b1351de9b87304a10f0f1de3"
    )


@pytest.mark.parametrize(
    "section,changes",
    [
        ("http", {"url": "http://api.example.org/catalog"}),
        ("http", {"url": "https://sub.api.example.org/catalog"}),
        ("http", {"url": "https://api.example.org/{{item}}"}),
        ("http", {"url": "https://api.example.org/path/../catalog"}),
        ("http", {"url": "https://api.example.org/catalog?token=secret"}),
        ("http", {"listing_only": False}),
        ("http", {"listing_only": 1}),
        ("permissions", {"feed_only": True}),
        ("permissions", {"static_only": True}),
        ("permissions", {"read_profile": "other"}),
        ("permissions", {"requires_authentication": True}),
        ("permissions", {"allowed_domains": ["api.example.org", "example.org"]}),
        ("inputs", {"item": {"type": "string"}}),
        ("outputs", {"books": {"type": "string"}}),
        ("books", {"sensitive": True}),
        ("books", {"allow_empty": True}),
    ],
)
def test_listing_rejects_other_grants_and_shapes(tmp_path, section, changes):
    raw = listing()
    (raw["outputs"] if section == "books" else raw)[section].update(changes)
    with pytest.raises(WorkflowValidationError):
        load_workflow(write(tmp_path, raw))


def test_no_browser_or_html_fixture_or_runtime_url(tmp_path, transport):
    raw = listing()
    loaded = load_workflow(write(tmp_path, raw))
    for inputs, fixture in [(["url=https://other.example.org/"], None), ([], "<p>offline</p>")]:
        with pytest.raises(WorkflowExecutionError):
            asyncio.run(replay_workflow(loaded, inputs, evaluation_html=fixture))
    raw["steps"] = contract(SimpleNamespace(server_port=8688))["steps"]
    with pytest.raises(WorkflowValidationError):
        load_workflow(write(tmp_path, raw))
    transport.assert_not_called()


@pytest.mark.parametrize(
    "payload,code",
    [
        (reply(BODY, 403), "restricted"),
        (reply(BODY, 429), "restricted"),
        (reply(BODY, 302), "redirect"),
        (reply(BODY, media="text/html"), "restricted"),
        (reply(BODY, media="text/plain"), "invalid_shape"),
        (reply(b'{"status":403}'), "restricted"),
        (reply(b'{"items":[{"message":"sign in required"}]}'), "restricted"),
        (reply(b'{"items":'), "invalid_json"),
        (reply(b"x" * 262145), "too_large"),
        (reply(b'{"items":[]}'), "invalid_output"),
        (reply(b'{"items":[{"title":"private-response","qty":"1"}]}'), "invalid_output"),
        (reply(json.dumps({"items": [ROWS[1]] * 3}).encode()), "invalid_output"),
        (ConnectionRefusedError("private-response"), "connection_refused"),
        (httpx.ConnectTimeout("private-response"), "timeout"),
    ],
)
def test_listing_failures_do_not_fall_back(tmp_path, transport, payload, code):
    loaded = load_workflow(write(tmp_path, listing()))
    transport.side_effect = [payload]
    with pytest.raises(WorkflowExecutionError) as failed:
        asyncio.run(replay_workflow(loaded, [], tmp_path))
    transport.assert_awaited_once()
    assert [a.outcome for a in failed.value.attempts] == [code]
    summary = attempt_summary(failed.value.attempts)
    assert summary["recovery"]["remaining"]["attempts"] == 0
    trace = Path(failed.value.trace_path).read_text()
    assert "private-response" not in trace and json.loads(trace)["outputs"] == {}
    if isinstance(payload, httpx.Response):
        assert payload.is_closed


def test_listing_cancellation_closes_the_response(tmp_path, transport):
    loaded = load_workflow(write(tmp_path, listing()))
    reading = asyncio.Event()

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield BODY
            reading.set()
            await asyncio.Event().wait()

    response = httpx.Response(
        200, headers={"Content-Type": "application/json"}, stream=Interrupted()
    )
    transport.return_value = response

    async def cancel():
        task = asyncio.create_task(replay_workflow(loaded, [], tmp_path))
        await asyncio.wait_for(reading.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert response.is_closed
    trace = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert trace["outputs"] == {} and trace["attempts"][0]["outcome"] == "cancelled"


def test_publication_needs_an_independent_plan_and_approval(tmp_path, transport):
    source = write(tmp_path, listing())
    library = Library(tmp_path / "library")
    draft = library.import_draft(source, origin="Fictional catalog")
    tool = draft["tool"]["id"]
    suite = tmp_path / "suite.json"
    empty = dict(outcome="error", category="assertion", path="outputs.books")
    suite.write_text(
        json.dumps(
            dict(
                name="Controlled listing",
                requirements_source="Catalog",
                expectations_source="Known rows",
                mode="controlled",
                not_applicable={
                    tag: "Fixed endpoint"
                    for tag in (
                        "changed_inputs",
                        "combined_filters",
                        "multiple_pages",
                        "invalid_input",
                    )
                },
                cases=[
                    dict(
                        id="sample",
                        inputs={},
                        covers=["demonstration"],
                        expected=dict(outcome="outputs", outputs=dict(books=ROWS)),
                    ),
                    dict(id="empty", inputs={}, covers=["zero_results"], expected=empty),
                    dict(id="missing", inputs={}, covers=["changed_page"], expected=empty),
                ],
            )
        )
    )
    transport.side_effect = [reply(BODY), reply(b'{"items":[]}'), reply(b"{}")]
    pin = digest(suite.read_bytes())
    evidence = tmp_path / "evidence"
    report = asyncio.run(evaluate(source, suite, evidence, pin))
    assert report.eligible, report.blockers
    assert [case.methods for case in report.observations] == [["http"]] * 3
    review = library.attach_tests(tool, 1, evidence, pin)
    assert review["version"]["state"] == "tested"
    with pytest.raises(LibraryError, match="Explicit approval"):
        library.activate(
            tool, 1, revision=review["tool"]["revision"], candidate_sha256=review["version"]["sha"]
        )
    assert not library.published()
    library.activate(
        tool,
        1,
        revision=review["tool"]["revision"],
        candidate_sha256=review["version"]["sha"],
        approve=True,
    )
    transport.side_effect = [reply(BODY)]
    server = create_server(library.published(), tmp_path / "calls")
    result = asyncio.run(server.call_tool("public_catalog", {}))
    assert result.structuredContent["outputs"] == {"books": ROWS}
    assert result.meta["final_method"] == "http"
