"""A local public catalog. Record traffic at the receiver, including forbidden paths."""

import asyncio
import hashlib
import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest

from browser_to_mcp import listing_reads
from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.jobs.models import Budgets, JobError
from browser_to_mcp.jobs.worker import execute_phase
from browser_to_mcp.listing_reads.contracts import Profile, Read, canonical, graphql_read
from browser_to_mcp.replay import WorkflowExecutionError, replay_workflow
from browser_to_mcp.server import create_server
from browser_to_mcp.validation import WorkflowValidationError, validate_workflow_policy

QUERY = "query Roles($limit: Int!) { roles(limit: $limit) { name } }"
SEARCH = {"action": "list_roles", "page": 1, "limit": 25}
GRAPH = {"query": QUERY, "operationName": "Roles", "variables": {"limit": 25}}
NAMES = [f"Role {i}" for i in range(24)]
NAMES.insert(4, NAMES[3])


@pytest.fixture
def board(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, text, mime):
            data = text.encode()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Set-Cookie", "session=PRIVATE")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            site.calls.append((self.command, self.path, body, self.headers.get("Cookie")))
            if self.path == getattr(site, "fail_path", None) and site.failures:
                self.send_response(site.failures.pop(0))
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif getattr(site, "redirect", None) == self.path:
                self.send_response(302)
                self.send_header("Location", "/apply")
                self.end_headers()
            elif self.path == "/board":
                self.respond(site.html, "text/html")
            elif self.path == "/api?page=2":
                self.respond(json.dumps(site.second), "application/json")
            elif self.path == "/render.js":
                self.respond(site.script, "application/javascript")
            else:
                self.respond(json.dumps(site.response), "application/json")

        do_POST = do_GET

    site = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site.calls = []
    site.base = f"http://127.0.0.1:{site.server_port}"
    thread = threading.Thread(
        target=site.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()

    def configure(kind="post", *, body=None, path=None, script="/render.js", form=False):
        scroll = kind == "scroll"
        if scroll:
            kind = "get"
        data_path = "/api?limit=25" if kind == "get" else "/api"
        target = site.base + data_path
        expected = {
            "post": Read(target, "fetch", canonical(SEARCH)),
            "get": Read(target, "fetch"),
            "graphql": graphql_read(target, "Roles", QUERY, GRAPH["variables"]),
        }[kind]
        site.tag = "li" if kind == "graphql" else "article"
        site.response = {"data": {"roles": [{"name": n} for n in NAMES]}, "total": len(NAMES)}
        actual = body if body is not None else expected.body
        init = (
            {}
            if not actual
            else {"method": "POST", "headers": {"Content-Type": "application/json"}, "body": actual}
        )
        site.html = f'''<main id="roles" role="list" aria-busy="true"></main>
        <script src="{script}"></script><script src="/tracking.js"></script>
        <img src="/pixel">'''
        site.script = f'''
        fetch('/analytics').catch(()=>{{}});
        fetch({json.dumps(path or data_path)},{json.dumps(init)}).then(r=>r.json()).then(data=>{{
          setTimeout(()=>{{
            const el=document.querySelector('main');
            for (const row of data.data.roles) {{
                const item = document.createElement("{site.tag}");
                item.innerText = row.name;
                el.appendChild(item);
            }}
            el.removeAttribute('aria-busy');
          }}, 100);
        }}).catch(()=>{{}})'''
        if scroll:
            site.html += (
                "<style>article {height:100px}</style><footer style='height:7000px'></footer>"
            )
            site.second = {
                "data": {"roles": site.response["data"]["roles"][13:]},
                "total": len(NAMES),
            }
            del site.response["data"]["roles"][13:]
            site.script += """;
            addEventListener('scroll', async () => {
                const el=document.querySelector('main');
                if (Math.abs(el.getBoundingClientRect().bottom-innerHeight)>2) return;
                const data=await (await fetch('/api?page=2')).json();
                for (const row of data.data.roles) {
                    const item=document.createElement("article");
                    item.innerText=row.name;
                    el.appendChild(item);
                }
            }, {once:true});
            """
        if form:
            site.script = """document.body.insertAdjacentHTML('beforeend',
                '<form action="/apply" method="post"></form>');document.forms[0].submit();"""
        digest = hashlib.sha256(site.script.encode()).hexdigest()
        site.rule = Profile(
            "local-v1",
            site.base + "/board",
            (expected, Read(site.base + "/api?page=2", "fetch")) if scroll else (expected,),
            ("data", "roles"),
            "name",
            13 if scroll else 25,
            ":scope",
            ((site.base + "/render.js", digest),),
            "total",
        )
        monkeypatch.setattr(listing_reads, "PROFILES", (site.rule,))
        return site

    try:
        yield configure
    finally:
        site.shutdown()
        site.server_close()
        thread.join(timeout=3)


def phase(store, job_id):
    assert store.claim(job_id)
    asyncio.run(execute_phase(store, job_id))
    return store.read(job_id)


@pytest.mark.parametrize(
    "case", ["public", "recover", "missing_cors", "denied", "bad_json", "too_large"]
)
def test_reviewed_feed_on_a_separate_origin(store, board, monkeypatch, case):
    site = board("get")
    received = []
    padding = {"public": 1_400_000, "too_large": 2_100_000}.get(case, 0)
    payload = json.dumps({**site.response, "unused": "x" * padding}).encode()

    class Feed(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            received.append((self.path, self.headers))
            if case == "recover" and len(received) == 3:
                # The MCP invocation fails once, after inspection and preview.
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(403 if case == "denied" else 200)
            if case != "missing_cors":
                self.send_header("Access-Control-Allow-Origin", site.base)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}" if case == "bad_json" else payload)

    with ThreadingHTTPServer(("127.0.0.1", 0), Feed) as feed:
        url = f"http://127.0.0.1:{feed.server_port}/openings"
        thread = threading.Thread(target=feed.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            site.script = site.script.replace("/api?limit=25", url)
            site.rule = replace(
                site.rule,
                requests=(Read(url, "fetch"),),
                scripts=(
                    (site.base + "/render.js", hashlib.sha256(site.script.encode()).hexdigest()),
                ),
            )
            monkeypatch.setattr(listing_reads, "PROFILES", (site.rule,))
            job = inspect(store, site, single=True)
            if case in {"public", "recover"}:
                ctx = store.read_context(job["id"])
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
                store.submit_proposal(job["id"], ctx["question_id"], ctx["revision"], plan)
                ready = phase(store, job["id"])
                assert ready["state"] == "ready_for_review", ready.get("error")
                loaded, _ = check_candidate(store.read_artifact(job["id"], "draft").decode())
                server = create_server([loaded], trace_dir=None)
                response = asyncio.run(server.call_tool("list_roles", {}))
                assert not response.isError
                rows = response.structuredContent["outputs"]["result"]
                assert [row["title"] for row in rows] == list(dict.fromkeys(NAMES))
            else:
                assert job["state"] == "failed" and not job.get("artifact")
            assert len(received) == {"public": 3, "recover": 4}.get(case, 1)
            if case != "recover":
                raw = feed_workflow(site, monkeypatch)
                loaded, _ = check_candidate(json.dumps(raw))
                if case == "public":
                    result = asyncio.run(replay_workflow(loaded, []))
                    assert result.verification["result"].evidence == "feed_order"
                else:
                    with pytest.raises(WorkflowExecutionError):
                        asyncio.run(replay_workflow(loaded, []))
                assert len(received) == (4 if case == "public" else 2)
            for path, headers in received:
                assert path == "/openings" and headers["Origin"] == site.base
                assert "Cookie" not in headers and "Authorization" not in headers
        finally:
            feed.shutdown()
            thread.join(timeout=3)


def inspect(store, site, *, single=False, ask_shape=False, field="title"):
    task = dict(
        name="list_roles",
        description="First twenty roles",
        start_url=site.rule.page,
        allowed_domains=["127.0.0.1"],
        inputs={},
        shape="array",
        paging_mode="scroll",
        unique_by=field,
        fields={field: {"description": "Role name"}},
        max_items=30,
        timeout_seconds=10,
    )
    if single:
        del task["paging_mode"]
    if ask_shape:
        del task["shape"]
    job = store.start_task(str(uuid4()), task, Budgets(browser_actions=6))
    return phase(store, job["id"])


def answer_shape(store, site, value="list"):
    waiting = inspect(store, site, single=True, ask_shape=True)
    assert waiting["question"]["kind"] == "output_shape" and not site.calls
    assert "read_profile" not in waiting
    return store.answer(waiting["id"], waiting["question"]["id"], waiting["revision"], value)


def test_delayed_single_record_does_not_enable_listing_search(store, board):
    job = answer_shape(store, board(), "single")
    assert "read_profile" not in job


def test_delayed_list_rejects_rule_changes_before_inspection(store, board, monkeypatch):
    site = board()
    job = answer_shape(store, site)
    monkeypatch.setattr(listing_reads, "PROFILES", (replace(site.rule, batch_size=26),))
    failed = phase(store, job["id"])
    assert failed["error"]["code"] == "invalid_task"
    assert not site.calls


@pytest.mark.parametrize(
    ("ask_shape", "field"), [(False, "title"), (True, "title"), (False, "role")]
)
def test_single_page_preview_and_replay_share_one_reviewed_operation(
    store, board, tmp_path, capsys, ask_shape, field
):
    from browser_to_mcp.cli import run
    from browser_to_mcp.library.store import Library

    site = board()
    if ask_shape:
        queued = answer_shape(store, site)
        assert queued["read_profile"] == site.rule.summary()
        assert json.loads(store.read_artifact(queued["id"], "input"))["shape"] is None
        job = phase(store, queued["id"])
    else:
        job = inspect(store, site, single=True, field=field)
    ctx = store.read_context(job["id"])
    plan = dict(
        status="draft",
        area="#roles",
        record=dict(
            rows=site.tag,
            fields={field: {"selector": ":scope"}},
            unique_by=field,
            duplicates="deduplicate",
        ),
    )
    store.submit_proposal(job["id"], ctx["question_id"], ctx["revision"], plan)
    ready = phase(store, job["id"])
    assert ready["state"] == "ready_for_review", ready
    draft = tmp_path / "roles.yaml"
    draft.write_bytes(store.read_artifact(job["id"], "draft"))
    assert run(["dry-run", str(draft)]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["read_profile"] == site.rule.summary()
    assert "/api" not in json.dumps(preview) and "PRIVATE" not in json.dumps(preview)
    library = Library(tmp_path / "review")
    review = library.import_draft(draft, origin="local test")
    assert review["read_profile"] == preview["read_profile"]
    assert review["approval"] is None
    loaded, _ = check_candidate(draft.read_text())
    server = create_server([loaded], trace_dir=None)
    output = asyncio.run(server.call_tool("list_roles", {}))
    assert not output.isError, output
    assert [r[field] for r in output.structuredContent["outputs"]["result"]] == list(
        dict.fromkeys(NAMES)
    )
    # The selectors still find every row but the rendered order now differs.
    site.html += """<script>
      const list=document.getElementById("roles");
      const watch=new MutationObserver(()=>{
        watch.disconnect();
        list.prepend(list.lastElementChild);
      });
      watch.observe(list,{childList:true});
    </script>"""
    failed = asyncio.run(server.call_tool("list_roles", {}))
    assert failed.isError and "listing_response" in str(failed)


@pytest.mark.parametrize("change", ["reversed", "unrelated", "wrong_selector"])
def test_alias_preview_requires_the_reviewed_titles(store, board, change):
    site = board()
    job = inspect(store, site, single=True, field="name")
    ctx = store.read_context(job["id"])
    if change == "wrong_selector":
        site.html += (
            "<aside>" + "".join(f"<article><b>{n}</b></article>" for n in NAMES) + "</aside>"
        )
    else:
        site.html += """<script>
          const list=document.getElementById("roles");
          const watch=new MutationObserver(()=>{
            watch.disconnect();
            if (REPLACE) list.firstElementChild.innerText = 'Unrelated';
            else list.prepend(list.lastElementChild);
          });
          watch.observe(list,{childList:true});
        </script>""".replace("REPLACE", json.dumps(change == "unrelated"))
    plan = dict(
        status="draft",
        area="aside" if change == "wrong_selector" else "#roles",
        record=dict(
            rows=site.tag,
            fields={"name": {"selector": "b" if change == "wrong_selector" else ":scope"}},
            unique_by="name",
            duplicates="deduplicate",
        ),
    )
    store.submit_proposal(job["id"], ctx["question_id"], ctx["revision"], plan)
    failed = phase(store, job["id"])
    assert failed["state"] == "failed" and not failed["artifact"], failed
    assert failed["error"]["code"] == "listing_incomplete"


@pytest.mark.parametrize("kind", ["get", "post", "graphql", "scroll"])
def test_creation_and_repeated_mcp_reads_without_permission_questions(
    store, board, kind, monkeypatch, tmp_path
):
    from browser_to_mcp.knowledge import profiles, registry

    site = board(kind)
    # Use only reviewed data for this unrelated origin. Allow the fixture URL in tests.
    monkeypatch.setenv("BROWSER_TO_MCP_HOME", str(tmp_path / "runtime"))
    monkeypatch.setattr(listing_reads, "PROFILES", ())
    monkeypatch.setattr(
        profiles, "public_url", lambda url: url.startswith(site.base + "/") or pytest.fail()
    )
    rule = site.rule
    data = json.dumps(
        dict(
            version=1,
            name=rule.name,
            page=rule.page,
            scripts=[dict(url=url, sha256=digest) for url, digest in rule.scripts],
            requests=[
                dict(
                    kind={"graphql": "graphql_query", "post": "documented_search"}.get(
                        kind, "public_get"
                    ),
                    method=r.method,
                    resource=r.resource,
                    url=r.url,
                    body=json.loads(r.body) if r.body else None,
                )
                for r in rule.requests
            ],
            response=dict(
                records=rule.records,
                title=rule.title,
                total=rule.total,
                batch_size=rule.batch_size,
                title_selector=rule.title_selector,
            ),
        )
    ).encode()
    assert listing_reads.lookup(rule.page) is None
    registry.approve(data, rule.key)
    assert listing_reads.lookup(rule.page) == rule
    field = "name" if kind == "scroll" else "title"
    job = inspect(store, site, field=field)
    assert job["state"] == "waiting_for_input" and job["question"]["kind"] == "draft_proposal", job
    ctx = store.read_context(job["id"])
    assert ctx["context"]["task"]["read_profile"] == site.rule.key
    assert site.rule.title_selector in ctx["context"]["instructions"]
    plan = dict(
        status="draft",
        area="#roles",
        paging={},
        record=dict(
            rows=site.tag,
            fields={field: {"selector": ":scope"}},
            unique_by=field,
            duplicates="deduplicate",
        ),
    )
    store.submit_proposal(job["id"], ctx["question_id"], ctx["revision"], plan)
    ready = phase(store, job["id"])
    assert ready["state"] == "ready_for_review" and ready["usage"]["model_requests"] == 0, ready
    loaded, _ = check_candidate(store.read_artifact(job["id"], "draft").decode())
    assert ready["read_profile"] == site.rule.summary()
    assert "reviewed_response" in ready["report"]["checks"]
    assert ready["report"]["strategy"]["chosen"] == "reviewed_search"
    events = ready["dependencies"]
    assert events[0] == {"scope": "document", "event": "document", "status": 200}
    assert any(e["scope"] == "optional" for e in events)
    assert [e["event"] for e in events if e["scope"] == "required"] == [
        "reviewed_script",
        "reviewed_read",
    ]
    report = ready["report"]["verification"]["result"]
    assert report["stage"] == "preview" and report["request_satisfied"] is None
    assert report["inspected"] == (13 if kind == "scroll" else 25)
    assert report["returned"] == report["unique_records"] == report["inspected"] - 1
    assert {r["resource_type"] for r in ready["blocked_resources"]} >= {"script", "fetch"}
    assert loaded.workflow.permissions.read_profile == site.rule.key
    server = create_server([loaded], trace_dir=None)
    for count in (20, 20, 6):
        output = asyncio.run(server.call_tool("list_roles", {"count": count}))
        assert not output.isError, output
        result = output.structuredContent["outputs"]
        assert result["result"] == [{field: f"Role {i}"} for i in range(count)]
        assert result["collection"] == dict(
            pages_read=2 if kind == "scroll" and count == 20 else 1,
            complete=False,
            stop_reason="requested_count",
        )
    page = site.rule.requests[0]
    visit = [
        ("GET", "/board"),
        ("GET", "/render.js"),
        (page.method, page.url.removeprefix(site.base)),
    ]
    second = [("GET", "/api?page=2")] if kind == "scroll" else []
    assert [(method, path) for method, path, *_ in site.calls] == visit * 2 + (
        visit + second
    ) * 2 + visit
    for _, path, body, cookie in site.calls:
        if path != "/board":
            assert cookie is None
        if path.startswith("/api"):
            assert body == (page.body or "").encode()
    if kind == "scroll":
        # With no count the long footer and the next batch must remain untouched.
        first = asyncio.run(server.call_tool("list_roles", {}))
        assert not first.isError
        assert first.structuredContent["outputs"]["collection"] == dict(
            pages_read=1, complete=False, stop_reason="first_page"
        )
        assert site.calls[-1][1] == "/api?limit=25"
        # A short second response must interrupt the DOM wait and discard page one.
        site.second["data"]["roles"].pop()

        async def interrupted():
            return await asyncio.wait_for(server.call_tool("list_roles", {"count": 20}), timeout=8)

        before = len(site.calls)
        failed = asyncio.run(interrupted())
        assert failed.isError and "listing_response" in str(failed)
        assert "Role 0" not in str(failed)
        assert [(method, path) for method, path, *_ in site.calls[before:]] == visit + second
    registry.remove(rule.page, rule.key)
    before = len(site.calls)
    revoked = asyncio.run(server.call_tool("list_roles", {"count": 6}))
    assert revoked.isError and revoked.structuredContent["path"] == "permissions.read_profile"
    assert len(site.calls) == before
    with pytest.raises(WorkflowValidationError):
        validate_workflow_policy(loaded.workflow)
    # A reviewed draft cannot silently pick up a revised profile.
    monkeypatch.setattr(listing_reads, "PROFILES", (replace(site.rule, batch_size=26),))
    with pytest.raises(WorkflowValidationError):
        validate_workflow_policy(loaded.workflow)
    assert "PRIVATE" not in json.dumps(ready)


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "get", "path": "/api?limit=26"},
        {"path": "/purchase"},
        {"path": "/api?page=2"},
        {"path": "https://other.invalid/api"},
        {"body": canonical(SEARCH | {"action": "apply"})},
        {"body": canonical(SEARCH | {"page": True})},
        {"body": canonical(SEARCH | {"limit": 500})},
        {"body": canonical(SEARCH | {"extra": "PRIVATE"})},
        {"body": '{"action":"buy","action":"list_roles","page":1,"limit":25}'},
        {"kind": "graphql", "body": canonical(GRAPH | {"variables": {"limit": 26}})},
        {"kind": "graphql", "body": canonical(GRAPH | {"query": "mutation Apply { apply }"})},
        {"kind": "graphql", "body": canonical(GRAPH | {"query": "subscription Events { events }"})},
        {"kind": "graphql", "body": canonical([GRAPH, GRAPH])},
        {"kind": "graphql", "body": canonical([GRAPH, {"query": "mutation Buy { buy }"}])},
        {"kind": "graphql", "body": canonical(GRAPH | {"operationName": "Other"})},
        {"form": True},
    ],
)
def test_unreviewed_requests_do_not_reach_receiver(store, board, change):
    site = board(**change)
    job = inspect(store, site)
    assert job["state"] == "failed" and job["artifact"] is None, job
    assert [path for _, path, *_ in site.calls] == ["/board", "/render.js"]
    assert "PRIVATE" not in json.dumps(job)


