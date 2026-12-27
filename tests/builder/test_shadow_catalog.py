"""Two nested component hosts with duplicate labels and light DOM slot assignments."""

import asyncio
import json
from uuid import uuid4

import pytest
from builder_site import proposal, task
from mcp.shared.memory import create_connected_server_and_client_session

from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.jobs.models import Budgets, Retrieval
from browser_to_mcp.jobs.store import JobStore
from browser_to_mcp.jobs.worker import execute_phase
from browser_to_mcp.server import create_server


def catalog(size=2):
    cards = "".join(
        f'<shop-card><span slot="cost">£{i}</span>'
        f'<a class="title" slot="label" href="/products/{i}" title="Ink">Ink</a>'
        '<b slot="unused">Unassigned</b></shop-card>'
        for i in range(size)
    )
    return """
    <main><p>Light sibling</p><shop-board></shop-board></main>
    <script>
    customElements.define('shop-card', class extends HTMLElement {
      constructor() {
        super();
        this.attachShadow({mode:'open'}).innerHTML =
          '<slot name="label"></slot><span class="price"><slot name="cost">Fallback</slot></span>' +
          '<slot name="label"></slot><template>Template</template><div hidden>Hidden</div>';
      }
    });
    setTimeout(() => customElements.define('shop-board', class extends HTMLElement {
      constructor() {
        super();
        this.attachShadow({mode:'open'}).innerHTML = '<section id="catalog">CARDS</section>';
      }
    }), 650);
    </script>
    """.replace("CARDS", cards)


def inspect(store, base):
    job = store.start_task(str(uuid4()), task(base, max_pages=1), Budgets(browser_actions=6))
    store.claim()
    asyncio.run(execute_phase(store, job["id"]))
    return store.read(job["id"])


def preview(store, job):
    ctx = store.read_context(job["id"])
    plan = proposal(paged=False)
    if not ctx["context"]["task"]["inputs"]:
        plan["bindings"] = {}
    plan["area"] = "shop-board >>> #catalog"
    plan["record"]["rows"] = "shop-card"
    for field in plan["record"]["fields"].values():
        field["selector"] = ":scope >>> " + field["selector"]
    store.submit_proposal(job["id"], ctx["question_id"], ctx["revision"], plan)
    store.claim()
    asyncio.run(execute_phase(store, job["id"]))
    return store.read(job["id"])


def test_delayed_upgrade_slots_and_repeated_mcp_reads(catalog_site, store, tmp_path):
    site, base = catalog_site
    site.markup = catalog()
    job = inspect(store, base)
    assert job["state"] == "waiting_for_input", job
    context = store.read_context(job["id"])["context"]
    assert ">>>" in context["instructions"]
    nodes = context["untrusted_page"]["nodes"]
    assert [n["tag"] for n in nodes if n.get("open_root")] == [
        "shop-board",
        "shop-card",
        "shop-card",
    ]
    assert [n["text"] for n in nodes if n["text"]] == ["Light sibling", "Ink", "£0", "Ink", "£1"]
    assert "Unassigned" not in json.dumps(nodes)
    ready = preview(store, job)
    assert ready["state"] == "ready_for_review", ready
    assert ready["report"]["strategy"]["chosen"] == "open_shadow"
    loaded, _ = check_candidate(store.read_artifact(job["id"], "draft").decode())
    assert not loaded.workflow.permissions.frame_reads
    server = create_server([loaded], tmp_path / "calls")

    async def run():
        async with create_connected_server_and_client_session(server) as client:
            for _ in range(2):
                result = await client.call_tool("collect_products", {"query": "notebook"})
                assert not result.isError, result
                assert result.structuredContent["outputs"]["result"] == [
                    dict(title="Ink", price_text=f"£{i}", product_url=f"{base}/products/{i}")
                    for i in range(2)
                ]

    asyncio.run(run())


@pytest.mark.parametrize(
    "mutation, code",
    [
        ("closed", "component_unavailable"),
        ("ambiguous", "component_ambiguous"),
        ("broken", "preview_failed"),
    ],
)
def test_stale_proposal_never_saves_an_empty_draft(catalog_site, store, mutation, code):
    site, base = catalog_site
    site.markup = catalog()
    job = inspect(store, base)
    if mutation == "closed":
        site.markup = site.markup.replace("mode:'open'", "mode:'closed'")
    elif mutation == "ambiguous":
        site.markup = site.markup.replace("</main>", "<shop-board></shop-board></main>")
    else:
        site.markup = site.markup.replace('class="price"', 'class="changed"')
    result = preview(store, job)
    assert result["state"] == "failed" and result["error"]["code"] == code, result
    assert not result.get("artifact")


def test_component_does_not_grant_frame_access(catalog_site, store):
    site, base = catalog_site
    site.markup = catalog().replace("</section>", '<iframe src="/blocked"></iframe></section>')
    result = inspect(store, base)
    assert result["error"]["code"] == "page_frame", result
    assert site.hits == ["/books/?q=notebook"]


def test_one_off_read_validates_sampled_cards_and_returns_only_requested_rows(
    catalog_site, tmp_path
):
    site, base = catalog_site
    site.markup = catalog(500)
    store = JobStore(tmp_path / "temporary", temporary=True)
    job = store.start_task(
        str(uuid4()),
        task(base, max_pages=1, max_items=500) | {"inputs": {}},
        Budgets(browser_actions=7, output_bytes=524288),
        retrieval=Retrieval(count=20),
    )
    store.claim()
    asyncio.run(execute_phase(store, job["id"]))
    waiting = store.read(job["id"])
    assert waiting["state"] == "waiting_for_input", waiting
    context = store.read_context(job["id"])["context"]
    assert context["untrusted_page"]["sampled_groups"][0]["count"] == 500
    result = preview(store, job)
    assert result["state"] == "completed", result
    assert result["execution"]["result"] == [
        dict(title="Ink", price_text=f"£{i}", product_url=f"{base}/products/{i}") for i in range(20)
    ]
    assert not result.get("artifact")
    assert result["usage"]["model_requests"] == 0
