"""One reviewed tool follows public listings without assuming a product schema."""

import asyncio
import json
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from builder_site import expected, proposal, task
from test_managed_mcp import call, managed, poll

from browser_to_mcp.builder.contracts import check_task, make_candidate
from browser_to_mcp.compiler import compile_workflow
from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.jobs.models import JobError, Retrieval
from browser_to_mcp.jobs.retrieval import prepare_listing
from browser_to_mcp.operations import details
from browser_to_mcp.operations.details import permitted
from browser_to_mcp.replay import WorkflowExecutionError, replay_workflow
from browser_to_mcp.server import create_server

DESCRIPTION = "Design and maintain public parks. " * 210 + "Last sentence."
COMPANIES = list("abcdefghijklmnopqrst")


def job_board(site):
    site.markup = '<main><a target="_blank" download href="/companies/x/jobs/2">PDF</a>'
    for key in [*COMPANIES, "a"]:
        site.markup += (
            f'<article><a target="_blank" href="/companies/{key}/jobs/1">Designer</a></article>'
        )
    site.markup += '</main><script>document.body.innerHTML = ""</script>'
    for company in COMPANIES:
        site.documents[f"/companies/{company}/jobs/1"] = (
            f'<section id="role"><h2></h2><p>{company} {DESCRIPTION}</p></section>'
            '<section id="interview">Separate interview</section>'
            f'<a href="/apply/{company}">Apply</a><script>fetch("/never")</script>'
        )
    site.documents["/companies/a/jobs/1"] += '<b class="pay">$50/hr</b>'


def test_repeatable_paged_tool(catalog_site, tmp_path):
    site, base = catalog_site
    for slug in ("blue", "green", "red"):
        site.documents[f"/products/{slug}"] = f"<dl><dd>{slug} paper</dd></dl>"
    loaded = product_workflow(base)
    server = create_server([loaded], trace_dir=tmp_path)
    for query, indexes in [("notebook", (0, 1, 2)), ("red", (2,))]:
        site.hits.clear()
        result = asyncio.run(server.call_tool("collect_products", {"query": query}))
        assert not result.isError, result
        rows = expected(base, indexes)
        for row in rows:
            row["material"] = row["product_url"].split("/")[-1] + " paper"
        assert result.structuredContent["outputs"]["result"] == rows
        assert [p for p in site.hits if p.startswith("/products/")] == [
            row["product_url"].removeprefix(base) for row in rows
        ]


def product_workflow(base, *, visits=3):
    request, plan = task(base), proposal()
    scope = dict(link="product_url", path="/products/*", max_visits=visits)
    request["fields"]["material"] = {"description": "Material"}
    request["details"] = dict(scope, fields=["material"])
    plan["record"]["details"] = dict(scope, fields={"material": {"selector": "dd"}})
    return make_candidate(check_task(request)[0], json.dumps(plan))[0]


def jobs(base):
    scope = dict(link="url", path="/companies/*/jobs/*", max_visits=20)
    request = dict(
        name="jobs",
        start_url=base + "/jobs",
        description="Get the open roles with descriptions, pay and application URLs.",
        allowed_domains=[urlsplit(base).hostname],
        inputs={},
        shape="array",
        unique_by="url",
        fields={
            "title": {"description": "Job title"},
            "url": {"description": "Job URL", "link_path_prefix": "/companies/"},
            "description": {"description": "Full role description"},
            "pay": {"description": "Pay if listed", "nullable": True},
            "apply": {"description": "Application link", "link_path_prefix": "/apply/"},
        },
        details=dict(scope, fields=["description", "pay", "apply"]),
    )
    plan = dict(
        status="draft",
        area="main",
        record=dict(
            rows="article",
            fields={
                "title": {"selector": "a"},
                "url": {"selector": "a", "source": "href", "path_prefix": "/companies/"},
            },
            unique_by="url",
            duplicates="deduplicate",
            details=dict(
                scope,
                fields={
                    "description": {"selector": "#role"},
                    "pay": {"selector": ".pay"},
                    "apply": {"selector": "a", "source": "href", "path_prefix": "/apply/"},
                },
            ),
        ),
    )
    return request, plan