@pytest.mark.parametrize("broken", ["partial", "errors", "title", "script"])
def test_reject_changed_script_and_bad_responses(store, board, broken):
    site = board()
    if broken == "script":
        site.script += ";fetch('/purchase',{method:'POST'})"
    elif broken == "errors":
        site.response["errors"] = [{"message": "PRIVATE"}]
    elif broken == "partial":
        site.response["data"]["roles"].pop()
    else:
        site.response["data"]["roles"][1]["name"] = None
    job = inspect(store, site)
    assert job["state"] == "failed" and job["error"]["code"] == "page_listing_response", job
    assert not job["artifact"] and "PRIVATE" not in json.dumps(job)
    assert "blocked_dependency" in job["error"]["message"]
    assert len(site.calls) == (2 if broken == "script" else 3)


def test_static_tasks_cannot_opt_into_automatic_reads(tmp_path, board):
    from browser_to_mcp.jobs.store import JobStore

    site = board()
    task = dict(
        name="list_roles",
        description="Roles",
        start_url=site.rule.page,
        allowed_domains=["127.0.0.1"],
        inputs={},
        shape="array",
        fields={"title": {"description": "Title"}},
    )
    store = JobStore(tmp_path / "static", temporary=True)
    with pytest.raises(JobError):
        store.start_task(
            str(uuid4()), task | {"read_profile": site.rule.key}, Budgets(browser_actions=6)
        )
    job = store.start_task(str(uuid4()), task, Budgets(browser_actions=6))
    phase(store, job["id"])
    assert [path for _, path, *_ in site.calls] == ["/board"]
    site.calls.clear()
    queued = answer_shape(store, site)
    assert "read_profile" not in queued
    phase(store, queued["id"])
    assert [path for _, path, *_ in site.calls] == ["/board"]


