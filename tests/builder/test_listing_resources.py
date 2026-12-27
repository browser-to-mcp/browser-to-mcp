"""Real browser listing reads with a separate, observable local asset origin."""

import asyncio
import json
from hashlib import sha256
from uuid import uuid4

import pytest
from builder_site import serve
from playwright.async_api import Route

from browser_to_mcp.builder.contracts import check_task
from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.jobs.models import Budgets, JobError, Retrieval
from browser_to_mcp.jobs.store import JobStore
from browser_to_mcp.jobs.worker import execute_phase
from browser_to_mcp.replay import replay_workflow

TITLES = [f"Role {i}" for i in range(1, 21)]
CARDS = "".join(f"<article>{title}</article>" for title in TITLES)


def script(url):
    return {
        "host": "localhost",
        "resource_type": "script",
        "script_url_sha256": sha256(url.encode()).hexdigest(),
    }


SCRIPT = script("https://assets.example/site.js")
STYLE = {"host": "localhost", "resource_type": "stylesheet"}
PLAN = {
    "status": "draft",
    "area": "#roles",
    "bindings": {},
    "record": {"rows": "article", "fields": {"title": {"selector": ":scope"}}},
}


def request(base, grants=()):
    return dict(
        name="expert_roles",
        description="Read titles in listing order",
        start_url=base + "/openings",
        inputs={},
        allowed_domains=["127.0.0.1"],
        fields={"title": {"description": "Job title"}},
        shape="array",
        max_items=100,
        resource_hosts=list(grants),
    )


def phase(store, job):
    store.claim(job["id"])
    asyncio.run(execute_phase(store, job["id"]))
    return store.read(job["id"])


def start(store, base, *grants):
    return phase(
        store, store.start_task(str(uuid4()), request(base, grants), Budgets(browser_actions=6))
    )


def check_titles(store, job, tmp_path):
    assert job["state"] == "waiting_for_input", job
    ctx = store.read_context(job["id"])
    observed = [
        n["text"] for n in ctx["context"]["untrusted_page"]["nodes"] if n["tag"] == "article"
    ]
    assert observed == TITLES
    store.submit_proposal(job["id"], ctx["question_id"], ctx["revision"], PLAN)
    result = phase(store, job)
    assert result["state"] == "ready_for_review", result
    assert result["usage"]["browser_actions"] == 6
    loaded, _ = check_candidate(store.read_artifact(job["id"], "draft").decode())
    run = asyncio.run(replay_workflow(loaded, [], trace_dir=tmp_path / "traces"))
    assert run.outputs["result"] == [{"title": title} for title in TITLES]
    return loaded.workflow.permissions


def test_ignored_stylesheet_never_reaches_server_and_all_20_titles_replay(
    store, catalog_site, tmp_path
):
    site, base = catalog_site
    with serve() as (outside, origin):
        cdn = origin.replace("127.0.0.1", "localhost")
        site.markup = (
            f'<link rel="stylesheet" href="{cdn}/private.css?color=NEVER-SAVE">' * 2
            + f'<main id="roles">{CARDS}</main>'
        )
        job = start(store, base)
        assert job["blocked_resources"] == [STYLE | {"method": "GET"}]
        assert "NEVER-SAVE" not in json.dumps(job) and "private.css" not in json.dumps(job)
        assert check_titles(store, job, tmp_path).resource_hosts == []
        assert outside.hits == []


def test_script_needs_exact_grant_and_stays_scoped_on_replay(store, catalog_site, tmp_path):
    site, base = catalog_site
    with serve() as (outside, origin):
        cdn = origin.replace("127.0.0.1", "localhost")
        site.markup = (
            f'<link rel="stylesheet" href="{cdn}/never.css">'
            '<main id="roles" class="vacancy-list"></main>'
            f'<script src="{cdn}/populate.js"></script>'
            f'<script src="{cdn}/unreviewed.js"></script>'
            '<script src="https://unrelated.invalid/never.js"></script>'
        )
        outside.script = (
            f"setTimeout(() => document.querySelector('#roles').innerHTML = '{CARDS}', 850)"
        )
        denied = start(store, base)
        assert denied["error"]["code"] == "listing_not_ready"
        approved_script = script(cdn + "/populate.js")
        assert approved_script | {"method": "GET"} in denied["blocked_resources"]
        assert not denied["artifact"] and not outside.hits
        approved = start(store, base, approved_script)
        assert STYLE | {"method": "GET"} in approved["blocked_resources"]
        assert {
            **script("https://unrelated.invalid/never.js"),
            "host": "unrelated.invalid",
            "method": "GET",
        } in approved["blocked_resources"]
        permissions = check_titles(store, approved, tmp_path)
        assert permissions.allowed_domains == ["127.0.0.1"]
        assert [r.model_dump() for r in permissions.resource_hosts] == [approved_script]
        assert outside.hits == ["/populate.js"] * 3
        assert store.read(denied["id"]) == denied


