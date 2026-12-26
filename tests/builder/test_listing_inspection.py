"""Read invented catalog pages through the client proposal and preview phases."""

import asyncio
import json
from uuid import uuid4

import pytest
from builder_site import proposal, task

from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.jobs.models import Budgets
from browser_to_mcp.jobs.store import JobStore
from browser_to_mcp.jobs.worker import execute_phase
from browser_to_mcp.replay import replay_workflow


def listing(size, *, detail="", damaged=None, row_style=""):
    cards = []
    for i in range(size):
        price = "" if i == damaged else f'<b class="price">£{i + 1}</b>'
        cards.append(
            f'<article class="card" style="{row_style}">'
            f'<a class="title" href="/products/{i}" title="Shirt {i}">Shirt {i}</a>'
            f"{detail}{price}</article>"
        )
    return '<main id="catalog" style="display:contents">' + "".join(cards) + "</main>"


def start(store, base, *, limit=None, extra_fields=()):
    request = task(base, max_pages=1, max_items=limit)
    if limit is None:
        del request["max_items"]
    for name in extra_fields:
        request["fields"][name] = {"description": name}
    job = store.start_task(str(uuid4()), request, Budgets(browser_actions=6))
    store.claim()
    asyncio.run(execute_phase(store, job["id"]))
    return store.read(job["id"])


def finish(store, job, *, rows="article", extra_fields=()):
    ctx = store.read_context(job["id"])
    plan = proposal(paged=False)
    plan["record"]["rows"] = rows
    for name in extra_fields:
        plan["record"]["fields"][name] = {"selector": f".{name}"}
    store.submit_proposal(job["id"], ctx["question_id"], ctx["revision"], plan)
    store.claim()
    asyncio.run(execute_phase(store, job["id"]))
    return store.read(job["id"])


def snapshot(store, job):
    assert job["state"] == "waiting_for_input", job
    return store.read_context(job["id"])["context"]["untrusted_page"]


def replay(store, result, tmp_path):
    assert result["state"] == "ready_for_review", result
    loaded, _ = check_candidate(store.read_artifact(result["id"], "draft").decode())
    run = asyncio.run(replay_workflow(loaded, ["query=notebook"], trace_dir=tmp_path / "traces"))
    return run.outputs["result"]


def test_preview_counts_eighteen_rows_but_only_seventeen_distinct_products(store, catalog_site):
    site, base = catalog_site
    duplicate = listing(1).split(">", 1)[1]
    site.markup = listing(17).replace("</main>", duplicate)
    ready = finish(store, start(store, base, limit=20))
    assert ready["state"] == "ready_for_review"
    report = ready["report"]["verification"]["result"]
    assert report["inspected"] == 18
    assert report["unique_records"] == report["returned"] == 17
    assert report["stage"] == "preview" and report["request_satisfied"] is None
    assert report["source_exhausted"] is None and report["requested_count"] is None


def test_visible_children_and_later_siblings_survive_deep_branches(store, catalog_site, tmp_path):
    site, base = catalog_site
    site.markup = (
        "<div>" * 50
        + "<span>Icon</span>"
        + "</div>" * 50
        + '<div style="display:none"><div style="display:contents">PRIVATE</div></div>'
        + '<p style="visibility:hidden">PRIVATE</p><p style="opacity:0">PRIVATE</p>'
        + '<div style="display:contents">'
        + listing(2, row_style="display:contents")
        + "</div>"
    )
    job = start(store, base)
    page = snapshot(store, job)
    assert not page["clipped"] and "PRIVATE" not in json.dumps(page)
    assert {"Shirt 0", "Shirt 1"} <= {node["text"] for node in page["nodes"]}
    rows = replay(store, finish(store, job), tmp_path)
    assert [row["title"] for row in rows] == ["Shirt 0", "Shirt 1"]