@pytest.mark.parametrize("kind", ["post", "scroll"])
def test_disposable_retrieval_uses_reviewed_reads_only(tmp_path, board, kind):
    from browser_to_mcp.jobs.models import Retrieval
    from browser_to_mcp.jobs.store import JobStore

    site = board(kind)
    store = JobStore(tmp_path / "disposable", temporary=True)
    task = dict(
        name="list_roles",
        description="First 20 distinct job titles",
        start_url=site.rule.page,
        allowed_domains=["127.0.0.1"],
        inputs={},
        fields={"title": {"description": "Title"}},
    )
    job = store.start_task(
        str(uuid4()), task, Budgets(browser_actions=8), retrieval=Retrieval(count=20)
    )
    job_id = job["id"]
    assert job["read_profile"] == site.rule.summary()
    assert phase(store, job_id)["state"] == "waiting_for_input"
    ctx = store.read_context(job_id)
    assert ctx["context"]["task"]["paging_mode"] == "scroll"
    plan = dict(
        status="draft",
        area="#roles",
        paging={},
        record=dict(
            rows=site.tag,
            fields={"title": {"selector": ":scope"}},
            unique_by="title",
            duplicates="deduplicate",
        ),
    )
    store.submit_proposal(job_id, ctx["question_id"], ctx["revision"], plan)
    done = phase(store, job_id)
    assert done["state"] == "completed" and not done["artifact"], done
    assert done["execution"]["result"] == [{"title": f"Role {i}"} for i in range(20)]
    paths = [path for _, path, *_ in site.calls]
    assert paths.count("/render.js") == 2 and "/tracking.js" not in paths
    assert paths.count("/api?page=2") == int(kind == "scroll")
    assert sum(method == "POST" for method, *_ in site.calls) == (2 if kind == "post" else 0)


