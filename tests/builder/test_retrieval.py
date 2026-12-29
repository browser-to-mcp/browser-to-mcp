"""Real managed MCP calls against an invented, delayed, overlapping job feed."""

import asyncio
from uuid import uuid4

import pytest
from builder_site import expected, proposal, serve, task
from test_managed_mcp import call, managed, poll


def listing(mode="scroll", *, second="append"):
    trigger = (
        "window.addEventListener('scroll', more)"
        if mode == "scroll"
        else "document.querySelector('button').onclick = more"
    )
    return f"""
    <style>article {{height: 100px}}</style>
    <main id="roles" aria-busy="true"></main><button type="button">Load more jobs</button>
    <script>
      const list = document.querySelector('main');
      function add(i) {{
        list.insertAdjacentHTML('beforeend', '<article>Role ' + i + '</article>');
      }}
      let batch = 1;
      function more() {{
        batch++;
        if ('{second}' === 'verify') {{
          document.title = 'Security check';
          document.body.insertAdjacentHTML('afterbegin','<h1>Verify you are human</h1>');
          fetch('/apply', {{method: 'POST'}}).catch(() => {{}});
          return;
        }}
        if ('{second}' === 'blocked') {{
          fetch('/apply', {{method: 'POST'}}).catch(() => {{}});
          return;
        }}
        fetch('/batch-' + batch).then(() => {{
          if ('{second}' === 'stall') return;
          for (const i of [17,18,19,20,21]) add(i);
          if ('{second}' === 'end')
            document.body.insertAdjacentHTML('beforeend', '<p id="end">End</p>');
        }});
      }}
      setTimeout(() => {{
        for (let i=1; i<=17; i++) add(i);
        add(8);
        list.removeAttribute('aria-busy');
        {trigger};
      }}, 450);
    </script>"""


def request(base, *, mode="scroll", count=20, actions=9, **options):
    task = dict(
        name="list_roles",
        start_url=base + "/roles",
        description="Find the first 20 distinct job titles in display order.",
        allowed_domains=["127.0.0.1"],
        inputs={},
        fields={"title": {"description": "Job title"}},
        unique_by="title",
        shape="array",
        timeout_seconds=8,
    )
    if mode:
        task["paging_mode"] = mode
    return dict(
        request_key=str(uuid4()),
        task=task,
        budgets={"browser_actions": actions},
        retrieve=True,
        count=count,
        **options,
    )


async def submit(client, payload, *, inspect_paging=False, revise=False):
    initial = await call(client, "start_task_build_job", **payload)
    job_id = initial["id"]
    waiting = await poll(client, job_id)
    assert waiting["state"] == "waiting_for_input", waiting
    ctx = await call(client, "read_task_context", job_id=job_id)
    if inspect_paging:
        hints = ctx["context"]["untrusted_page"]["observation"]["pagination"]
        assert any(hint["mode"] == "load_more" for hint in hints)
    plan = dict(
        status="draft",
        area="#roles",
        record=dict(
            rows="article",
            fields={"title": {"selector": ":scope"}},
            unique_by="title",
            duplicates="deduplicate",
        ),
    )
    mode = ctx["context"]["task"].get("paging_mode")
    if mode:
        plan["paging"] = {"end_selector": "#end"}
        if mode == "load_more":
            plan["paging"]["next_selector"] = "button"
    if revise:
        wrong = {**plan["record"], "fields": {"title": {"selector": ".old"}}}
        await call(
            client,
            "submit_task_proposal",
            job_id=job_id,
            proposal={**plan, "record": wrong},
            question_id=ctx["question_id"],
            revision=ctx["revision"],
        )
        waiting = await poll(client, job_id)
        assert waiting["state"] == "waiting_for_input", waiting
        ctx = await call(client, "read_task_context", job_id=job_id)
        assert ctx["context"]["previous_failure"] == "missing_field"
    await call(
        client,
        "submit_task_proposal",
        job_id=job_id,
        proposal=plan,
        question_id=ctx["question_id"],
        revision=ctx["revision"],
    )
    return job_id


