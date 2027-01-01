"""Public listing projections run against a fake transport with no browser."""

import asyncio
import json
from pathlib import Path

import pytest
from lookup_site import write
from test_listing_only import listing, reply
from test_listing_only import transport as transport

from browser_to_mcp import load_workflow
from browser_to_mcp.compiler import compile_workflow
from browser_to_mcp.replay import WorkflowExecutionError, replay_workflow
from browser_to_mcp.server import create_server
from browser_to_mcp.validation import WorkflowValidationError


def projected():
    raw = listing()
    raw["inputs"] = {"shelf": {"type": "string"}}
    raw["http"].update(
        url="https://api.example.org/{{shop}}/items?group={{group}}",
        choices={
            "paper": {"shop": "books", "group": "1"},
            "maps": {"shop": "travel", "group": "2"},
        },
        fields={"books": "collection.items"},
        projection={
            "columns": {"title": "data[].label", "qty": "stock"},
            "require": {"group": "{{group}}", "draft": False},
            "duplicates": "deduplicate",
            "unique_by": "title",
        },
    )
    return raw


def row(title, stock, **changes):
    return dict(group=1, draft=False, data=[{"label": title}], stock=stock) | changes


def body(*rows):
    return json.dumps({"collection": {"items": rows}, "unused": "private body"}).encode()


def run(loaded, path, *args):
    return asyncio.run(replay_workflow(loaded, list(args), path))


@pytest.mark.parametrize("rule", ["keep", "deduplicate", "reject"])
def test_projection_counts_source_rows_before_duplicate_handling(tmp_path, transport, rule):
    raw = projected()
    rules = raw["http"]["projection"]
    rules["duplicates"] = rule
    if rule == "keep":
        del rules["unique_by"]
    second = "B" if rule == "reject" else "A"
    transport.return_value = reply(body(row("A", 1), row(second, 1)))
    server = create_server([load_workflow(write(tmp_path, raw))], tmp_path / "calls")
    result = asyncio.run(server.call_tool("public_catalog", {"shelf": "paper"}))
    assert not result.isError
    proof = result.meta["verification"]["books"]
    trace = json.loads(Path(result.structuredContent["trace_path"]).read_text())
    assert trace["verification"]["books"] == proof
    assert proof["inspected"] == proof["valid_matches"] == 2
    assert proof["returned"] == (1 if rule == "deduplicate" else 2)
    assert proof["unique_records"] == (None if rule == "keep" else proof["returned"])
    assert proof["conflicts"] == (None if rule == "keep" else 0)
    assert proof["source_exhausted"] is None
    transport.assert_awaited_once()


def test_conflicting_projection_has_failure_evidence_without_rows(tmp_path, transport):
    transport.return_value = reply(body(row("A", 1), row("A", 2)))
    with pytest.raises(WorkflowExecutionError) as caught:
        run(load_workflow(write(tmp_path, projected())), tmp_path, "shelf=paper")
    error = caught.value
    assert error.conflict and error.attempts[0].outcome == "invalid_output"
    proof = error.verification["books"]
    assert (proof.method, proof.stop_reason, proof.conflicts) == ("http", "conflict", 1)
    assert proof.returned == 0 and proof.request_satisfied is None
    trace = json.loads(Path(error.trace_path).read_text())
    assert trace["outputs"] == {} and trace["verification"]["books"] == proof.model_dump()
    transport.assert_awaited_once()


def test_reviewed_choices_and_fresh_ordered_projection(tmp_path, transport):
    raw = projected()
    loaded = load_workflow(write(tmp_path, raw))
    schema = compile_workflow(loaded).input_schema
    assert schema["properties"]["shelf"]["enum"] == ["maps", "paper"]
    transport.side_effect = [
        reply(body(row("B", 0), row("A", 9))),
        reply(body(row("B", 1), row("A", 9))),
        reply(body(row("C", 4, group=2), row("C", 4, group=2))),
    ]
    for choice, expected in [
        ("paper", [("B", 0), ("A", 9)]),
        ("paper", [("B", 1), ("A", 9)]),
        ("maps", [("C", 4)]),
    ]:
        result = run(loaded, tmp_path, "shelf=" + choice)
        assert result.outputs == {"books": [dict(title=t, qty=q) for t, q in expected]}
        assert "private body" not in Path(result.trace_path).read_text()
    assert [call.args[0].url.raw_path for call in transport.await_args_list] == [
        b"/books/items?group=1",
        b"/books/items?group=1",
        b"/travel/items?group=2",
    ]
    raw["http"]["choices"]["paper"]["group"] = "3"
    assert load_workflow(write(tmp_path, raw)).manifest_digest != loaded.manifest_digest