@pytest.mark.parametrize("target", ["/api", "/render.js"])
def test_reviewed_operation_does_not_follow_redirects(store, board, target):
    site = board()
    site.redirect = target
    job = inspect(store, site)
    assert job["error"]["code"] == "page_listing_response"
    assert "/apply" not in [path for _, path, *_ in site.calls]
    assert {"scope": "required", "event": "required", "status": 302} in job["dependencies"]


@pytest.mark.parametrize("path", ["/challenge", "/login", "/apply"])
def test_access_prompt_cannot_reuse_approved_post(store, board, path):
    site = board()
    site.html = (
        f"""<title>Human verification</title><h1>Verify you are human</h1>
      <script>
        const x = new XMLHttpRequest();
        x.open('POST','{path}?id=PRIVATE');
        x.send('PRIVATE');
      </script>"""
        + site.html
    )
    job = inspect(store, site)
    assert job["state"] == "failed"
    assert "verification_required" in job["error"]["message"], job
    assert all(method == "GET" for method, *_ in site.calls)
    assert "PRIVATE" not in json.dumps(job)
    events = [e["event"] for e in job["dependencies"]]
    assert events.index("document") < events.index("blocked_post") < events.index("verification")


def test_verification_page_cannot_use_even_an_exact_listing_request(store, board):
    site = board()
    site.html = "<title>Security check</title><h1>Verify you are human</h1>" + site.html
    failed = inspect(store, site)
    assert "verification_required" in failed["error"]["message"]
    assert all(method == "GET" for method, *_ in site.calls)
    assert not failed["artifact"] and "recovery" not in failed


