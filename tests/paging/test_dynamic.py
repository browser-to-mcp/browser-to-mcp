"""Count-driven replay on append-only public listings, with real Chromium and MCP."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from paging_site import contract, expected, write_contract

from browser_to_mcp.compiler import compile_workflow
from browser_to_mcp.loader import load_workflow
from browser_to_mcp.replay import WorkflowExecutionError, parse_input_pairs, replay_workflow
from browser_to_mcp.validation import WorkflowValidationError


def listing(base, mode, *, max_pages=50, max_items=500):
    data = contract(base, style=mode, max_pages=max_pages, max_items=max_items)
    data["inputs"]["count"] = {"type": "integer", "required": False}
    paging = data["steps"][-1]["paging"]
    del paging["page_path"]
    paging["mode"] = mode
    if mode == "scroll":
        del paging["next_selector"]
    else:
        paging["next_selector"] = "button.more"
    return data


def run_listing(site, tmp_path, mode, case, count=None, **limits):
    data = listing(site.base, mode, **limits)
    loaded = write_contract(tmp_path / "listing.yaml", data)
    inputs = ["case=" + case]
    if count is not None:
        inputs.append(f"count={count}")
    return asyncio.run(replay_workflow(loaded, inputs, tmp_path / "traces"))


@pytest.mark.parametrize("mode", ["scroll", "load_more"])
@pytest.mark.parametrize(
    "case,count,indices,reason,batches",
    [
        ("full", None, (0,), "first_page", 1),
        ("full", 1, (0,), "requested_count", 1),
        ("full", 2, (0, 1), "requested_count", 2),
        ("overlap", 50, (0, 1, 2), "end", 3),
        ("empty", 10, (), "end", 1),
        ("end_only", 10, (0,), "end", 2),
    ],
)
def test_requested_unique_count(paging_site, tmp_path, mode, case, count, indices, reason, batches):
    result = run_listing(paging_site, tmp_path, mode, case, count)
    assert result.outputs == {
        "products": expected(paging_site.base, indices),
        "collection": dict(pages_read=batches, complete=reason == "end", stop_reason=reason),
    }
    trace = json.loads(Path(result.trace_path).read_text())
    verification = trace["verification"]["products"]
    assert verification["request_satisfied"] == (count is None or len(indices) == count)
    assert verification["source_exhausted"] == (reason == "end")
    assert verification["returned"] == len(indices)
    assert verification["requested_count"] == count
    pages = trace["actions"][-1]["pages"]
    assert len(pages) == batches
    assert pages[-1]["outcome"] == reason
    if case == "overlap":
        assert [p["rows_read"] for p in pages] == [1, 2, 1]
        assert [p["records_collected"] for p in pages] == [1, 2, 3]


@pytest.mark.parametrize("mode,count,batches", [("scroll", 500, 5), ("load_more", 150, 2)])
def test_large_list_stops_without_reading_the_rest(paging_site, tmp_path, mode, count, batches):
    result = run_listing(paging_site, tmp_path, mode, "bulk", count)
    assert result.outputs["collection"] == dict(
        pages_read=batches, complete=False, stop_reason="requested_count"
    )
    assert [row["title"] for row in result.outputs["products"]] == [
        f"Notebook {i}" for i in range(1, count + 1)
    ]


def test_batch_limit_keeps_only_verified_partial_results(paging_site, tmp_path):
    result = run_listing(paging_site, tmp_path, "scroll", "full", 50, max_pages=2)
    assert result.outputs["products"] == expected(paging_site.base, (0, 1))
    assert result.outputs["collection"] == dict(
        pages_read=2, complete=False, stop_reason="page_limit"
    )


@pytest.mark.parametrize(
    "case",
    [
        "repeat",
        "broken",
        "conflict",
        "duplicate_change",
        "replaced",
        "missing",
        "stalled",
        "ambiguous",
        "mixed_end",
        "form",
        "submit",
        "buy",
        "navigate",
        "write",
    ],
)
def test_broken_listing_never_reports_success(paging_site, tmp_path, case):
    with pytest.raises(WorkflowExecutionError) as exc:
        run_listing(paging_site, tmp_path, "load_more", case, 10)
    assert "incomplete" in exc.value.message
    if case in {"navigate", "write"}:
        assert exc.value.category == "permission"
    assert not paging_site.hits["forbidden"] and not paging_site.hits["write"]


@pytest.mark.parametrize("count", [None, 1])
def test_does_not_touch_a_control_when_the_initial_batch_is_enough(paging_site, tmp_path, count):
    result = run_listing(paging_site, tmp_path, "load_more", "write", count)
    assert result.outputs["products"] == expected(paging_site.base, (0,))
    assert not paging_site.hits["write"]


def test_legacy_numbered_workflow_digest_is_unchanged():
    loaded = load_workflow(Path("examples/paging/catalog.yaml"))
    assert (
        loaded.manifest_digest
        == "sha256:ca437b94bb3e07b52ad652580c5bdb61cd17c84fa7c1b332194ee933ec2ca904"
    )


@pytest.mark.parametrize(
    "change", ["count", "alias", "parameter", "control", "template", "pages", "rows"]
)
def test_invalid_modes_or_bounds_fail_before_launch(tmp_path, change):
    data = listing("http://127.0.0.1:8000", "scroll")
    paging = data["steps"][-1]["paging"]
    if change == "count":
        del data["inputs"]["count"]
    if change == "alias":
        paging["max_pages_input"] = "count"
    if change == "parameter":
        paging["page_parameter"] = "page"
    if change == "control":
        paging["next_selector"] = ".more"
    if change == "template":
        paging["end_selector"] = "{{case}}"
    if change == "pages":
        paging["max_pages"] = 51
    if change == "rows":
        data["outputs"]["products"]["max_items"] = 501
    with pytest.raises(WorkflowValidationError):
        write_contract(tmp_path / "invalid.yaml", data)


def test_cli_and_mcp_respect_reviewed_count_before_navigation(tmp_path):
    loaded = write_contract(
        tmp_path / "listing.yaml", listing("http://127.0.0.1:8000", "scroll", max_items=50)
    )
    compiled = compile_workflow(loaded)
    assert compiled.input_schema["properties"]["count"]["maximum"] == 50
    for value in ("0", "-1", "51", "1.5", "false"):
        with pytest.raises(WorkflowExecutionError) as exc:
            parse_input_pairs(["case=full", "count=" + value], loaded.workflow)
        assert exc.value.path == "inputs.count"


def test_mcp_omitted_count_and_explicit_count(paging_site, tmp_path):
    folder = tmp_path / "workflows"
    folder.mkdir()
    write_contract(folder / "listing.yaml", listing(paging_site.base, "load_more"))

    async def exercise():
        params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-c",
                "from browser_to_mcp.cli import main; main()",
                "server",
                "--workflow-dir",
                str(folder),
                "--trace-dir",
                str(tmp_path / "traces"),
            ],
            env={k: os.environ[k] for k in ["PLAYWRIGHT_BROWSERS_PATH"] if k in os.environ},
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                tool = (await client.list_tools()).tools[0]
                assert tool.inputSchema["properties"]["count"]["maximum"] == 500
                for value in (0, 501, True, 1.5):
                    rejected = await client.call_tool(tool.name, {"case": "full", "count": value})
                    assert rejected.isError
                assert not paging_site.hits
                for inputs, size, batches in (
                    ({}, 20, 1),
                    ({"count": 50}, 50, 3),
                    ({"count": 500}, 500, 5),
                ):
                    case = "bulk" if size == 500 else "jobs"
                    result = await client.call_tool(tool.name, {"case": case, **inputs})
                    assert not result.isError, result.content[:1]
                    outputs = result.structuredContent["outputs"]
                    report = result.meta["verification"]["products"]
                    assert report["request_satisfied"] and not report["source_exhausted"]
                    assert report["requested_count"] == inputs.get("count")
                    assert report["returned"] == size
                    assert "verification" not in result.structuredContent
                    assert len(outputs["products"]) == size
                    assert outputs["collection"]["pages_read"] == batches
                    assert outputs["collection"]["stop_reason"] == (
                        "requested_count" if inputs else "first_page"
                    )
                failed = await client.call_tool(tool.name, {"case": "conflict", "count": 2})
                assert failed.isError
                assert "outputs" not in failed.structuredContent
                report = failed.meta["verification"]["products"]
                assert report["conflicts"] == 1 and report["request_satisfied"] is None
                assert report["stop_reason"] == "conflict" and report["evidence"] == "unknown"
                control = await client.call_tool(tool.name, {"case": "two_visible", "count": 2})
                assert not control.isError
                assert control.structuredContent["outputs"]["products"] == expected(
                    paging_site.base, (0, 1)
                )
                assert control.meta["verification"]["products"]["request_satisfied"] is True
                baseline = await client.call_tool(tool.name, {"case": "overlap", "count": 3})
                assert not baseline.isError
                for _ in range(2):
                    run = await client.call_tool(tool.name, {"case": "widget", "count": 3})
                    assert not run.isError, run.content
                    assert run.structuredContent["outputs"] == baseline.structuredContent["outputs"]
                    report = run.meta["verification"]["products"]
                    assert report["request_satisfied"] and report["unique_records"] == 3
                    assert report["inspected"] == 4
                    assert "PRIVATE" not in json.dumps(report)
                    assert {n["relationship"] for n in report["frames"]} == {
                        "peripheral",
                        "detached",
                    }
                for case in ("frame_before", "frame_between", "late_frame"):
                    refused = await client.call_tool(tool.name, {"case": case, "count": 2})
                    assert refused.isError
                    assert refused.structuredContent["category"] == "permission"
                    assert "outputs" not in refused.structuredContent
                    report = refused.meta["verification"]["products"]
                    assert report["requested_count"] == 2 and report["returned"] == 0
                    assert report["frames"] == [
                        dict(
                            stage="execution",
                            host="127.0.0.1",
                            relationship="listing",
                            action="blocked",
                        )
                    ]
                    assert report["request_satisfied"] is report["source_exhausted"] is None
                    assert report["stop_reason"] == "blocked" and report["evidence"] == "unknown"
                    trace = json.loads(Path(refused.structuredContent["trace_path"]).read_text())
                    assert not trace["outputs"] and trace["verification"]["products"] == report
                assert not paging_site.hits["forbidden"]

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["scroll", "load_more"])
@pytest.mark.parametrize("limit,count,batches", [(None, 50, 3), (10, 10, 1)])
def test_task_build_uses_first_page_only_before_review(
    tmp_path, paging_site, mode, limit, count, batches
):
    from uuid import uuid4

    from browser_to_mcp.jobs.candidate import check_candidate
    from browser_to_mcp.jobs.models import Budgets
    from browser_to_mcp.jobs.store import JobStore
    from browser_to_mcp.jobs.worker import execute_phase

    store = JobStore(tmp_path / "jobs")
    task = dict(
        name="list_notebooks",
        description="Read notebook titles in display order.",
        start_url=f"{paging_site.base}/catalog?case=jobs&style={mode}",
        allowed_domains=["127.0.0.1"],
        inputs={},
        fields={"title": {"description": "Notebook title"}},
        unique_by="title",
        paging_mode=mode,
    )
    if limit is not None:
        # The first batch has 20 rows. A smaller reviewed limit still permits a preview.
        task["max_items"] = limit
    job = store.start_task(str(uuid4()), task, Budgets(browser_actions=6))
    job_id = job["id"]
    store.claim()
    asyncio.run(execute_phase(store, job_id))
    context = store.read_context(job_id)
    assert context["context"]["task"]["paging_mode"] == mode
    # This page has no visible end marker at build time. Never invent a selector.
    proposal = dict(
        status="draft",
        area="#results",
        record=dict(
            rows=".product",
            fields={"title": {"selector": ".title"}},
            unique_by="title",
            duplicates="deduplicate",
        ),
        paging={"next_selector": "button.more"} if mode == "load_more" else {},
    )
    store.submit_proposal(job_id, context["question_id"], context["revision"], proposal)
    store.claim()
    asyncio.run(execute_phase(store, job_id))
    ready = store.read(job_id)
    assert ready["state"] == "ready_for_review", ready
    assert ready["usage"]["browser_actions"] == 6
    assert ready["usage"]["model_requests"] == 0
    loaded, _ = check_candidate(store.read_artifact(job_id, "draft").decode())
    assert loaded.workflow.listing_limit == (limit or 500)
    result = asyncio.run(replay_workflow(loaded, [f"count={count}"]))
    assert result.outputs["result"] == [{"title": f"Notebook {i}"} for i in range(1, count + 1)]
    assert result.outputs["collection"] == dict(
        pages_read=batches, complete=False, stop_reason="requested_count"
    )


def test_distinct_titles_after_overlapping_batches(paging_site, tmp_path):
    data = listing(paging_site.base, "load_more")
    data["steps"][-1]["record"]["unique_by"] = "title"
    loaded = write_contract(tmp_path / "roles.yaml", data)
    first = asyncio.run(replay_workflow(loaded, ["case=distinct"]))
    report = first.verification["products"]
    assert report.inspected == 18 and report.unique_records == report.returned == 17
    assert report.scope == "first_page" and not report.source_exhausted
    full = asyncio.run(replay_workflow(loaded, ["case=distinct", "count=20"]))
    report = full.verification["products"]
    assert report.request_satisfied and not report.source_exhausted
    assert report.returned == report.unique_records == report.requested_count == 20
    assert report.inspected == 22 and report.conflicts == 0
    assert [r["title"] for r in full.outputs["products"]] == [f"Notebook {n}" for n in range(1, 21)]


@pytest.mark.parametrize("case,limit,reason", [("short", 2, "end"), ("distinct", 1, "page_limit")])
def test_seventeen_of_twenty_needs_proof_of_end(paging_site, tmp_path, case, limit, reason):
    result = run_listing(paging_site, tmp_path, "load_more", case, 20, max_pages=limit)
    report = result.verification["products"]
    assert report.requested_count == 20 and report.request_satisfied is False
    assert report.inspected == 18 and report.unique_records == report.returned == 17
    assert report.stop_reason == reason
    assert report.source_exhausted == (case == "short")


def test_scroll_rechecks_replaced_embeds_at_every_batch(paging_site, tmp_path):
    control = run_listing(paging_site, tmp_path, "scroll", "overlap", 3)
    isolated = run_listing(paging_site, tmp_path, "scroll", "widget", 3)
    assert isolated.outputs == control.outputs
    assert isolated.verification["products"].request_satisfied
    with pytest.raises(WorkflowExecutionError) as failed:
        run_listing(paging_site, tmp_path, "scroll", "late_frame", 2)
    report = failed.value.verification["products"]
    assert report.frames[-1].action == "blocked"
    assert report.returned == 0 and report.request_satisfied is None
    assert not paging_site.hits["forbidden"]


def test_recheck_blank_widget_before_accepting_count(paging_site, tmp_path):
    with pytest.raises(WorkflowExecutionError) as caught:
        run_listing(paging_site, tmp_path, "scroll", "blank_moves", 1)
    assert caught.value.frames[-1].relationship == "listing"
    assert caught.value.frames[-1].action == "blocked"


@pytest.mark.parametrize("mode", ["scroll", "load_more"])
def test_internal_component_replaces_both_hosts_between_batches(paging_site, tmp_path, mode):
    data = listing(paging_site.base, mode)
    step = data["steps"][-1]
    path = "shop-board >>> item-panel >>> "
    step["selector"] = path + "#results"
    step["paging"]["end_selector"] = path + ".end"
    if mode == "load_more":
        step["paging"]["next_selector"] = path + "button.more"
    loaded = write_contract(tmp_path / "component.yaml", data)
    result = asyncio.run(
        replay_workflow(loaded, ["case=component", "count=5"], tmp_path / "traces")
    )
    assert result.outputs == {
        "products": expected(paging_site.base),
        "collection": dict(pages_read=3, complete=True, stop_reason="end"),
    }
