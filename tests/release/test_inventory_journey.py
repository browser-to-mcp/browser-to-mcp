"""Regression for #106 using real jobs, approval gates and published MCP calls."""

import asyncio
import csv
import json
import subprocess
import sys
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest
from inventory_site import NAME, NAMES, A, B, C, expected, proposal, serve, task
from test_release_journey import call, client, until

from browser_to_mcp.evaluation.service import _exact
from browser_to_mcp.interface.service import Interface
from browser_to_mcp.library.store import LibraryError
from browser_to_mcp.tracing import WorkflowTrace


def plan(base):
    cases = []
    for case, inputs, covers in [
        ("A", A, ["demonstration", "multiple_pages"]),
        ("B", B, ["changed_inputs", "combined_filters"]),
        ("C", C, ["zero_results"]),
    ]:
        cases.append(
            dict(
                id=case.lower(),
                inputs=inputs,
                covers=covers,
                expected=dict(outcome="outputs", outputs=expected(base, case)),
            )
        )
    cases.extend(
        [
            dict(
                id="invalid",
                inputs={},
                covers=["invalid_input"],
                expected=dict(outcome="error", category="input", path="inputs"),
            ),
            dict(
                id="broken",
                inputs=B,
                covers=["changed_page"],
                expected=dict(
                    outcome="error", category="assertion", path="outputs.listing.0.rating"
                ),
            ),
        ]
    )
    return dict(
        name="Inventory checks",
        requirements_source="Issue 106",
        expectations_source="Invented independent inventory, prices and totals",
        mode="controlled",
        timeout_seconds=240,
        cases=cases,
    )


async def build(service, session, base):
    start = monotonic()
    job = await call(
        session,
        "start_task_build_job",
        request_key=str(uuid4()),
        task=task(base),
        generation="client",
        budgets=dict(browser_actions=14, output_bytes=524288),
    )
    key = job["id"]
    job = await until(lambda: service.jobs.read(key), {"waiting_for_input", "failed"})
    assert job["state"] == "waiting_for_input", job
    context = await call(session, "read_task_context", job_id=key)
    assert set(context["context"]["untrusted_page"]) == {"home", "listing", "detail"}
    question = dict(job_id=key, question_id=job["question"]["id"], revision=job["revision"])
    incomplete = proposal()
    del incomplete["inventory"]["detail"]["stock"]
    rejected = await session.call_tool("submit_task_proposal", {**question, "proposal": incomplete})
    assert rejected.isError
    assert rejected.structuredContent["path"] == "proposal.inventory.detail.stock"
    assert rejected.structuredContent["code"] == "invalid_inventory_proposal"
    await call(session, "submit_task_proposal", **question, proposal=proposal())
    await until(lambda: service.jobs.read(key), {"ready_for_review", "failed"})
    job = await call(session, "read_build_job", job_id=key)
    assert job["state"] == "ready_for_review", job
    assert job["usage"]["model_requests"] == 0
    assert job["usage"]["browser_actions"] == 14
    await call(
        session,
        "answer_build_job",
        job_id=key,
        question_id=job["question"]["id"],
        revision=job["revision"],
        value="keep",
    )
    await until(lambda: service.jobs.read(key), {"completed", "failed"})
    print("Build seconds", round(monotonic() - start, 3))
    return service.dispatch("import", {"job_id": key})


async def publish(service, site, base, review):
    tool = review["tool"]["id"]
    version = review["version"]["version"]
    approval = dict(
        tool_id=tool,
        version=version,
        revision=review["tool"]["revision"],
        candidate_sha256=review["version"]["sha"],
        approve=True,
    )
    with pytest.raises(LibraryError, match="passing evidence"):
        service.dispatch("publish", approval)
    site.scenarios = ["normal", "normal", "normal", "broken"]
    op = service.dispatch(
        "evaluate",
        dict(
            tool_id=tool,
            version=version,
            suite=plan(base),
            approved_plan=True,
            request_key=str(uuid4()),
        ),
    )
    result = await until(lambda: service.operation(op["operation_id"]), {"completed", "failed"})
    assert result["state"] == "completed", result
    report = result["result"]["report"]
    assert report["eligible"], (report["blockers"], report["observations"])
    assert not site.scenarios
    site.mode = "normal"
    approval["revision"] = service.library.review(tool, version)["tool"]["revision"]
    with pytest.raises(LibraryError):
        service.dispatch("publish", {**approval, "approve": False})
    service.dispatch("publish", approval)