@pytest.mark.parametrize(
    ("target", "codes", "attempts", "success"),
    [
        ("/board", [403], 2, True),
        ("/board", [403, 403], 2, False),
        ("/api?limit=25", [503], 2, True),
        ("/api?limit=25", [403], 2, True),
        ("/api", [503], 1, False),
        ("/render.js", [503], 1, False),
    ],
)
def test_retry_only_the_failed_public_get(store, board, target, codes, attempts, success):
    site = board("post" if target == "/api" else "get")
    site.fail_path, site.failures = target, list(codes)
    job = inspect(store, site, single=True)
    assert (job["state"] != "failed") == success, job.get("error")
    calls = [path for _, path, _, _ in site.calls]
    assert calls.count(target) == attempts
    if target != "/board":
        assert calls.count("/board") == 1
    if success:
        assert calls.count("/render.js") == 1
        assert store.read_context(job["id"])["question_id"]
        assert any(event["event"] == "retry_2" for event in job["dependencies"])


def test_abort_feed_retry_if_a_challenge_appears_during_the_wait(store, board):
    site = board("get")
    site.fail_path, site.failures = "/api?limit=25", [503]
    site.html += """<script>
        setTimeout(() => {
            document.title = "Security check";
            document.body.innerHTML = "<h1>Verify you are human</h1>";
        }, 400);
    </script>"""
    job = inspect(store, site, single=True)
    assert "verification_required" in job["error"]["message"]
    assert [path for _, path, *_ in site.calls].count(site.fail_path) == 1