@pytest.mark.parametrize("detail", ["<span>Size</span>" * 9, "<p>" + "£" * 500 + "</p>"])
def test_sampled_cards_replay_every_row(store, catalog_site, tmp_path, detail):
    site, base = catalog_site
    site.markup = listing(80, detail=detail) + '<a href="/next">Next</a>'
    job = start(store, base)
    page = snapshot(store, job)
    assert not page["clipped"]
    assert len(page["nodes"]) < 600 and len(json.dumps(page, ensure_ascii=False).encode()) < 65536
    assert page["sampled_groups"] == [{"parent": 1, "tag": "article", "count": 80, "shown": 3}]
    assert page["nodes"][-1]["text"] == "Next"
    assert all(
        n["id"] == i and (n["parent"] is None or n["parent"] < i)
        for i, n in enumerate(page["nodes"])
    )
    result = finish(store, job)
    rows = replay(store, result, tmp_path)
    assert "sampled_row_coverage" in result["report"]["checks"]
    assert rows == [
        {"title": f"Shirt {i}", "price_text": f"£{i + 1}", "product_url": f"{base}/products/{i}"}
        for i in range(80)
    ]


@pytest.mark.parametrize(
    "rows,limit,damaged,code",
    [
        ("article:nth-child(-n+3)", 100, None, "listing_incomplete"),
        ("article", 10, None, "listing_row_limit"),
        ("article", 100, 79, "preview_failed"),
    ],
)
def test_samples_cannot_hide_missed_rows_or_invalid_last_card(
    store, catalog_site, rows, limit, damaged, code
):
    site, base = catalog_site
    site.markup = listing(80, detail="<span>Fit</span>" * 8, damaged=damaged)
    job = start(store, base, limit=limit)
    assert snapshot(store, job)["sampled_groups"]
    result = finish(store, job, rows=rows)
    assert result["state"] == "failed" and result["error"]["code"] == code, result
    assert not result.get("artifact") and not result.get("preview")


def test_repeated_options_inside_div_cards_do_not_hide_the_product_group(
    store, catalog_site, tmp_path
):
    site, base = catalog_site
    options = "<ul>" + '<li><a href="/size">Size</a></li>' * 6 + "</ul>"
    site.markup = (
        listing(100, detail=options)
        .replace("article", "div")
        .replace("</main>", '<div class="spacer"></div></main>')
    )
    job = start(store, base)
    page = snapshot(store, job)
    assert page["sampled_groups"][0] == {"parent": 1, "tag": "div", "count": 100, "shown": 3}
    rows = replay(store, finish(store, job, rows=".card"), tmp_path)
    assert [row["title"] for row in rows] == [f"Shirt {i}" for i in range(100)]


def test_damaged_div_without_a_link_still_counts_as_a_card(store, catalog_site):
    site, base = catalog_site
    site.markup = (
        listing(250)
        .replace("article", "div")
        .replace("</main>", '<div class="card"><span>Missing</span></div></main>')
    )
    job = start(store, base)
    assert snapshot(store, job)["sampled_groups"][0]["count"] == 251
    result = finish(store, job, rows=".card:has(a)")
    assert result["state"] == "failed" and result["error"]["code"] == "listing_incomplete"


def test_changed_listing_cannot_pass_with_a_smaller_preview(store, catalog_site):
    site, base = catalog_site
    site.markup = listing(250)
    job = start(store, base)
    assert snapshot(store, job)["sampled_groups"][0]["count"] == 250
    site.markup = listing(249)
    result = finish(store, job)
    assert result["state"] == "failed" and result["error"]["code"] == "listing_incomplete"
    assert not result.get("artifact") and not result.get("preview")


