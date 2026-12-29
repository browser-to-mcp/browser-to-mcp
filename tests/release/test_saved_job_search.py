"""A saved HTML-only job search keeps its restrictions across fresh MCP servers."""

import asyncio
import json
from contextlib import closing
from uuid import uuid4

from builder_site import serve
from job_board import BOARD, build, expected, keep, plan, prepare_checks
from test_managed_mcp import managed
from test_release_journey import client, until

from browser_to_mcp.interface.service import Interface


async def publish(service, site, base, job_id):
    draft = service.dispatch("import", {"job_id": job_id})
    assert draft["workflow"]["permissions"]["static_only"] is True
    version = dict(tool_id=draft["tool"]["id"], version=draft["version"]["version"])
    prepare_checks(site)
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
            await keep(session, saved)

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
                assert [tool.name for tool in (await tools.list_tools()).tools] == [
                    "job_search",
                    "run_saved_task",
                ]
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