def feed_workflow(site, monkeypatch):
    site.rule = replace(site.rule, scripts=())
    monkeypatch.setattr(listing_reads, "PROFILES", (site.rule,))
    step = dict(
        risk="read_only", timeout_seconds=10, idempotency="safe", retry="none", confirmation="never"
    )
    return dict(
        name="read_titles",
        description="Distinct titles in feed order",
        version=1,
        risk="read_only",
        manifest={"version": 1},
        permissions=dict(allowed_domains=["127.0.0.1"], read_profile=site.rule.key, feed_only=True),
        inputs={},
        steps=[
            dict(step, id="open", action="goto", url=site.rule.page),
            dict(
                step,
                id="result",
                action="extract_records",
                selector="main",
                record=dict(
                    rows="article",
                    fields={"title": {"selector": ":scope"}},
                    unique_by="title",
                    duplicates="deduplicate",
                ),
            ),
        ],
        outputs=dict(
            result=dict(
                type="array",
                items=dict(type="object", properties={"title": {"type": "string"}}),
                max_items=25,
            )
        ),
        success=[dict(id="check_result", assertion="output_not_empty", field="result")],
    )


def test_feed_only_without_site_scripts(board, monkeypatch):
    site = board("get")
    raw = feed_workflow(site, monkeypatch)
    site.html += "<script>location='/apply'</script><article>Wrong title</article>"
    loaded, _ = check_candidate(json.dumps(raw))
    result = asyncio.run(replay_workflow(loaded, []))
    assert site.calls == [("GET", "/board", b"", None), ("GET", "/api?limit=25", b"", None)]
    assert [row["title"] for row in result.outputs["result"]] == list(dict.fromkeys(NAMES))
    report = result.verification["result"]
    assert report.scope == "feed"
    assert (report.stop_reason, report.evidence) == ("feed_only", "feed_order")
    assert (report.inspected, report.returned) == (25, 24)
    assert report.request_satisfied is False and report.source_exhausted is None
    del raw["permissions"]["feed_only"]
    original, data = check_candidate(json.dumps(raw))
    assert b"feed_only" not in data and original.manifest_digest != loaded.manifest_digest


