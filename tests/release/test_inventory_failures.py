"""A failing child cannot retry, escape the reviewed paths or return a partial valuation."""

import asyncio
import json
from pathlib import Path

import pytest
from inventory_site import A, B, expected, proposal, serve, task

from browser_to_mcp.builder.contracts import check_task, make_candidate
from browser_to_mcp.jobs.models import JobError
from browser_to_mcp.replay import WorkflowExecutionError, render_input_pairs, replay_workflow
from browser_to_mcp.tracing import WorkflowTrace


def candidate(base, **limits):
    request = task(base)
    if "max_actions" in limits:
        request["inventory"]["max_actions"] = limits.pop("max_actions")
    checked, _ = check_task({**request, **limits})
    value = proposal()
    value["inventory"]["listing"]["empty_selector"] = ".empty"
    return make_candidate(checked, json.dumps(value))[0]


def run(loaded, inputs, traces):
    return replay_workflow(loaded, render_input_pairs(loaded.workflow, inputs), trace_dir=traces)


@pytest.mark.parametrize(
    "mode, suffix, count",
    [
        ("outside", "url", 2),
        ("loop", "paging", 2),
        ("broken", "rating", 2),
        ("missing", "rating", 2),
        ("hidden", "rating", 2),
        ("ambiguous", "rating", 2),
        ("canonical", "product_url", 3),
        ("stock", "stock", 3),
        ("long", "description", 3),
        ("write", "result", 3),
        ("redirect", "result", 3),
        ("navigate", "result", 3),
    ],
)
def test_child_failure_stops_at_first_bad_read(tmp_path, mode, suffix, count):
    with serve() as (site, base):
        site.mode = mode
        with pytest.raises(WorkflowExecutionError) as failed:
            asyncio.run(run(candidate(base), B, tmp_path))
        error = failed.value
        assert error.path.endswith(suffix), error
        if mode in {"write", "redirect", "navigate"}:
            assert error.category == "permission"
        trace = WorkflowTrace.model_validate_json(Path(error.trace_path).read_bytes())
        assert trace.status == "failed" and not trace.outputs
        assert trace.actions[-1].pages[-1].outcome == "failed"
        assert len(site.requests) == count
        assert all(method == "GET" and path != "/outside" for method, path in site.requests)


@pytest.mark.parametrize("limits", [dict(max_actions=6), dict(max_pages=3), dict(max_items=32)])
def test_limits_are_shared_across_children(tmp_path, limits):
    with serve() as (site, base):
        with pytest.raises(WorkflowExecutionError) as failed:
            asyncio.run(run(candidate(base, **limits), A, tmp_path))
        assert "incomplete" in failed.value.message
        assert len(site.requests) <= 36
        if "max_actions" in limits:
            assert len(site.requests) == 3


def test_identical_links_and_alternate_upc_links(tmp_path):
    with serve() as (site, base):
        site.mode = "duplicates"
        result = asyncio.run(run(candidate(base), B, tmp_path))
        answers = expected(base, "B")
        answers["collection"].update(listing_rows=13, product_visits=12)
        assert result.outputs == answers
        assert site.requests.count(("GET", "/products/011")) == 1


def test_confirmed_empty_category(tmp_path):
    with serve() as (site, base):
        site.mode = "empty"
        result = asyncio.run(run(candidate(base), B, tmp_path))
        assert result.outputs["filtered"] == result.outputs["result"] == []
        assert result.outputs["summary"] == [
            dict(category="Travel", count=0, total_stock=0, average_price=None, inventory_value=0.0)
        ]
        assert len(site.requests) == 2


def test_cancel_during_detail(tmp_path, monkeypatch):
    from browser_to_mcp.inventory import traversal

    entered = asyncio.Event()

    async def hold(page, *_args):
        entered.set()
        await page.wait_for_function("() => false", timeout=20000)

    monkeypatch.setattr(traversal, "read_detail", hold)

    async def exercise(loaded):
        pending = asyncio.create_task(run(loaded, B, tmp_path))
        await asyncio.wait_for(entered.wait(), timeout=15)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending

    with serve() as (site, base):
        asyncio.run(exercise(candidate(base)))
        trace = WorkflowTrace.model_validate_json(next(tmp_path.glob("*.json")).read_bytes())
        assert trace.actions[-1].pages[-1].outcome == "cancelled" and not trace.outputs
        assert len(site.requests) == 3


@pytest.mark.parametrize(
    "change",
    [
        {"scope": {"max_actions": 999}},
        {"source": "result"},
        {"detail": {"title": "{{input}}"}},
        {"listing": {"page_filename": "../products/{page}"}},
        {"action": "click"},
    ],
)
def test_proposal_cannot_expand_its_authority(change):
    checked, _ = check_task(task("https://127.0.0.1"))
    value = proposal()
    for key, field in change.items():
        if key in ("listing", "detail"):
            value["inventory"][key].update(field)
        else:
            value["inventory"][key] = field
    with pytest.raises(JobError) as failed:
        make_candidate(checked, json.dumps(value))
    assert failed.value.payload()["path"].startswith("proposal.inventory")


def test_invalid_token_error_omits_untrusted_class_names():
    checked, _ = check_task(task("https://127.0.0.1"))
    value = proposal()
    value["inventory"]["listing"]["rating_tokens"]["private page value"] = 9
    with pytest.raises(JobError) as failed:
        make_candidate(checked, json.dumps(value))
    payload = failed.value.payload()
    assert payload["path"] == "proposal.inventory.listing.rating_tokens"
    assert "private page value" not in json.dumps(payload)


def test_inventory_leaves_product_photos_unrequested(tmp_path):
    with serve() as (site, base):
        site.mode = "assets"
        assert asyncio.run(run(candidate(base), B, tmp_path)).outputs == expected(base, "B")
        assert all(path != "/photo.png" for _, path in site.requests)


def test_changed_homepage_fixture_fails_without_any_network(tmp_path):
    with serve() as (site, base):
        loaded = candidate(base)
        html = '<nav><a href="/categories/other/">Other</a></nav>'
        with pytest.raises(WorkflowExecutionError) as failed:
            asyncio.run(
                replay_workflow(
                    loaded,
                    render_input_pairs(loaded.workflow, B),
                    trace_dir=tmp_path,
                    evaluation_html=html,
                )
            )
        assert failed.value.path == "outputs.categories"
        assert failed.value.category == "assertion"
        assert not site.requests
