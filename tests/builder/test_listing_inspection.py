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


def nested_collections(size=180):
    # These panels share a layout. Only their inner lists contain products.
    panels = []
    for index in range(7):
        count = size if index == 5 else 6
        target = ' id="catalog"' if index == 5 else ""
        rows = "".join(
            f'<li><a class="title" href="/products/{i}" title="Shirt {i}">Shirt {i}</a>'
            f'<b class="price">£{i + 1}</b></li>'
            for i in range(count)
        )
        panels.append(f'<div class="panel"><ol{target}>{rows}</ol></div>')
    return "".join(panels)


def test_late_list_remains_visible_when_page_sections_are_sampled(store, catalog_site, tmp_path):
    site, base = catalog_site
    site.markup = nested_collections()
    job = start(store, base)
    view = snapshot(store, job)
    assert [group["count"] for group in view["sampled_groups"]] == [6, 6, 6, 6, 6, 180, 6]
    rows = replay(store, finish(store, job, rows="li"), tmp_path)
    assert [row["title"] for row in rows] == [f"Shirt {i}" for i in range(180)]


@pytest.mark.parametrize("changed", [False, True])
def test_nested_list_rejects_incomplete_or_changed_rows(store, catalog_site, changed):
    site, base = catalog_site
    site.markup = nested_collections()
    job = start(store, base)
    if changed:
        site.markup = nested_collections(179)
    result = finish(store, job, rows="li" if changed else "li:nth-child(-n+3)")
    assert result["state"] == "failed" and result["error"]["code"] == "listing_incomplete"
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


@pytest.mark.parametrize(
    "card",
    [
        '<h3><a href="/products/{i}">Item {i}</a></h3>{options}',
        '<a href="/products/{i}">Picture</a><h3>Item {i}</h3>{options}',
        '{options}<a href="/products/{i}">Item {i}</a>',
    ],
    ids=["linked-heading", "linked-picture", "link-after-options"],
)
def test_rejects_options_from_just_one_card(store, catalog_site, card):
    site, base = catalog_site
    options = "".join(
        f'<li><a class="title" href="/products/{i}" title="Option {i}">Option {i}</a>'
        f'<b class="price">£{i}</b></li>'
        for i in range(6)
    )
    options = f"<ul>{options}</ul>"
    cards = "".join(
        f'<div class="card">{card.format(i=i, options=options)}</div>' for i in range(40)
    )
    site.markup = f'<main id="catalog">{cards}</main>'
    job = start(store, base)
    assert snapshot(store, job)["sampled_groups"][0]["count"] == 40
    result = finish(store, job, rows=".card:first-child li")
    assert result["state"] == "failed" and result["error"]["code"] == "listing_incomplete"
    assert not result.get("artifact")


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
        (False, '<iframe src="/blocked"></iframe>'),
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


def test_isolated_frames_survive_build_preview_and_replay(store, catalog_site, tmp_path):
    from builder_site import serve

    site, base = catalog_site
    with serve() as (other, second):
        site.markup = (
            '<iframe hidden src="/tracker?secret=PRIVATE"></iframe>'
            + listing(2)
            + f'<aside><iframe src="{second}/stall?secret=PRIVATE"></iframe></aside>'
        )
        job = start(store, base)
        page = snapshot(store, job)
        assert page["observation"]["signals"]["frames"] == 2
        ready = finish(store, job)
        assert ready["state"] == "ready_for_review", ready
        assert {item["stage"] for item in ready["frames"]} == {"inspection", "preview"}
        assert {item["relationship"] for item in ready["frames"]} == {"hidden", "peripheral"}
        assert all(item["action"] == "skipped" for item in ready["frames"])
        assert "PRIVATE" not in json.dumps(ready)
        assert [row["title"] for row in replay(store, ready, tmp_path)] == ["Shirt 0", "Shirt 1"]
        assert site.hits == ["/books/?q=notebook"] * 3
        assert not other.hits


@pytest.mark.parametrize(
    "markup",
    [
        '<main id="results"><iframe src="/catalog"></iframe></main>',
        '<iframe hidden src="about:blank"></iframe>',
        '<iframe hidden srcdoc="<iframe src=/child></iframe>"></iframe>',
        '<iframe hidden src="data:text/html,PRIVATE"></iframe>',
        '<iframe hidden src="/tracker"></iframe>' * 33,
        '<iframe src="https://name:PRIVATE@example.org/PRIVATE?token=PRIVATE"></iframe>',
        '<iframe hidden src="https://example.org/captcha" title="Verify you are human"></iframe>',
    ],
)
def test_frame_refusals_do_not_disclose_embedded_data(store, catalog_site, markup):
    site, base = catalog_site
    site.markup = markup if "<main" in markup else markup + listing(2)
    job = start(store, base)
    assert job["state"] == "failed" and job["error"]["code"] == "page_frame", job
    assert any(n["action"] == "blocked" for n in job["frames"])
    assert "unverified" in job["error"]["message"]
    assert "PRIVATE" not in json.dumps(job)
    assert not job.get("artifact")
    assert site.hits == ["/books/?q=notebook"]