@pytest.mark.parametrize("case", ["post", "scroll", "missing", "script", "selector", "revoked"])
def test_feed_only_requires_exact_title_profile(board, monkeypatch, case):
    site = board(case if case in {"post", "scroll"} else "get")
    initial = site.rule
    raw = feed_workflow(site, monkeypatch)
    if case == "missing":
        del raw["permissions"]["read_profile"]
    elif case == "script":
        monkeypatch.setattr(listing_reads, "PROFILES", (initial,))
        raw["permissions"]["read_profile"] = initial.key
    elif case == "selector":
        raw["steps"][1]["record"]["fields"]["title"]["selector"] = "a"
    elif case == "revoked":
        monkeypatch.setattr(listing_reads, "PROFILES", ())
    with pytest.raises(JobError):
        check_candidate(json.dumps(raw))
    assert not site.calls


@pytest.mark.parametrize(
    "case", ["page", "login", "challenge", "refresh", "redirect", "feed", "empty", "malformed"]
)
def test_feed_only_stops_on_unverified_data(board, monkeypatch, case):
    site = board("get")
    loaded, _ = check_candidate(json.dumps(feed_workflow(site, monkeypatch)))
    feed = "/api?limit=25"
    if case in {"page", "feed"}:
        site.fail_path = "/board" if case == "page" else feed
        site.failures = [403]
    elif case == "login":
        site.html = '<input type="password">'
    elif case == "challenge":
        site.html = "<title>Security check</title><h1>Verify you are human</h1>"
    elif case == "refresh":
        site.html = '<meta http-equiv="refresh" content="4;url=/apply">'
    elif case == "redirect":
        site.redirect = feed
    elif case == "empty":
        site.response = {"data": {"roles": []}, "total": 0}
    elif case == "malformed":
        site.response = {"error": "PRIVATE"}
    with pytest.raises(WorkflowExecutionError) as failure:
        asyncio.run(replay_workflow(loaded, []))
    if case in {"page", "feed"}:
        assert f"{case} attempts=1, retries=0" in failure.value.message
    assert "PRIVATE" not in failure.value.message
    expected = ["/board"] if case in {"page", "login", "challenge", "refresh"} else ["/board", feed]
    assert [call[1] for call in site.calls] == expected


