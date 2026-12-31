"""Run approved listings by task without inferring additional network access."""

import json
from pathlib import Path

import pytest
from evaluation_site import answers, candidate, write_candidate
from pydantic import ValidationError
from test_matching import BASE, listing, request
from test_saved_tasks import app, call, publish
from test_saved_tasks import library as library

from browser_to_mcp.compiler import compile_workflow
from browser_to_mcp.library.matching import ListingTask, mismatch
from browser_to_mcp.loader import load_workflow
from browser_to_mcp.replay import ReplayResult, parse_input_pairs
from browser_to_mcp.verification.completeness import listing_report


def compile_listing(tmp_path, data):
    return compile_workflow(load_workflow(write_candidate(tmp_path / "test.yaml", data)))


def paged(mode=None):
    data = candidate(BASE)
    paging = data["steps"][-1]["paging"]
    paging["max_pages_input"] = "page_cap"
    data["inputs"]["page_cap"] = {"type": "integer", "required": False}
    if mode:
        del paging["page_parameter"]
        if mode == "scroll":
            del paging["next_selector"]
        paging["mode"] = mode
        data["inputs"]["count"] = {"type": "integer", "required": False}
    return data


def with_details(data, *, static=False):
    rule = dict(link="product_url", path="/products/*", max_visits=3)
    data["steps"][-1]["record"]["details"] = dict(
        rule,
        static_listing=static,
        fields={
            "material": {"selector": "dd"},
            "manual": {"selector": ".manual", "source": "href", "path_prefix": "/guides/"},
        },
    )
    data["outputs"]["products"]["items"]["properties"].update(
        material={"type": "string"}, manual={"type": "string", "nullable": True}
    )
    task = request()
    task["fields"].update(material={}, manual={"link_path_prefix": "/guides/", "nullable": True})
    task.update(details=dict(rule, fields=["manual", "material"]), static_only=static)
    return task


@pytest.mark.parametrize(
    "change",
    [
        {"max_pages": 0},
        {"max_pages": False},
        {"max_pages": 21},
        {"max_pages": 51, "paging_mode": "scroll"},
        {"paging_mode": "load_more"},
        {"inputs": {**request()["inputs"], "page_cap": 2}},
        {"unique_by": None, "max_pages": 1},
        {"duplicates": "reject", "max_pages": 1},
    ],
)
def test_invalid_traversal_contracts(change):
    with pytest.raises(ValidationError):
        ListingTask(**(request() | change))


@pytest.mark.parametrize(
    "change",
    [
        {"link": "title"},
        {"path": "/other/*"},
        {"fields": ["other"]},
        {"fields": ["product_url"]},
        {"fields": ["manual", "manual"]},
        {"max_visits": True},
        {"max_visits": 101},
        {"selector": "private_value"},
    ],
)
def test_invalid_details_do_not_echo_values(library, change):
    task = with_details(listing())
    task["details"].update(change)
    result = call(app(library), task)
    assert result.isError and result.structuredContent["status"] == "invalid_task"
    assert "private_value" not in str(result)


def test_details_require_exact_link_rule_sources_and_static_mode(tmp_path):
    data = listing()
    task = with_details(data, static=True)
    compiled = compile_listing(tmp_path, data)
    assert mismatch(ListingTask(**task), compiled) is None
    for change, reason in (
        ({"details": None}, "details"),
        ({"details": task["details"] | {"fields": ["manual", "price_text"]}}, "details"),
        ({"details": task["details"] | {"path": "/products/*/extra"}}, "details"),
        ({"details": task["details"] | {"max_visits": 4}}, "details"),
        ({"fields": task["fields"] | {"manual": {"nullable": True}}}, "fields"),
        ({"fields": task["fields"] | {"manual": {"link_path_prefix": "/guides/"}}}, "fields"),
        ({"static_only": False}, "permissions"),
        ({"count": 1}, "detail_count"),
        ({"count": 4}, "count"),
    ):
        assert mismatch(ListingTask(**(task | change)), compiled) == reason


def test_linked_page_limit_must_be_enforceable(tmp_path):
    fixed = compile_listing(tmp_path, candidate(BASE))
    adjustable = compile_listing(tmp_path, paged())
    task = ListingTask(**request(), max_pages=1)
    assert mismatch(task, fixed) == "paging"
    assert mismatch(task, adjustable) is None
    assert mismatch(ListingTask(**request(), max_pages=2), fixed) is None
    assert mismatch(ListingTask(**request(), max_pages=3), adjustable) == "paging"
    assert mismatch(ListingTask(**request(), max_pages=2, paging_mode="scroll"), fixed) == "paging"
    assert mismatch(task, compile_listing(tmp_path, listing())) == "scope"


def test_filters_and_sensitive_page_metadata_never_selected(tmp_path):
    task = ListingTask(**request(), max_pages=2)
    data = paged()
    data["steps"][-1]["paging"]["filters"] = [dict(field="title", op="contains", value="red")]
    assert mismatch(task, compile_listing(tmp_path, data)) == "paging"
    data = paged()
    data["outputs"]["collection"]["properties"]["pages_read"]["sensitive"] = True
    assert mismatch(task, compile_listing(tmp_path, data)) == "fields"