@pytest.mark.parametrize("with_tracker", [True, False])
def test_static_tracker_never_loads_or_enters_the_observation(catalog_site, tmp_path, with_tracker):
    site, base = catalog_site
    store = JobStore(tmp_path / "static", temporary=True)
    trackers = (
        '<noscript><iframe src="/PRIVATE-tracker" style="display:none"></iframe></noscript>'
        '<iframe hidden src="https://tracker.invalid/PRIVATE"></iframe>'
    )
    fields = ("brand", "model")
    detail = '<span class="brand">Invented Apparel</span><span class="model">W1</span>'
    site.markup = (trackers if with_tracker else "") + listing(150, detail=detail)
    job = start(store, base, extra_fields=fields)
    page = snapshot(store, job)
    assert page["sampled_groups"] and "PRIVATE" not in json.dumps(page)
    result = finish(store, job, extra_fields=fields)
    assert result["state"] == "completed", result
    rows = store.internal(job["id"])["preview"]["result"]
    assert rows == [
        {
            "title": f"Shirt {i}",
            "brand": "Invented Apparel",
            "model": "W1",
            "price_text": f"£{i + 1}",
            "product_url": f"{base}/products/{i}",
        }
        for i in range(150)
    ]
    assert site.hits == ["/books/?q=notebook"] * 2


@pytest.mark.parametrize(
    "temporary,markup",
    [
        (True, '<iframe src="/visible"></iframe>'),
        (True, '<iframe hidden srcdoc="PRIVATE"></iframe>'),
        (True, "<iframe hidden></iframe>"),
        (False, '<iframe hidden src="/blocked"></iframe>'),
    ],
)
def test_frames_stay_blocked_outside_inert_static_trackers(
    catalog_site, tmp_path, temporary, markup
):
    site, base = catalog_site
    store = JobStore(tmp_path / "frames", temporary=temporary)
    site.markup = markup + listing(1)
    result = start(store, base)
    assert result["state"] == "failed" and result["error"]["code"] == "page_frame", result
    assert site.hits == ["/books/?q=notebook"]
    assert not result.get("artifact") and "PRIVATE" not in json.dumps(result)


def test_large_header_and_repeated_sections_do_not_hide_the_main_catalog(
    store, catalog_site, tmp_path
):
    site, base = catalog_site
    # Multiple unrelated sections have a shared layout class. Only one contains products.
    chrome = "<header>" + "<p>Menu item</p>" * 700 + "</header>"
    sections = '<section class="layout"><a href="/help">Help</a></section>' * 5
    site.markup = (
        chrome
        + sections
        + '<section class="layout">'
        + listing(500)
        + "</section>"
        + '<a rel="next" href="/next">Next</a>'
    )
    job = start(store, base)
    page = snapshot(store, job)
    assert page["focused"] and page["sampled_groups"][0]["count"] == 500
    assert page["nodes"][-1]["text"] == "Next"
    assert "Shirt 0" in {n["text"] for n in page["nodes"]}
    rows = replay(store, finish(store, job), tmp_path)
    assert [r["title"] for r in rows] == [f"Shirt {i}" for i in range(500)]


def test_scan_budget_never_silently_truncates_a_listing(store, catalog_site):
    site, base = catalog_site
    site.markup = listing(5) + "<i hidden></i>" * 25001
    result = start(store, base)
    assert result["state"] == "failed" and result["error"]["code"] == "page_too_large"
    assert result["artifact"] is None


def test_observation_budget_reserves_room_for_signals_before_sampling(
    store, catalog_site, tmp_path
):
    site, base = catalog_site
    # Enough multibyte text to leave less than one report's worth of space
    # in a full snapshot. Each sampled card must retain its link and price.
    site.markup = listing(50, detail="<p>" + "£" * 449 + "</p>")
    job = start(store, base)
    view = snapshot(store, job)
    assert len(json.dumps(view, ensure_ascii=False).encode()) <= 65536
    assert view["sampled_groups"] == [{"parent": 1, "tag": "article", "count": 50, "shown": 3}]
    assert view["observation"]["signals"]["state"] == "populated"
    assert view["observation"]["signals"]["links"] == 3
    assert view["observation"]["retries"] == 0
    rows = replay(store, finish(store, job), tmp_path)
    assert [r["title"] for r in rows] == [f"Shirt {i}" for i in range(50)]