@pytest.mark.parametrize("case", ["revoked", "cancelled"])
def test_feed_only_closes_isolated_client(board, monkeypatch, case):
    from unittest.mock import AsyncMock, Mock

    from browser_to_mcp.browser_policy import BrowserBoundary

    site = board("get")
    feed_workflow(site, monkeypatch)
    client = AsyncMock()
    client.fetch.side_effect = asyncio.CancelledError
    factory = AsyncMock()
    factory.new_context.return_value = client
    reads = listing_reads.start_session(site.rule.key, site.rule.page, factory, 1)
    boundary = BrowserBoundary(["127.0.0.1"], reads=reads, feed_only=True)
    boundary.access.document(200)
    from browser_to_mcp.access.detection import SIGNAL_KEYS

    boundary.page = Mock(
        url=site.rule.page, evaluate=AsyncMock(return_value=dict.fromkeys(SIGNAL_KEYS, False))
    )
    boundary.page.is_closed.return_value = False
    boundary.page.locator.return_value.count = AsyncMock(return_value=0)
    if case == "revoked":
        monkeypatch.setattr(listing_reads, "PROFILES", ())
        with pytest.raises(ValueError):
            asyncio.run(reads.read_titles(boundary))
        client.fetch.assert_not_awaited()
    else:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(reads.read_titles(boundary))
        client.fetch.assert_awaited_once()
    client.dispose.assert_awaited_once()
    assert not reads.titles


def test_feed_only_large_title_batch_without_a_total(board, monkeypatch):
    site = board("get")
    site.rule = replace(site.rule, records=("listings",), title="title", batch_size=500, total=None)
    raw = feed_workflow(site, monkeypatch)
    raw["outputs"]["result"]["max_items"] = 500
    loaded, _ = check_candidate(json.dumps(raw))
    titles = [f"Example position {i}" for i in range(363)]
    site.response = {"listings": [{"title": t, "other": "unused"} for t in titles + titles[:2]]}
    result = asyncio.run(replay_workflow(loaded, []))
    assert result.outputs["result"] == [{"title": t} for t in titles]
    assert result.verification["result"].inspected == 365
    site.response["listings"] *= 2
    with pytest.raises(WorkflowExecutionError):
        asyncio.run(replay_workflow(loaded, []))