@pytest.mark.parametrize("mode", ["draft", "disposable", "reusable"])
def test_managed_job_descriptions(store, catalog_site, tmp_path, mode):
    site, base = catalog_site
    job_board(site)
    request, plan = jobs(base)
    if mode == "draft":
        site.markup = site.markup.replace('document.body.innerHTML = ""', 'document.cookie="a=b"')
        site.markup = '<base href="/companies/">' + site.markup.replace(
            'href="/companies/', 'href="'
        )
    temporary = mode == "disposable"
    count = 1 if temporary else None
    selected = COMPANIES[:count]
    actions = 8 if mode == "draft" else 8 + len(selected)

    async def check():
        async with managed(store) as client:
            start = await call(
                client,
                "start_task_build_job",
                task=request,
                request_key=str(uuid4()),
                retrieve=mode != "draft",
                static_only=mode != "draft",
                temporary=temporary,
                count=count,
                budgets={"browser_actions": actions, "output_bytes": 524288},
            )
            job_id = start["id"]
            waiting = await poll(client, job_id)
            assert waiting["state"] == "waiting_for_input", waiting
            ctx = await call(client, "read_task_context", job_id=job_id)
            assert "Design and maintain" in json.dumps(ctx["context"]["untrusted_page"]["detail"])
            site.hits.clear()
            await call(
                client,
                "submit_task_proposal",
                job_id=job_id,
                proposal=plan,
                question_id=ctx["question_id"],
                revision=ctx["revision"],
            )
            done = await poll(client, job_id)
            assert done["state"] == ("completed" if temporary else "ready_for_review"), done
            assert done["usage"]["browser_actions"] == actions
            if mode == "draft":
                assert site.hits == ["/jobs", "/companies/a/jobs/1"]
                assert "Cookie" not in site.headers_seen[-1]
                assert "execution" not in done
                return
            assert done["preview"] == {"partial": True, "returned": len(COMPANIES)}
            assert done["execution"]["verification"]["request_satisfied"] is True
            assert done["execution"]["result"] == [
                dict(
                    title="Designer",
                    description=f"{k} {DESCRIPTION}",
                    url=f"{base}/companies/{k}/jobs/1",
                    apply=f"{base}/apply/{k}",
                    pay="$50/hr" if k == "a" else None,
                )
                for k in selected
            ]
            assert site.hits == ["/jobs", *(f"/companies/{k}/jobs/1" for k in selected)]
            if not temporary:
                loaded, _ = check_candidate(store.read_artifact(job_id, "draft").decode())
                server = create_server([loaded], trace_dir=tmp_path)
                site.hits.clear()
                result = await server.call_tool("jobs", {})
                assert not result.isError, result
                assert result.structuredContent["outputs"]["result"] == done["execution"]["result"]
                assert len(site.hits) == 21
        assert not list(tmp_path.glob("browser-to-mcp-preview-*"))

    asyncio.run(check())


@pytest.mark.parametrize(
    "change",
    [
        {"max_visits": 21},
        {"link": "apply"},
        {"path": "/companies/*"},
        {"path": "/*"},
        {"path": "/companies/../jobs/*"},
        {"fields": {"pay": {"selector": "b"}}},
    ],
)
def test_proposal_cannot_change_scope(change):
    request, plan = jobs("https://example.org")
    plan["record"]["details"].update(change)
    with pytest.raises(JobError) as error:
        make_candidate(check_task(request)[0], json.dumps(plan))
    assert error.value.code == "invalid_proposal"


def test_unrequested_details_are_refused():
    request, plan = jobs("https://example.org")
    del request["details"], request["fields"]["pay"]["nullable"]
    with pytest.raises(JobError) as error:
        make_candidate(check_task(request)[0], json.dumps(plan))
    assert error.value.code == "invalid_proposal"