def test_static_retry_never_enables_scripts(tmp_path, catalog_site):
    site, base = catalog_site
    site.markup = '<div class="openings_list"></div><script>document.write("Private")</script>'
    store = JobStore(tmp_path / "temp", temporary=True)
    result = start(store, base)
    assert result["error"]["code"] == "task_missing_data"
    assert (
        "JavaScript" in result["error"]["message"]
        and "temporary=false" not in result["error"]["message"]
    )
    with pytest.raises(JobError, match="temporary|Temporary"):
        start(store, base, SCRIPT)
    assert site.hits == ["/openings"]


def test_unapproved_method_remains_fatal_even_with_a_host_grant(store, catalog_site):
    site, base = catalog_site
    with serve() as (outside, origin):
        cdn = origin.replace("127.0.0.1", "localhost")
        site.markup = (
            f'<main id="roles">{CARDS}</main>'
            f'<script>fetch("{cdn}/never?value=PRIVATE", {{method:"POST"}})</script>'
        )
        grant = {"host": "localhost", "resource_type": "fetch"}
        result = start(store, base, grant)
        assert result["error"]["code"] == "page_write_request", result
        assert result["blocked_resources"] == [grant | {"method": "POST"}]
        assert not result["artifact"] and "PRIVATE" not in json.dumps(result)
        assert not outside.hits


@pytest.mark.parametrize(
    "url,method,empty,complete",
    [
        ("/worker.js", "Worker", False, False),
        ("/shared.js", "SharedWorker", True, False),
        ("https://events.example.invalid/collect", "POST", False, False),
        ("https://events.example.invalid/collect", "POST", True, False),
        ("https://assets.example.invalid/jobs.js", "GET", False, False),
        ("https://static.cloudflareinsights.com/beacon.min.js", "GET", False, True),
    ],
)
def test_denied_listing_requests_preserve_only_verified_rows(
    store, catalog_site, tmp_path, monkeypatch, url, method, empty, complete
):
    site, base = catalog_site
    cards = '<p class="empty">No roles</p>' if empty else CARDS
    if method == "POST":
        script_tag = (
            f'<script>fetch("{url}", {{method:"POST",credentials:"omit"}}).catch(()=>{{}})</script>'
        )
    elif method == "GET":
        script_tag = f'<script src="{url}"></script>'
    else:
        script_tag = f'<script>new {method}("{url}")</script>'
    site.markup = f'<main id="roles">{cards}</main>{script_tag}'
    fetch = Route.fetch
    sent = []

    async def local_only(route, **options):
        sent.append(route.request.url)
        assert route.request.url == base + "/openings"
        return await fetch(route, **options)

    monkeypatch.setattr(Route, "fetch", local_only)
    task = request(base) | {"allow_empty": True}
    budgets = Budgets(browser_actions=8)
    job = phase(store, store.start_task(str(uuid4()), task, budgets, retrieval=Retrieval()))
    assert job["state"] == "waiting_for_input", job
    expected = [method] if not complete and method in {"GET", "POST"} else []
    assert [r["method"] for r in job.get("blocked_resources", [])] == expected
    ctx = store.read_context(job["id"])
    plan = PLAN | {"record": PLAN["record"] | {"empty_selector": ".empty"}}
    store.submit_proposal(job["id"], ctx["question_id"], ctx["revision"], plan)
    result = phase(store, job)
    run = result["execution"]
    if empty:
        assert result["state"] == "failed" and not result["artifact"], result
        assert run["verified_count"] == 0 and "result" not in run
    else:
        assert run["result"] == [{"title": title} for title in TITLES]
        assert run["status"] == ("completed" if complete else "partial")
        assert run["stop_reason"] == ("first_page" if complete else "blocked")
        assert run["verification"]["request_satisfied"] is complete
        assert run["verification"]["source_exhausted"] is None
        loaded, _ = check_candidate(store.read_artifact(job["id"], "draft").decode())
        replay = asyncio.run(replay_workflow(loaded, [], trace_dir=tmp_path / "traces"))
        assert replay.outputs["result"] == run["result"]
        assert replay.verification["result"].request_satisfied is complete
        assert replay.verification["result"].stop_reason == run["stop_reason"]
    assert sent == [base + "/openings"] * (2 if empty else 3)


@pytest.mark.parametrize(
    "change",
    [
        {"script_url_sha256": None},
        {"host": "*.assets.example"},
        {"host": "https://assets.example"},
        {"host": "assets.example:80"},
        {"resource_type": "document"},
        {"method": "POST"},
    ],
)
def test_no_broad_or_navigation_grant(change):
    with pytest.raises(JobError):
        check_task(request("https://127.0.0.1", [SCRIPT | change]))


