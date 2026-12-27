"""Run the same managed listing request against different local documents."""

import asyncio

import pytest
from test_managed_mcp import call, managed, poll
from test_planner import cards
from test_retrieval import request, submit

WORKER = "<script>new Worker('/unrelated.js')</script>"
LINKS = (
    '<main id="roles">'
    + "".join(
        f'<article><h2><a href="/role/{i}">{title}</a></h2></article>'
        for i, title in enumerate(("Author", "Author", "Editor", "Designer"))
    )
    + "</main>"
)


@pytest.mark.parametrize("linked", [False, True])
def test_initial_list_before_worker(store, catalog_site, linked):
    site, base = catalog_site
    site.markup = (LINKS if linked else cards()) + WORKER

    async def check():
        async with managed(store) as client:
            payload = request(base, count=3, mode=None)
            if linked:
                job_id = await submit(client, payload)
            else:
                job_id = (await call(client, "start_task_build_job", **payload))["id"]
            job = await poll(client, job_id)
            assert job["state"] == "completed", job.get("error")
            assert job["report"]["strategy"]["initial_html"]
            assert job["execution"]["result"] == [
                {"title": title} for title in ("Author", "Editor", "Designer")
            ]
            assert job["execution"]["verification"]["request_satisfied"]
            assert not job["artifact"]
        assert site.hits == ["/roles"] * (2 if linked else 1)
        assert not store.directory.exists()

    asyncio.run(check())


@pytest.mark.parametrize("change", ["reordered", "incomplete", "challenge"])
def test_initial_page_is_checked_again_on_resume(store, catalog_site, change):
    site, base = catalog_site
    site.markup = LINKS + WORKER

    async def check():
        async with managed(store) as client:
            payload = request(base, count=2, mode=None)
            job_id = (await call(client, "start_task_build_job", **payload))["id"]
            assert (await poll(client, job_id))["state"] == "waiting_for_input"
            current = await call(client, "read_task_context", job_id=job_id)
            assert current["context"]["strategy"]["initial_html"]
            if change == "reordered":
                site.markup = (
                    LINKS.replace("Editor", "TEMP")
                    .replace("Designer", "Editor")
                    .replace("TEMP", "Designer")
                    + WORKER
                )
            if change == "challenge":
                site.markup = (
                    "<title>Security check</title><h1>Verify you are human</h1>" + LINKS + WORKER
                )
            rows = "article:first-child" if change == "incomplete" else "article"
            plan = dict(
                status="draft",
                area="#roles",
                record=dict(
                    rows=rows,
                    fields={"title": {"selector": "h2"}},
                    unique_by="title",
                    duplicates="deduplicate",
                ),
            )
            await call(
                client,
                "submit_task_proposal",
                job_id=job_id,
                proposal=plan,
                question_id=current["question_id"],
                revision=current["revision"],
            )
            result = await poll(client, job_id)
            assert result["state"] == "failed"
            assert (
                result["error"]["code"]
                == {
                    "reordered": "page_listing_response",
                    "incomplete": "listing_incomplete",
                    "challenge": "task_challenge",
                }[change]
            )
            assert not result["artifact"] and not result["execution"].get("result")
        assert site.hits == ["/roles", "/roles"]
        assert not store.directory.exists()

    asyncio.run(check())


def test_changed_titles_and_explicit_html_only_are_distinct(store, catalog_site):
    site, base = catalog_site
    site.markup = (
        LINKS
        + """<script>
        document.querySelector("article a").textContent = "Updated";
    </script>"""
    )

    async def check():
        async with managed(store) as client:
            for static in (False, True):
                payload = request(base, count=2, mode=None, static_only=static)
                job = await poll(client, await submit(client, payload))
                titles = [v["title"] for v in job["execution"]["result"]]
                assert titles == (["Author", "Editor"] if static else ["Updated", "Author"])
                assert not job["report"]["strategy"].get("initial_html")

    asyncio.run(check())


@pytest.mark.parametrize("reason", ["limited", "write"])
def test_no_retry_after_access_failure(store, catalog_site, reason):
    site, base = catalog_site
    site.mode = reason
    site.markup = LINKS + "<script>fetch('/apply', {method: 'POST'})</script>"

    async def check():
        async with managed(store) as client:
            job = await call(client, "start_task_build_job", **request(base, count=2, mode=None))
            result = await poll(client, job["id"])
            assert result["state"] == "failed"
            code = "page_http_error" if reason == "limited" else "page_write_request"
            assert result["error"]["code"] == code
            assert not result.get("artifact") and not result.get("recovery")
        assert site.hits == ["/roles"]
        assert not store.directory.exists()

    asyncio.run(check())


def test_initial_check_shares_budget_and_cleans_up_on_cancel(store, catalog_site, tmp_path):
    site, base = catalog_site
    site.markup = LINKS + WORKER

    async def check():
        async with managed(store) as client:
            payload = request(base, count=3, mode=None, actions=2)
            job = await call(client, "start_task_build_job", **payload)
            failed = await poll(client, job["id"])
            assert failed["error"]["code"] == "budget_browser_actions"
            assert failed["usage"]["browser_actions"] == 2
            assert site.hits == ["/roles"]
            payload = request(base, count=3, mode=None)
            job = await call(client, "start_task_build_job", **payload)
            assert (await poll(client, job["id"]))["state"] == "waiting_for_input"
            await call(client, "cancel_build_job", job_id=job["id"])
            assert (await poll(client, job["id"]))["state"] == "cancelled"
        assert site.hits == ["/roles"] * 2
        assert not list(tmp_path.glob("browser-to-mcp-preview-*"))
        assert not store.directory.exists()

    asyncio.run(check())


def test_uncertain_initial_evidence_never_selects_html():
    from browser_to_mcp.planner.initial import initial_titles

    assert not initial_titles(cards(), 4)
    for html in (
        cards(conflict=True),
        LINKS.replace("Editor", ""),
        LINKS.replace("Designer", "Loading..."),
        LINKS.replace("<main ", '<main aria-busy="true" '),
        LINKS + "<iframe src='/other'></iframe>",
        LINKS + "<input type=password>",
        LINKS + "<script>setTimeout(refresh, 100)</script>",
        LINKS + "<script src='/app.js'></script>",
        LINKS + "<script>refresh()</script>",
        LINKS + "<footer><script>refresh()</script></footer>",
        LINKS + "<article>No title</article>",
        LINKS + "<img onerror='refresh()'>",
        LINKS + "<div>",
    ):
        assert not initial_titles(html, 0)