async def verify(session, site, base, review):
    tools = (await session.list_tools()).tools
    assert [tool.name for tool in tools] == [NAME, "run_saved_task"]
    assert tools[0].inputSchema["properties"]["categories"]["items"]["enum"] == NAMES
    assert set(tools[0].inputSchema["required"]) == set(A)
    first = None
    for case, inputs in [("A", A), ("B", B), ("C", C), ("A", A)]:
        before = len(site.requests)
        result = await session.call_tool(NAME, inputs)
        assert not result.isError, result
        payload = result.structuredContent
        outputs = payload["outputs"]
        assert _exact(outputs, expected(base, case))
        trace = WorkflowTrace.model_validate_json(Path(payload["trace_path"]).read_bytes())
        assert trace.status == "completed"
        assert trace.metadata.publication == result.meta["publication"]
        assert trace.metadata.publication["tool_id"] == review["tool"]["id"]
        assert trace.metadata.publication["version"] == review["version"]["version"]
        assert trace.metadata.publication["candidate_sha256"] == review["version"]["sha"]
        assert trace.outputs == outputs
        pages = trace.actions[-1].pages
        assert all(p.parent_index is not None for p in pages)
        assert sum(p.outcome == "detail" for p in pages) == len(outputs["result"])
        count = len(site.requests) - before
        assert count == 1 + len(pages) == {"A": 75, "B": 13, "C": 63}[case]
        print(case, payload["duration_seconds"], count)
        if case == "A":
            if first is None:
                first = outputs
            else:
                assert outputs == first
    before = list(site.requests)
    for override in [
        {"categories": []},
        {"categories": ["Missing"]},
        {"categories": ["Travel"] * 2},
        {"categories": "Travel"},
        {"max_price": -1},
        {"max_price": 0.001},
        {"min_rating": 6},
        {"min_stock": True},
        {"min_stock": "10"},
        {"unexpected": 1},
        None,
    ]:
        result = await session.call_tool(NAME, {**A, **override} if override else {})
        assert result.isError and result.structuredContent["category"] == "input", result
        error = result.structuredContent
        assert error["path"].startswith("inputs") and error["message"]
    assert site.requests == before
    assert all(method == "GET" for method, _ in before)
    return first


def test_inventory_journey(tmp_path):
    with serve() as (site, base):
        service = Interface(tmp_path / "ui", tmp_path / "jobs", tmp_path / "library")

        async def exercise():
            assert service.library.list() == []
            async with client("jobs", "--directory", service.jobs.directory, "server") as jobs:
                review = await build(service, jobs, base)
            assert len(site.requests) == 6
            await publish(service, site, base, review)
            async with client(
                "library",
                "--directory",
                service.library.directory,
                "server",
                "--trace-dir",
                tmp_path / "traces",
            ) as session:
                outputs = await verify(session, site, base, review)
                source = tmp_path / "inventory.json"
                source.write_text(json.dumps({"outputs": outputs}))
                report = tmp_path / "report"
                subprocess.run(
                    [sys.executable, "-m", "examples.inventory_report", str(source), str(report)],
                    check=True,
                )
                for file, key in [("books_all", "result"), ("books_filtered", "filtered")]:
                    with (report / f"{file}.csv").open(encoding="utf-8", newline="") as stream:
                        rows = list(csv.DictReader(stream))
                    assert rows == [
                        {k: f"{v:.2f}" if isinstance(v, float) else str(v) for k, v in row.items()}
                        for row in expected(base, "A")[key]
                    ]
                metrics = json.loads((report / "category_summary.json").read_text())
                assert metrics == {k: outputs[k] for k in ("summary", "total", "collection")}

        try:
            asyncio.run(exercise())
        finally:
            service.close()