@pytest.mark.parametrize("mode", [None, "load_more", "scroll"])
def test_reuse_binds_reviewed_inputs_and_preserves_paging_status(library, monkeypatch, mode):
    data = paged(mode)
    task = request() if not mode else with_details(data)
    task.update(max_pages=1, paging_mode=mode, count=1)
    calls = []

    async def replay(loaded, pairs, **kwargs):
        inputs = parse_input_pairs(pairs, loaded.workflow)
        calls.append(inputs)
        outputs = answers(BASE, keys=("red",) if mode else ("blue", "red"), pages=1)
        if mode:
            outputs["products"][0].update(material="paper", manual=None)
        report = listing_report(
            step=loaded.workflow.steps[-1],
            inputs=inputs,
            inspected=len(outputs["products"]),
            returned=len(outputs["products"]),
            reason="end",
            seconds=0.1,
        )
        return ReplayResult(
            loaded.workflow.name,
            loaded.manifest_digest,
            outputs,
            (),
            0.1,
            verification={"products": report},
        )

    monkeypatch.setattr("browser_to_mcp.server.replay_workflow", replay)
    publish(library, data)
    server = app(library)
    lookup = call(server, task, lookup_only=True).structuredContent
    assert lookup["status"] == "matched"
    match = lookup["matches"][0]
    assert match["max_pages"] == 2 and match["status_output"] == "collection"
    if mode:
        assert match["max_visits"] == 3
    pin = match["selection"]
    assert call(server, task | {"max_pages": 3}, selection=pin).isError
    assert not calls
    result = call(server, task, selection=pin)
    body = result.structuredContent
    expected = dict(task["inputs"], page_cap=1)
    if mode:
        expected["count"] = 1
    assert calls == [expected]
    assert body["reused"] and body["manifest_digest"] == pin["manifest_digest"]
    assert len(body["outputs"]["products"]) == 1 and not body["partial"]
    assert body["outputs"]["collection"] == answers(BASE, pages=1)["collection"]
    report = body["verification"]["products"]
    assert report == result.meta["verification"]["products"]
    assert report["requested_count"] == report["returned"] == 1
    assert report["source_exhausted"] is bool(mode)
    assert report["stop_reason"] == ("end" if mode else "requested_count")


def test_saved_details_respect_page_cap_and_refresh_after_restart(library, monkeypatch):
    # Share the builder's loopback site, including its overlapping second page.
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "builder"))
    from builder_site import serve

    with serve() as (site, base):
        data = paged()
        task = with_details(data)
        opening, extraction = data["steps"]
        opening["url"] = base + "/books/?q={{query}}"
        opening["timeout_seconds"] = 10
        del data["inputs"]["color"]
        extraction["selector"] = "#catalog"
        extraction["record"]["rows"] = "article"
        extraction["timeout_seconds"] = extraction["paging"]["timeout_seconds"] = 10
        publish(library, data)
        task.update(start_url=opening["url"], inputs={"query": "notebook"}, max_pages=1)
        lookup = call(app(library), task, lookup_only=True)
        assert lookup.structuredContent["status"] == "matched" and not site.hits
        pin = lookup.structuredContent["matches"][0]["selection"]

        for limit, reason in [(1, "page_limit"), (2, "end")]:
            # Change a detail between server instances to distinguish fresh data from a cache.
            site.documents["/products/blue"] = f"<dl><dd>Paper {limit}</dd></dl>"
            site.documents["/products/green"] = (
                '<dl><dd>Cloth</dd></dl><a class="manual" href="/guides/green">Guide</a>'
            )
            site.documents["/products/red"] = "<dl><dd>Leather</dd></dl>"
            site.hits.clear()
            response = call(app(library), task | {"max_pages": limit}, selection=pin)
            assert not response.isError, response
            result = response.structuredContent
            assert result["reused"] and result["manifest_digest"] == pin["manifest_digest"]
            keys = ("blue", "green", "red")[: limit + 1]
            rows = answers(base, keys)["products"]
            rows[0].update(material=f"Paper {limit}", manual=None)
            rows[1].update(material="Cloth", manual=base + "/guides/green")
            if limit == 2:
                rows[2].update(material="Leather", manual=None)
            assert result["outputs"]["products"] == rows
            assert result["outputs"]["collection"] == {
                "pages_read": limit,
                "complete": limit == 2,
                "stop_reason": reason,
            }
            pages = ["/books/?q=notebook", "/books/?q=notebook&page=2"]
            assert site.hits == pages[:limit] + [f"/products/{key}" for key in keys]
            report = result["verification"]["products"]
            assert report["page_limit"] == limit and report["stop_reason"] == reason
            assert report["request_satisfied"] and report["source_exhausted"] is (limit == 2)
            assert report["returned"] == len(rows)
            trace = json.loads(Path(result["trace_path"]).read_text())
            assert trace["verification"] == result["verification"]
            visits = trace["actions"][-1]["pages"]
            assert [p["outcome"] for p in visits[:limit]] == ["next"] * (limit - 1) + [reason]
            assert [(p["row_index"], p["outcome"]) for p in visits[limit:]] == [
                (i, "detail") for i in range(len(rows))
            ]
