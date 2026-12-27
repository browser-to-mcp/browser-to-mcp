"""Run the same managed listing request against different local documents."""

import asyncio

import pytest
from builder_site import serve
from test_managed_mcp import call, managed, poll
from test_planner import cards
from test_retrieval import request, submit

from browser_to_mcp.planner.initial import InitialList, initial_titles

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


def linked_posts(layout="list"):
    items = []
    for i, title in enumerate(
        ("Senior Engineer", "Technical Writer", "Senior Engineer", "Art Director")
    ):
        slug = title.lower().replace(" ", "-")
        link = f'<a href="/openings/{slug}/{i}">{title}</a>'
        if layout == "headings":
            items.append(f'<section><h2 class="role">{link}</h2></section>')
        else:
            items.append(f"<li>{link}<time>Monday</time></li>")
    rows = "".join(items)
    if layout == "list":
        rows = f'<ul class="cards">{rows}</ul>'
    elif layout == "nested":
        rows = f"<ul>{rows}</ul>"
    return f'<main id="roles" data-region="open">{rows}</main><script src="/app.js"></script>'


@pytest.mark.parametrize("style", ["linked", "imported", "inline"])
def test_initial_list_respects_hidden_rows(store, catalog_site, style):
    site, base = catalog_site
    css = ".archived { display: none }"
    head = '<link rel="stylesheet" href="/jobs.css">'
    site.styles["/jobs.css"] = css
    if style == "imported":
        site.styles["/jobs.css"] = '@import "/layout.css";'
        site.styles["/layout.css"] = css
    if style == "inline":
        head = f"<style>{css}</style>"
    site.markup = head + linked_posts().replace(
        '<li><a href="/openings/technical-writer',
        '<li class="archived"><a href="/openings/technical-writer',
    )

    async def check():
        async with managed(store) as client:
            payload = request(base, mode=None, actions=5)
            del payload["count"]
            job = await call(client, "start_task_build_job", **payload)
            done = await poll(client, job["id"])
            assert done["state"] == "completed", done.get("error")
            assert done["report"]["strategy"]["initial_html"]
            assert done["execution"]["result"] == [
                {"title": "Senior Engineer"},
                {"title": "Art Director"},
            ]
            assert done["execution"]["verification"]["inspected"] == 3
            assert "Technical Writer" not in str(done["preview"])
        assert site.hits == ["/roles"] + ([] if style == "inline" else list(site.styles))
        assert not store.directory.exists()

    asyncio.run(check())


@pytest.mark.parametrize(
    "source", ["/missing.css", "/optional.js", "https://outside.test/jobs.css", "/denied.css"]
)
def test_unavailable_styles_never_verify_titles(store, catalog_site, source):
    site, base = catalog_site
    site.markup = f'<link rel="stylesheet" href="{source}">' + linked_posts()
    if source == "/denied.css":
        site.csp = "style-src 'none'"
        site.styles[source] = "li {display:none}"

    async def check():
        async with managed(store) as client:
            payload = request(base, mode=None, count=2)
            job = await call(client, "start_task_build_job", **payload)
            done = await poll(client, job["id"])
            assert done["state"] == "failed"
            assert done["error"]["code"] == "page_listing_styles"
            assert not done.get("preview") and not done.get("execution", {}).get("result")
        fetched = source in ("/missing.css", "/optional.js")
        assert site.hits == (["/roles", source] if fetched else ["/roles"])
        assert not store.directory.exists()

    asyncio.run(check())


def test_visibility_changes_between_preview_and_execution_are_not_verified():
    # Switching which duplicate is hidden leaves the exact same title text.
    initial = InitialList("", 0, None, 3, _titles=["Author", "Author", "Editor"])
    rows = [{"title": "Author"}, {"title": "Editor"}]
    assert initial.matches(rows, [0])
    assert not initial.matches(rows, [1])
    assert not initial.matches(rows[::-1], [0])


def test_reviewed_stylesheet_can_hide_rows_but_cannot_load_scripts(store, catalog_site):
    site, base = catalog_site
    with serve() as (other, origin):
        cdn = origin.replace("127.0.0.1", "localhost")
        other.styles["/jobs.css"] = "li:nth-child(2) {visibility: hidden}"
        site.markup = f'<link rel="stylesheet" href="{cdn}/jobs.css">' + linked_posts().replace(
            "/app.js", cdn + "/app.js"
        )

        async def check():
            async with managed(store) as client:
                payload = request(base, mode=None, count=3)
                job = await call(client, "start_task_build_job", **payload)
                denied = await poll(client, job["id"])
                assert denied["error"]["code"] == "page_listing_styles"
                assert other.hits == []

                payload = request(base, mode=None, count=3)
                payload["task"]["resource_hosts"] = [
                    {"host": "localhost", "resource_type": "stylesheet"}
                ]
                job = await call(client, "start_task_build_job", **payload)
                done = await poll(client, job["id"])
                assert done["report"]["strategy"]["initial_html"]
                assert done["execution"]["status"] == "partial"
                assert done["execution"]["result"] == [
                    {"title": "Senior Engineer"},
                    {"title": "Art Director"},
                ]
                assert not done["execution"]["verification"]["request_satisfied"]
            assert other.hits == ["/jobs.css"]
            assert site.hits == ["/roles", "/roles"]
            assert not store.directory.exists()

        asyncio.run(check())