def test_denied_main_document_is_not_hidden_by_a_blank_frame(store, catalog_site, tmp_path):
    from browser_to_mcp.replay import WorkflowExecutionError

    site, base = catalog_site
    site.markup = listing(2) + '<aside><iframe src="/widget"></iframe></aside>'
    ready = finish(store, start(store, base))
    assert ready["state"] == "ready_for_review"
    waiting = start(store, base)
    site.markup = None
    site.mode = "denied_with_frame"
    for denied in (start(store, base), finish(store, waiting)):
        assert denied["state"] == "failed"
        assert denied["error"]["code"] == "page_http_error"
        assert not denied.get("artifact")

    with pytest.raises(WorkflowExecutionError) as caught:
        replay(store, ready, tmp_path)
    assert "HTTP response" in caught.value.message
    report = caught.value.verification["result"]
    assert report.request_satisfied is None and report.returned == 0
    assert site.hits == ["/books/?q=notebook"] * 6


def test_changed_embed_stops_preview_and_replay(store, catalog_site, tmp_path):
    from browser_to_mcp.replay import WorkflowExecutionError

    site, base = catalog_site
    site.markup = listing(2) + '<aside><iframe src="/widget"></iframe></aside>'
    ready = finish(store, start(store, base))
    job = start(store, base)
    site.markup = listing(2).replace("<article", '<iframe src="/missing"></iframe><article', 1)
    changed = finish(store, job)
    assert changed["error"]["code"] == "page_frame" and not changed.get("artifact")
    assert changed["frames"][-1]["stage"] == "preview"
    with pytest.raises(WorkflowExecutionError) as caught:
        replay(store, ready, tmp_path)
    report = caught.value.verification["result"]
    assert report.request_satisfied is None and report.source_exhausted is None
    assert report.frames[-1].relationship == "listing"
    assert report.stop_reason == "blocked" and report.returned == 0
    site.markup = '<main id="catalog"><p class="empty">No items</p></main>'
    assert replay(store, ready, tmp_path) == []
    site.markup = site.markup.replace("</main>", '<iframe src="/missing"></iframe></main>')
    with pytest.raises(WorkflowExecutionError) as caught:
        replay(store, ready, tmp_path)
    assert caught.value.verification["result"].evidence == "unknown"
    assert set(site.hits) == {"/books/?q=notebook"}


def test_tracker_does_not_authorize_a_login_page(store, catalog_site):
    site, base = catalog_site
    site.markup = '<iframe hidden src="/tracker"></iframe><input type="password">' + listing(1)
    job = start(store, base)
    assert job["error"]["code"] == "task_login"
    assert site.hits == ["/books/?q=notebook"]


@pytest.mark.parametrize(
    "widget",
    [
        "",
        '<iframe hidden src="/tracker"></iframe>',
        '<footer><iframe src="about:blank"></iframe></footer>',
        '<footer><iframe src="/stall"></iframe></footer>',
        "<footer><iframe></iframe><script>setTimeout(() => "
        'document.querySelector("iframe").src="/tracker", 100)</script></footer>',
        '<iframe></iframe><script>document.querySelector("iframe").remove()</script>',
    ],
)
def test_body_scope_uses_actual_rows_and_ignores_isolated_widgets(
    store, catalog_site, tmp_path, widget
):
    site, base = catalog_site
    site.markup = listing(2) + widget
    job = start(store, base)
    assert job["state"] == "waiting_for_input", job
    ctx = store.read_context(job["id"])
    plan = proposal(paged=False) | {"area": "body"}
    store.submit_proposal(job["id"], ctx["question_id"], ctx["revision"], plan)
    store.claim()
    asyncio.run(execute_phase(store, job["id"]))
    result = store.read(job["id"])
    assert [r["title"] for r in replay(store, result, tmp_path)] == ["Shirt 0", "Shirt 1"]
    assert site.hits == ["/books/?q=notebook"] * 3


@pytest.mark.parametrize(
    "embed",
    [
        '<iframe hidden src="/tracker"></iframe>',
        '<iframe src="/checkout"></iframe>',
        '<iframe src="about:blank"></iframe>',
    ],
)
def test_hidden_and_blank_inside_listing_are_not_widget_evidence(store, catalog_site, embed):
    site, base = catalog_site
    site.markup = listing(2).replace("</main>", embed + "</main>")
    job = start(store, base)
    assert job["error"]["code"] == "page_frame"
    assert site.hits == ["/books/?q=notebook"]
