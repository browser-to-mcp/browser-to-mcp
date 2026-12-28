"""A saved HTML-only job search keeps its restrictions across fresh MCP servers."""

import asyncio
import json
from contextlib import closing
from uuid import uuid4

from builder_site import serve
from test_managed_mcp import managed, poll
from test_release_journey import call, client, until

from browser_to_mcp.interface.service import Interface

BOARD = """
<link rel="stylesheet" href="/board.css">
<main>
  <article><a class="title" href="/jobs/1">Designer</a></article>
  <article><a class="title" href="/jobs/2">Designer</a></article>
  <article><a class="title" href="/jobs/2">Designer</a></article>
</main>
<script>document.querySelector("article a").textContent = "From script"</script>
"""


def expected(base, first_title="Designer"):
    return [
        {"title": first_title, "job_url": base + "/jobs/1"},
        {"title": "Designer", "job_url": base + "/jobs/2"},
    ]


async def build(session, base, *, static_only, temporary):
    job = await call(
        session,
        "start_task_build_job",
        request_key=str(uuid4()),
        task=dict(
            name="job_search",
            start_url=base + "/jobs",
            description="List job titles and links in page order.",
            allowed_domains=["127.0.0.1"],
            inputs={},
            shape="array",
            unique_by="job_url",
            allow_empty=True,
            fields={
                "title": {"description": "Job title"},
                "job_url": {"description": "Job link", "link_path_prefix": "/jobs/"},
            },
        ),
        retrieve=True,
        static_only=static_only,
        temporary=temporary,
        budgets={"browser_actions": 7},
    )
    key = job["id"]
    waiting = await poll(session, key)
    assert waiting["state"] == "waiting_for_input", waiting
    context = await call(session, "read_task_context", job_id=key)
    await call(
        session,
        "submit_task_proposal",
        job_id=key,
        question_id=context["question_id"],
        revision=context["revision"],
        proposal=dict(
            status="draft",
            area="main",
            record=dict(
                rows="article",
                fields={
                    "title": {"selector": ".title"},
                    "job_url": {"selector": "a", "source": "href", "path_prefix": "/jobs/"},
                },
                empty_selector=".empty",
                duplicates="deduplicate",
                unique_by="job_url",
            ),
        ),
    )
    ready = await poll(session, key)
    assert ready["state"] == ("completed" if temporary else "ready_for_review"), ready
    assert ready["usage"]["model_requests"] == 0
    return ready


def plan(base):
    return dict(
        name="Check the job board",
        requirements_source="First page, one row per job link",
        expectations_source="Two different openings with the same title",
        mode="controlled",
        not_applicable={
            name: "Fixed single-page search"
            for name in ("changed_inputs", "invalid_input", "combined_filters", "multiple_pages")
        },
        cases=[
            dict(
                id="jobs",
                covers=["demonstration"],
                inputs={},
                expected=dict(outcome="outputs", outputs={"result": expected(base)}),
            ),
            dict(
                id="empty",
                covers=["zero_results"],
                inputs={},
                expected=dict(outcome="outputs", outputs={"result": []}),
            ),
            dict(
                id="broken",
                covers=["changed_page"],
                inputs={},
                expected=dict(outcome="error", category="assertion", path="outputs.result.0.title"),
            ),
        ],
    )


async def publish(service, site, base, job_id):
    draft = service.dispatch("import", {"job_id": job_id})
    assert draft["workflow"]["permissions"]["static_only"] is True
    version = dict(tool_id=draft["tool"]["id"], version=draft["version"]["version"])
    site.documents["empty_board"] = '<main><p class="empty">No openings</p></main>'
    site.documents["broken_board"] = (
        '<main><article><a href="/jobs/1">New layout</a></article></main>'
    )
    site.scenarios = ["normal", "empty_board", "broken_board"]
    site.hits.clear()
    op = service.dispatch(
        "evaluate",
        dict(**version, suite=plan(base), approved_plan=True, request_key=str(uuid4())),
    )
    checked = await until(lambda: service.operation(op["operation_id"]), {"completed", "failed"})
    assert checked["state"] == "completed" and checked["result"]["report"]["eligible"], checked
    assert site.hits == ["/jobs"] * 3
    site.mode = "normal"
    review = service.dispatch("review", version)
    publication = dict(**version, candidate_sha256=draft["version"]["sha"])
    service.dispatch(
        "publish", dict(**publication, revision=review["tool"]["revision"], approve=True)
    )
    return publication


def test_saved_job_search_keeps_html_only_across_restart(tmp_path, record_testsuite_property):
    def check_read(stage, site, base, rows, first_title, requests):
        assert rows == expected(base, first_title)
        assert site.hits == requests
        jobs = [(row["title"], row["job_url"].removeprefix(base)) for row in rows]
        record_testsuite_property(stage, json.dumps({"jobs": jobs, "requests": site.hits}))

    async def exercise(service, site, base):
        site.markup = BOARD
        site.styles["/board.css"] = "article { display: block }"
        async with managed(service.jobs) as session:
            # A positive control shows what the same site does when scripts are allowed.
            normal = await build(session, base, static_only=False, temporary=True)
            assert normal["execution"]["result"] == expected(base, "From script")
            assert "/board.css" in site.hits

            site.hits.clear()
            once = await build(session, base, static_only=True, temporary=True)
            # The client proposal is checked on a separate visit after inspection.
            visits = ["/jobs", "/jobs"]
            check_read("one_time", site, base, once["execution"]["result"], "Designer", visits)
            assert not once["artifact"] and not service.library.list()
            assert not list(service.jobs.directory.glob("*.candidate"))

            site.hits.clear()
            saved = await build(session, base, static_only=True, temporary=False)
            check_read("retained", site, base, saved["execution"]["result"], "Designer", visits)
            await call(
                session,
                "answer_build_job",
                job_id=saved["id"],
                question_id=saved["question"]["id"],
                revision=saved["revision"],
                value="keep",
            )
            assert (await poll(session, saved["id"]))["state"] == "completed"

        publication = await publish(service, site, base, saved["id"])
        for stage, title in (("published", "Designer"), ("restarted", "Engineer")):
            site.markup = BOARD.replace("Designer", title, 1)
            site.hits.clear()
            async with client(
                "library",
                "--directory",
                service.library.directory,
                "server",
                "--trace-dir",
                tmp_path / "traces",
            ) as tools:
                assert [tool.name for tool in (await tools.list_tools()).tools] == ["job_search"]
                result = await tools.call_tool("job_search", {})
                assert not result.isError, result
                assert result.meta["publication"] == publication
                rows = result.structuredContent["outputs"]["result"]
            check_read(stage, site, base, rows, title, ["/jobs"])

    with (
        serve() as (site, base),
        closing(
            Interface(tmp_path / "ui", tmp_path / "jobs", tmp_path / "library", start_worker=False)
        ) as service,
    ):
        asyncio.run(exercise(service, site, base))