@pytest.mark.parametrize("args", [[], ["shelf=unknown"], ["shelf=../books"], ["shelf=maps", "x=y"]])
def test_only_declared_inputs_can_send_a_request(tmp_path, transport, args):
    loaded = load_workflow(write(tmp_path, projected()))
    with pytest.raises(WorkflowExecutionError):
        run(loaded, tmp_path, *args)
    transport.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"choices": {"bad": {"shop": "x", "group": "2&admin=true"}}},
        {"choices": {"bad": {"shop": "../x", "group": "2"}}},
        {"choices": {"bad": {"shop": "books"}}},
        {"choices": {}},
        {"url": "https://{{shop}}.example.org/?group={{group}}"},
        {"url": "https://api.example.org/{{shop}}?token={{group}}"},
        {"fields": {"books": "collection.*"}},
        {"fields": {"books": "data[0]"}},
        {"projection": {"columns": {"title": "name"}}},
        {"listing_only": False},
    ],
)
def test_review_refuses_ambiguous_or_broader_contracts(tmp_path, change):
    raw = projected()
    raw["http"].update(change)
    with pytest.raises(WorkflowValidationError):
        load_workflow(write(tmp_path, raw))


@pytest.mark.parametrize(
    "items",
    [
        [row("A", 1, group=2)],
        [row("A", 1, draft=0)],
        [row("A", True)],
        [row("A", 1), row("A", 2)],
        [row("A", 1, data=[])],
        [row("A", 1, data=[{"label": "A"}] * 2)],
        [row("A", 1)] * 3,
        [row("A", 1, status=403)],
        [],
    ],
)
def test_whole_response_must_pass_before_deduplication(tmp_path, transport, items):
    transport.return_value = reply(body(*items))
    with pytest.raises(WorkflowExecutionError):
        run(load_workflow(write(tmp_path, projected())), tmp_path, "shelf=paper")
    transport.assert_awaited_once()


@pytest.mark.parametrize("items,source", [([4, 2], "$"), ([{"id": 4}, {"id": 2}], "id")])
def test_root_array_and_scalar_id(tmp_path, transport, items, source):
    raw = listing()
    raw["http"].update(fields={"books": "$"}, projection={"columns": {"qty": source}})
    del raw["outputs"]["books"]["items"]["properties"]["title"]
    transport.return_value = reply(json.dumps(items).encode())
    result = run(load_workflow(write(tmp_path, raw)), tmp_path)
    assert result.outputs == {"books": [{"qty": 4}, {"qty": 2}]}
    transport.assert_awaited_once()


def test_nested_restriction_stops_even_if_rows_match(tmp_path, transport):
    raw = projected()
    transport.return_value = reply(body(row("A", 1, data=[{"label": "A", "status": 403}])))
    with pytest.raises(WorkflowExecutionError) as exc:
        run(load_workflow(write(tmp_path, raw)), tmp_path, "shelf=paper")
    assert exc.value.attempts[0].outcome == "restricted"
    assert exc.value.verification["books"].stop_reason == "blocked"
    transport.assert_awaited_once()


@pytest.mark.parametrize(
    "status, outcome",
    [
        (b'"status":403.0', "restricted"),
        (b'"statusCode":4.29e2', "restricted"),
        (b'"code":401.00', "restricted"),
        (b'"status_code":500.0', "api_error"),
    ],
)
def test_numeric_status_cannot_disguise_a_failed_response(tmp_path, transport, status, outcome):
    payload = body(row("A", 1)).replace(b'"items":', status + b', "items":')
    transport.return_value = reply(payload)
    with pytest.raises(WorkflowExecutionError) as exc:
        run(load_workflow(write(tmp_path, projected())), tmp_path, "shelf=paper")
    assert exc.value.attempts[0].outcome == outcome
    assert json.loads(Path(exc.value.trace_path).read_text())["outputs"] == {}
    transport.assert_awaited_once()


def test_projection_never_implicit_and_binds_approval(tmp_path, transport):
    raw = listing()
    raw["http"]["fields"] = {"books": "$"}
    original = load_workflow(write(tmp_path, raw))
    transport.return_value = reply(b'[{"title":"First","qty":2}]')
    with pytest.raises(WorkflowExecutionError):
        run(original, tmp_path)
    raw["http"]["projection"] = {"columns": {"title": "title", "qty": "qty"}}
    updated = load_workflow(write(tmp_path, raw))
    assert updated.manifest_digest != original.manifest_digest
    raw["http"]["projection"]["columns"]["title"] = "label"
    assert load_workflow(write(tmp_path, raw)).manifest_digest != updated.manifest_digest


@pytest.mark.parametrize("price", [4, 4.0, 4.75])
def test_projected_number_keeps_json_representation_in_mcp_and_trace(tmp_path, transport, price):
    raw = projected()
    raw["outputs"]["books"]["items"]["properties"]["qty"] = {"type": "number"}
    loaded = load_workflow(write(tmp_path, raw))
    transport.return_value = reply(body(row("A", price)))
    server = create_server([loaded], tmp_path / "calls")
    result = asyncio.run(server.call_tool("public_catalog", {"shelf": "paper"}))
    assert not result.isError
    payload = result.structuredContent
    trace = json.loads(Path(payload["trace_path"]).read_text())
    for output in (payload, trace):
        observed = output["outputs"]["books"][0]["qty"]
        assert type(observed) is type(price) and observed == price
    transport.assert_awaited_once()