@pytest.mark.parametrize("mode", ["scroll", "load_more"])
def test_disposable_and_retained_share_bounded_execution(store, catalog_site, tmp_path, mode):
    site, base = catalog_site
    site.markup = listing(mode)

    async def check():
        async with managed(store) as client:
            disposable, retained = await asyncio.gather(
                submit(client, request(base, mode=mode, actions=12), revise=mode == "scroll"),
                submit(client, request(base, mode=mode, temporary=False)),
            )
            done, ready = await asyncio.gather(poll(client, disposable), poll(client, retained))
            for job in (done, ready):
                assert job["state"] in {"completed", "ready_for_review"}, job
                assert job["preview"] == {"partial": True, "returned": 17}
                assert job["report"]["verification"]["result"]["inspected"] == 18
                run = job["execution"]
                assert run["result"] == [{"title": f"Role {i}"} for i in range(1, 21)]
                assert run["batches_read"] == 2 and run["stop_reason"] == "requested_count"
                assert run["verification"]["request_satisfied"] is True
                assert run["verification"]["source_exhausted"] is False
                assert run["verification"]["requested_count"] == 20
                assert job["elapsed_seconds"] >= run["verification"]["duration_seconds"] > 0
                if job is done and mode == "scroll":
                    assert job["usage"]["browser_actions"] == 12
                    assert job["recovery"]["outcome"] == "completed"
                    assert job["recovery"]["remaining"]["browser_actions"] == 0
                else:
                    assert job["usage"]["browser_actions"] == 8
                    assert "recovery" not in job
            assert done["temporary"] and not done["artifact"]
            assert ready["state"] == "ready_for_review" and ready["artifact"]
            await call(
                client,
                "answer_build_job",
                job_id=retained,
                value="keep",
                revision=ready["revision"],
                question_id=ready["question"]["id"],
            )
            kept = await poll(client, retained)
            assert kept["state"] == "completed" and "result" not in kept["execution"]
            assert kept["elapsed_seconds"] == ready["elapsed_seconds"]
            assert site.hits.count("/batch-2") == 2 and "/batch-3" not in site.hits
        assert not list(tmp_path.glob("browser-to-mcp-preview-*"))
        assert [p.name for p in store.directory.glob("*.candidate")] == [
            retained + ".draft.candidate"
        ]

    asyncio.run(check())


@pytest.mark.parametrize(
    ("count", "actions", "second", "reason", "size"),
    [
        (None, 9, "append", "first_page", 17),
        (4, 9, "append", "requested_count", 4),
        (25, 9, "end", "end", 21),
        (20, 7, "append", "page_limit", 17),
        (20, 6, "append", "budget_browser_actions", 0),
        (20, 9, "stall", "page_timeout", 0),
        (20, 9, "blocked", "page_write_request", 0),
    ],
)
def test_scope_and_failures(store, catalog_site, tmp_path, count, actions, second, reason, size):
    site, base = catalog_site
    site.markup = listing(second=second)

    async def check():
        async with managed(store) as client:
            payload = request(base, count=count, actions=actions)
            if second == "stall":
                payload["task"]["timeout_seconds"] = 3
            job = await poll(client, await submit(client, payload))
            run = job["execution"]
            assert run["stop_reason"] == reason, job
            assert run["verified_count"] == size
            if size:
                assert run["verification"]["source_exhausted"] == (reason == "end")
                assert run["verification"]["request_satisfied"] == (not count or size == count)
            else:
                assert job["state"] == "failed" and job["preview"]["partial"]
                assert "result" not in run
        assert not store.directory.exists() and not list(tmp_path.glob("browser-to-mcp-preview-*"))
        assert not any(isinstance(hit, tuple) for hit in site.hits)
        assert site.hits.count("/batch-2") == int(second in {"end", "stall"})

    asyncio.run(check())


@pytest.mark.parametrize("cancel", [True, False])
def test_stop_during_second_batch(store, catalog_site, tmp_path, cancel):
    site, base = catalog_site
    site.markup = listing(second="stall")

    async def check():
        async with managed(store) as client:
            job_id = await submit(client, request(base))
            async with asyncio.timeout(15):
                while "/batch-2" not in site.hits:
                    await asyncio.sleep(0.05)
            if cancel:
                await call(client, "cancel_build_job", job_id=job_id)
                job = await poll(client, job_id)
                assert job["state"] == "cancelled"
                assert "result" not in job["execution"]
        assert not list(tmp_path.glob("browser-to-mcp-preview-*"))
        assert not store.directory.exists() and "/batch-3" not in site.hits

    asyncio.run(check())


@pytest.mark.parametrize("static", [True, False])
def test_static_constraint_and_single_page_count(store, catalog_site, static):
    site, base = catalog_site
    site.markup = """<main id="roles"><article>Role 1</article><article>Role 2</article>
    <article>Role 3</article></main>
    <script>document.querySelector("article").textContent="Rendered";</script>"""

    async def check():
        async with managed(store) as client:
            payload = request(base, count=2, mode=None, static_only=static)
            job = await poll(client, await submit(client, payload))
            run = job["execution"]
            assert run["result"] == [
                {"title": "Role 1" if static else "Rendered"},
                {"title": "Role 2"},
            ]
            assert run["verification"]["scope"] == "count"
            assert run["verification"]["source_exhausted"] is False

    asyncio.run(check())