def test_detail_link_scope():
    rule = check_task(jobs("https://example.org")[0])[0].details
    start = "https://example.org/jobs"
    url = "https://example.org/companies/a/jobs/1"
    assert permitted(start, url, rule)
    for bad in (
        url + "/apply",
        url + "#ref",
        url + "?page=2",
        url.replace("/1", "/apply"),
        url.replace("/a/", "/%2e%2e/"),
        url.replace(".org", ".org:8080"),
        url.replace("https:", "http:"),
        url.replace("example", "other"),
    ):
        assert not permitted(start, bad, rule)


def test_limit_refuses_before_visiting_details(catalog_site):
    site, base = catalog_site
    with pytest.raises(WorkflowExecutionError, match="visit limit"):
        asyncio.run(replay_workflow(product_workflow(base, visits=1), ["query=notebook"]))
    assert not any(path.startswith("/products/") for path in site.hits)


def test_detail_limit_applies_to_requested_count_and_tool_schema():
    request, plan = jobs("https://example.org")
    request["paging_mode"] = "scroll"
    plan["paging"] = {"end_selector": "#end"}
    with pytest.raises(JobError) as error:
        prepare_listing(request, "client", Retrieval(count=21))
    assert error.value.code == "detail_limit"
    loaded, _ = make_candidate(check_task(request)[0], json.dumps(plan))
    assert compile_workflow(loaded).input_schema["properties"]["count"]["maximum"] == 20


def test_invalid_later_link_blocks_all_detail_visits(catalog_site):
    site, base = catalog_site
    job_board(site)
    site.markup = site.markup.replace("/companies/b/jobs/1", "/companies/b/jobs/apply")
    request, plan = jobs(base)
    loaded, _ = make_candidate(check_task(request)[0], json.dumps(plan), static_only=True)
    with pytest.raises(WorkflowExecutionError, match="Unapproved detail link"):
        asyncio.run(replay_workflow(loaded, []))
    assert site.hits == ["/jobs"]


@pytest.mark.parametrize("mode", ["redirect", "login", "limited", "broken", "huge", "download"])
def test_failed_detail_never_returns_partial_rows(catalog_site, mode):
    site, base = catalog_site
    site.scenarios = ["normal", mode]
    if mode == "huge":
        site.documents[mode] = "<dd>" + "x" * 32769 + "</dd>"
    with pytest.raises(WorkflowExecutionError) as failed:
        asyncio.run(replay_workflow(product_workflow(base), ["query=red"]))
    assert failed.value.verification["result"].returned == 0
    assert site.hits == ["/books/?q=red", "/products/red"]


def test_second_detail_error_identifies_the_row_and_stops(catalog_site):
    site, base = catalog_site
    site.documents["/products/blue"] = "<dd>Paper</dd>"
    site.documents["/products/green"] = "<dd>Paper</dd><dd>Fabric</dd>"
    with pytest.raises(WorkflowExecutionError) as failed:
        asyncio.run(replay_workflow(product_workflow(base), ["query=notebook"]))
    assert failed.value.path == "outputs.result.1.material"
    assert failed.value.verification["result"].returned == 0
    visits = [p for p in failed.value.actions[-1].pages if p.row_index is not None]
    assert [(p.row_index, p.outcome) for p in visits] == [(0, "detail"), (1, "failed")]
    assert "/products/red" not in site.hits


def test_cancel_closes_detail_context(catalog_site, monkeypatch):
    site, base = catalog_site
    site.documents["/products/blue"] = "<dd>Paper</dd>"
    entered = asyncio.Event()
    contexts = []

    async def wait_for_cancel(page, *args, **kwargs):
        contexts.append(page.context)
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(details, "extract_record_snapshot", wait_for_cancel)

    async def run():
        pending = asyncio.create_task(replay_workflow(product_workflow(base), ["query=notebook"]))
        await asyncio.wait_for(entered.wait(), 10)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert not contexts[0].pages
        assert "/products/green" not in site.hits

    asyncio.run(run())