def test_delayed_rows_wait_for_visible_list_completion(store, catalog_site, tmp_path):
    site, base = catalog_site
    site.markup = (
        '<main id="roles" aria-busy="true"><article>Role 1</article></main>'
        '<script>setTimeout(() => { const area = document.querySelector("#roles");'
        f"area.innerHTML = '{CARDS}'; area.removeAttribute('aria-busy');"
        "}, 800)</script>"
    )
    check_titles(store, start(store, base), tmp_path)


def test_slow_list_gets_one_more_observation_without_navigation(store, catalog_site):
    site, base = catalog_site
    site.markup = (
        '<main id="roles" aria-busy="true">Loading</main>'
        '<script>setTimeout(() => document.querySelector("main").outerHTML = '
        f"'<main id=roles>{CARDS}</main>', 4500)</script>"
    )
    job = phase(store, store.start_task(str(uuid4()), request(base), Budgets(browser_actions=7)))
    assert job["state"] == "waiting_for_input", job
    assert job["recovery"]["reason"] == "loading"
    assert job["usage"]["browser_actions"] == 4 and len(site.hits) == 1
    page = store.read_context(job["id"])["context"]["untrusted_page"]
    assert [n["text"] for n in page["nodes"] if n["tag"] == "article"] == TITLES


def test_reported_partial_list_never_becomes_a_draft(store, catalog_site):
    site, base = catalog_site
    site.markup = '<main id="roles"><article aria-setsize="20">One pending role</article></main>'
    job = phase(
        store,
        store.start_task(
            str(uuid4()), request(base) | {"timeout_seconds": 1}, Budgets(browser_actions=6)
        ),
    )
    assert job["state"] == "waiting_for_input"
    context = store.read_context(job["id"])
    store.submit_proposal(job["id"], context["question_id"], context["revision"], PLAN)
    result = phase(store, job)
    assert result["state"] == "failed" and not result["artifact"] and not result.get("preview")


def test_dry_run_shows_only_the_declared_resource_and_proposal_cannot_add_one(tmp_path, capsys):
    from browser_to_mcp.builder.contracts import make_candidate
    from browser_to_mcp.cli import run

    task, _ = check_task(request("https://127.0.0.1", [SCRIPT]))
    with pytest.raises(JobError):
        make_candidate(task, json.dumps(PLAN | {"resource_hosts": [STYLE]}))
    _, data = make_candidate(task, json.dumps(PLAN))
    path = tmp_path / "draft.yaml"
    path.write_bytes(data)
    assert run(["dry-run", str(path)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["resource_hosts"] == [SCRIPT]
    assert plan["allowed_domains"] == ["127.0.0.1"]


@pytest.mark.parametrize(
    "url,kind,navigation,code",
    [
        ("https://assets.example/site.js", "script", False, "redirect"),
        ("https://child.assets.example/site.js", "script", False, None),
        ("https://assets.example/site.js", "stylesheet", False, None),
        ("https://assets.example/site.js", "document", True, "blocked_navigation"),
        ("https://assets.example/site.js?token=PRIVATE", "script", False, "blocked_request"),
        ("https://assets.example:444/site.js", "script", False, "blocked_request"),
        ("http://assets.example/site.js", "script", False, "blocked_request"),
    ],
)
def test_grant_has_no_subdomains_navigation_custom_port_or_redirects(url, kind, navigation, code):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from browser_to_mcp.browser_policy import BrowserBoundary
    from browser_to_mcp.resources import ResourceHost

    grant = ResourceHost(**(SCRIPT | {"host": "assets.example"}))
    boundary = BrowserBoundary(["page.example"], listing=True, resource_hosts=(grant,))
    boundary.page = SimpleNamespace(main_frame=object(), url="https://page.example/")
    request = SimpleNamespace(
        url=url,
        method="GET",
        frame=boundary.page.main_frame,
        resource_type=kind,
        is_navigation_request=lambda: navigation,
    )
    route = AsyncMock()
    route.request = request
    route.fetch.return_value = SimpleNamespace(
        status=302, headers={"location": "https://other.example/"}, dispose=AsyncMock()
    )
    asyncio.run(boundary._route(route))
    route.abort.assert_awaited_once()
    if code == "redirect":
        route.fetch.assert_awaited_once_with(max_redirects=0, max_retries=0, timeout=30000)
    else:
        route.fetch.assert_not_awaited()
    assert (boundary.failure.code if boundary.failure else None) == code
    assert "PRIVATE" not in str(boundary.blocked_resources)