@pytest.mark.parametrize("hide", [True, False])
def test_empty_list_beside_linked_headings_needs_visible_evidence(store, catalog_site, hide):
    site, base = catalog_site
    site.markup = '<ul></ul><link rel="stylesheet" href="/jobs.css">' + linked_posts("headings")
    site.styles["/jobs.css"] = "h2 {display: none}" if hide else "h2 {display: block}"

    async def check():
        async with managed(store) as client:
            payload = request(base, mode=None, count=2)
            job = await call(client, "start_task_build_job", **payload)
            done = await poll(client, job["id"])
            if hide:
                assert done["state"] == "failed"
                assert not done.get("execution", {}).get("result")
            else:
                assert done["execution"]["result"] == [
                    {"title": "Senior Engineer"},
                    {"title": "Technical Writer"},
                ]
        assert site.hits == ["/roles", "/jobs.css"]

    asyncio.run(check())


def test_html_only_still_blocks_stylesheets(store, catalog_site):
    site, base = catalog_site
    site.markup = '<link rel="stylesheet" href="/jobs.css">' + LINKS
    site.styles["/jobs.css"] = "article {display:none}"

    async def check():
        async with managed(store) as client:
            payload = request(base, mode=None, count=2, static_only=True)
            job = await call(client, "start_task_build_job", **payload)
            assert (await poll(client, job["id"]))["state"] == "waiting_for_input"
            await call(client, "cancel_build_job", job_id=job["id"])
        assert site.hits == ["/roles"]

    asyncio.run(check())


@pytest.mark.parametrize("layout", ["list", "nested", "headings"])
def test_linked_list_before_unrelated_scripts(store, catalog_site, layout):
    site, base = catalog_site
    site.markup = (
        "<header><p>Welcome</header>"
        + linked_posts(layout)
        + """<script>
        document.querySelector('.notice').textContent = "Updated";
        document.querySelector('[data-widget="banner"]').innerHTML = "Welcome";
        document.body.appendChild(document.createElement("aside"));
        new Worker('/unrelated.js');
        </script>"""
    )

    async def check():
        async with managed(store) as client:
            payload = request(base, mode=None, actions=5)
            del payload["count"]
            job = await call(client, "start_task_build_job", **payload)
            done = await poll(client, job["id"])
            assert done["state"] == "completed", done.get("error")
            assert done["report"]["strategy"]["initial_html"]
            assert done["usage"]["model_requests"] == 0
            execution = done["execution"]
            assert execution["verification"]["inspected"] == 4
            assert execution["stop_reason"] == "first_page"
            assert execution["result"] == [
                {"title": "Senior Engineer"},
                {"title": "Technical Writer"},
                {"title": "Art Director"},
            ]
            assert not done["artifact"]
        assert site.hits == ["/roles"]
        assert not store.directory.exists()

    asyncio.run(check())


def test_linked_list_requires_one_unambiguous_column_with_all_rows():
    page = linked_posts()
    assert initial_titles(page, 3)
    assert not initial_titles(page, 4)
    for html in (
        page.replace("technical-writer", "other-role"),
        page.replace("/senior-engineer/2", "/senior-engineer/0"),
        page.replace('href="/openings', 'href="https://elsewhere.test/openings'),
        page.replace("</ul>", "<li>Still loading</li></ul>"),
        page.replace("<time>Monday</time>", ""),
        page.replace("<li>", "<li><script>refresh()</script>"),
        page.replace("<li>", '<li><script src="/refresh.js"></script>'),
        page + """<footer><script>document.querySelector('ul').remove()</script></footer>""",
        page + linked_posts("headings"),
    ):
        assert not initial_titles(html, 0)


@pytest.mark.parametrize(
    "target",
    [
        "document.body",
        "document.getElementById('roles')",
        "document.querySelector('.cards a')",
        """document.querySelector('[data-region="open"]')""",
        "document.querySelector(selector)",
    ],
)
def test_list_replacement_needs_the_running_page(target):
    script = f"<script>setTimeout(() => {target}.textContent = 'Updated', 100)</script>"
    assert not initial_titles(linked_posts() + script, 0)


def test_delayed_title_change_takes_priority_over_matching_links(store, catalog_site):
    site, base = catalog_site
    page = linked_posts("headings").replace("section", "article").split("<script")[0]
    site.markup = (
        page
        + """<script>
        setTimeout(() => document.querySelector('.role a').textContent = "Updated", 100);
    </script>"""
    )

    async def check():
        async with managed(store) as client:
            payload = request(base, count=2, mode=None)
            done = await poll(client, await submit(client, payload))
            assert done["state"] == "completed", done.get("error")
            assert not done["report"]["strategy"].get("initial_html")
            assert done["execution"]["result"] == [
                {"title": "Updated"},
                {"title": "Technical Writer"},
            ]

    asyncio.run(check())
