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
            if self.path == "/board":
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
    store, board, kind, monkeypatch
):
    site = board(kind)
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