def test_disposable_read_verifies_only_the_requested_nested_list(store, catalog_site):
    site, base = catalog_site

    def section(index):
        rows = "".join(
            f'<li><a class="title" title="Book {i}" href="/products/{index}/{i}">Book {i}</a>'
            f'<b class="price">£{i}</b></li>'
            for i in range(276 if index == 1 else 5)
        )
        target = ' id="catalog"' if index == 1 else ""
        intro = '<p>See our <a href="/guide">guide</a>.</p>' if index == 0 else ""
        return (
            f'<div class="row"><h2>Collection {index}</h2>{intro}<ol{target}>{rows}</ol>'
            f'<a href="/more/{index}">More</a></div>'
        )

    site.markup = "".join(section(i) for i in range(7))

    async def check():
        async with managed(store) as client:
            payload = request(base, mode=None, count=None, actions=7, static_only=True)
            payload["task"] = {**task(base, max_pages=1, max_items=500), "inputs": {}}
            job_id = (await call(client, "start_task_build_job", **payload))["id"]
            waiting = await poll(client, job_id)
            assert waiting["state"] == "waiting_for_input", waiting
            ctx = await call(client, "read_task_context", job_id=job_id)
            plan = proposal(paged=False)
            plan["record"]["rows"] = "li"
            await call(
                client,
                "submit_task_proposal",
                job_id=job_id,
                proposal={**plan, "bindings": {}},
                question_id=ctx["question_id"],
                revision=ctx["revision"],
            )
            done = await poll(client, job_id)
            assert done["state"] == "completed", done["error"]
            assert done["temporary"] and not done["artifact"]
            run = done["execution"]
            assert run["verification"]["stage"] == "execution"
            assert run["verified_count"] == run["verification"]["unique_records"] == 276
            assert run["result"] == [
                dict(title=f"Book {i}", price_text=f"£{i}", product_url=f"{base}/products/1/{i}")
                for i in range(276)
            ]

    asyncio.run(check())


@pytest.mark.parametrize("count", [None, 3])
def test_numbered_listing_reads_only_requested_scope(store, count):
    async def check(base):
        async with managed(store) as client:
            payload = request(base, count=count)
            payload["task"] = {**task(base), "inputs": {}}
            job_id = (await call(client, "start_task_build_job", **payload))["id"]
            waiting = await poll(client, job_id)
            assert waiting["state"] == "waiting_for_input", waiting
            ctx = await call(client, "read_task_context", job_id=job_id)
            await call(
                client,
                "submit_task_proposal",
                job_id=job_id,
                proposal={**proposal(), "bindings": {}},
                question_id=ctx["question_id"],
                revision=ctx["revision"],
            )
            job = await poll(client, job_id)
            run = job["execution"]
            assert run["status"] == "completed", job
            assert run["result"] == expected(base)[: count or 2]
            assert run["batches_read"] == (2 if count else 1)
            assert run["verification"]["scope"] == ("count" if count else "first_page")

    with serve() as (site, base):
        asyncio.run(check(base))
        assert sum("page=2" in hit for hit in site.hits) == int(bool(count))


def test_count_never_changes_a_draft_only_request_into_a_retrieval(store):
    async def check():
        async with managed(store) as client:
            payload = request("https://example.org")
            del payload["retrieve"]
            response = await client.call_tool("start_task_build_job", payload)
            assert response.isError
            assert response.structuredContent["code"] == "invalid_retrieval"
            assert not store.directory.exists()

    asyncio.run(check())


def test_verification_during_execution_keeps_preview_partial(store, catalog_site):
    site, base = catalog_site
    site.markup = listing("load_more", second="verify")

    async def check():
        async with managed(store) as client:
            job = await poll(client, await submit(client, request(base, mode="load_more")))
            assert job["state"] == "failed" and job["preview"]["partial"]
            assert "verification_required, execution" in job["error"]["message"]
            assert not job["execution"]["verified_count"]
            assert "result" not in job["execution"]
        assert not any(isinstance(hit, tuple) for hit in site.hits)
        assert not store.directory.exists()

    asyncio.run(check())


def test_first_match_is_in_second_batch_and_disposable_read_has_no_cursor(store, catalog_site):
    site, base = catalog_site
    site.markup = listing("load_more", second="append")

    async def check():
        async with managed(store) as client:
            payload = request(base, mode="load_more", count=1)
            payload["task"]["filters"] = [dict(field="title", op="eq", value="Role 20")]
            job = await poll(client, await submit(client, payload, inspect_paging=True))
            assert job["state"] == "completed", job["error"]
            run = job["execution"]
            assert run["result"] == [{"title": "Role 20"}]
            assert run["verification"]["valid_matches"] == 1
            assert run["batches_read"] == 2 and "next_cursor" not in run
            assert job["report"]["verification"]["result"]["returned"] == 0
        assert not store.directory.exists()

    asyncio.run(check())
