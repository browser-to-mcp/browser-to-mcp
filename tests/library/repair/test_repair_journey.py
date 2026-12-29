"""A real MCP client sees a reviewed repair and rollback across clean server starts."""

import json

import pytest
from repair_site import CHANGED, ORIGINAL, activate, call, check, propose

from browser_to_mcp.evaluation.service import digest
from browser_to_mcp.library.store import LibraryError
from browser_to_mcp.repair import service


def test_review_repair_restart_and_rollback(published, shop, verified):
    library, original = published
    tool_id = original["tool"]["id"]
    call(library, original, shop.base)
    shop.page = CHANGED
    failure = call(library, original, shop.base, broken=True)
    failure_bytes = failure.read_bytes()
    diagnosis = service.inspect_failure(library, failure)
    assert diagnosis["category"] == "layout_change" and diagnosis["repairable"]
    proposed = propose(library, failure, shop.base, CHANGED)
    assert proposed["changes"]["steps"] == [
        {
            "path": "steps.products.record.fields.price_text.selector",
            "before": ".price",
            "after": ".price, .cost",
        }
    ]
    assert proposed["version"]["version"] == 2
    assert proposed["original_failure"]["trace_sha256"] == digest(failure_bytes)
    assert proposed["original_failure"]["path"] == "outputs.products.0.price_text"
    assert str(failure.parent) not in json.dumps(proposed)
    assert shop.requests == ["/catalog"] * 2  # Planning cannot retry the failed request.
    assert library.published()[0].publication.version == 1

    # Attaching a plan via the general command must not bypass the new regression.
    _, evidence, pin = verified
    with pytest.raises(LibraryError, match="repair test"):
        library.attach_tests(tool_id, 2, evidence, pin)
    checked = check(library, proposed)
    assert checked["version"]["state"] == "tested"
    assert shop.requests == ["/catalog"] * 3  # The regression and refusal cases are offline.
    tested = library.review(tool_id, 2)
    report = json.loads(tested["evidence"]["report.json"])
    assert report["eligible"]
    assert {o["case_id"]: o["status"] for o in report["observations"]} == {
        "renamed_price": "passed",
        "notebook": "passed",
        "empty": "passed",
        "missing_link": "passed",
    }
    with pytest.raises(LibraryError, match="stale"):
        activate(library, proposed, approve=True)
    with pytest.raises(LibraryError, match="Explicit approval"):
        activate(library, tested)
    assert library.published()[0].publication.version == 1
    repaired = activate(library, tested, approve=True)
    call(library, repaired, shop.base)
    stale = service.inspect_failure(library, failure)
    assert stale["category"] == "revoked" and not stale["repairable"]

    shop.page = ORIGINAL
    restored = activate(library, library.review(tool_id, 1), rollback=True)
    call(library, restored, shop.base)
    assert shop.requests == ["/catalog"] * 5
    assert failure.read_bytes() == failure_bytes
    assert library.review(tool_id, 1)["evidence"] == original["evidence"]


def test_cancel_stale_plan_and_failed_reproduction_do_not_touch_live_tool(published, shop):
    library, original = published
    tool_id = original["tool"]["id"]
    shop.page = CHANGED
    failure = call(library, original, shop.base, broken=True)
    before = failure.read_bytes()
    first = propose(library, failure, shop.base, CHANGED)
    with pytest.raises(LibraryError, match="approve"):
        check(library, first, approve=False)
    with pytest.raises(LibraryError, match="stale"):
        check(library, first, pin=digest(b"wrong plan"))
    service.cancel(library, tool_id, 2, revision=first["tool"]["revision"])
    assert library.review(tool_id, 2)["version"]["state"] == "cancelled"
    with pytest.raises(LibraryError):
        check(library, first)

    # This HTML describes the old layout. The approved version still works on it.
    second = propose(library, failure, shop.base, ORIGINAL)
    with pytest.raises(LibraryError, match="stale"):
        check(library, second, pin=first["plan_sha256"])
    with pytest.raises(LibraryError, match="did not reproduce"):
        check(library, second)
    failed = library.review(tool_id, 3)
    assert failed["version"]["state"] == "failed"
    with pytest.raises(LibraryError):
        activate(library, failed, approve=True)
    with pytest.raises(LibraryError, match="budget exhausted"):
        propose(library, failure, shop.base, CHANGED, attempt_limit=3)
    assert library.list()[0]["latest"] == 3
    assert library.published()[0].publication.version == 1
    assert failure.read_bytes() == before
    assert shop.requests == ["/catalog"]


@pytest.mark.parametrize(("status", "reason"), [(403, "denied"), (503, "temporary")])
def test_failed_navigation_is_not_a_layout_change(published, shop, status, reason):
    library, original = published
    shop.status = status
    failure = call(library, original, shop.base, broken=True)
    diagnosis = service.inspect_failure(library, failure, layout_confirmed=True)
    assert diagnosis["category"] == reason and not diagnosis["repairable"]
    with pytest.raises(LibraryError):
        propose(library, failure, shop.base, CHANGED)
    assert library.list()[0]["latest"] == 1
    assert shop.requests == ["/catalog"]


def test_fix_for_new_layout_alone_cannot_weaken_old_checks(published, shop):
    library, original = published
    shop.page = CHANGED
    failure = call(library, original, shop.base, broken=True)
    draft = propose(library, failure, shop.base, CHANGED, selector=".cost")
    with pytest.raises(LibraryError, match="Repair tests failed"):
        check(library, draft)

    # A missing link on the older layout must still be identified as a link error.
    failed = service.review(library, original["tool"]["id"], 2)
    assert failed["state"] == "failed"
    status = {c["case_id"]: c["status"] for c in failed["checks"]}
    assert status["renamed_price"] == status["notebook"] == "passed"
    assert status["missing_link"] == "failed"
    with pytest.raises(LibraryError):
        activate(library, failed, approve=True)
    assert library.published()[0].publication.version == 1
    assert shop.requests == ["/catalog", "/catalog"]


def test_renamed_results_area_needs_confirmation_and_reproduction(published, shop):
    from evaluation_site import write_candidate
    from repair_site import plan, workflow

    library, original = published
    shop.page = ORIGINAL.replace('id="results"', 'id="inventory"')
    trace = call(library, original, shop.base, broken=True)
    assert service.inspect_failure(library, trace)["category"] == "temporary"
    diagnosis = service.inspect_failure(library, trace, layout_confirmed=True)
    assert diagnosis["repairable"]
    amended = workflow(shop.base, ".price")
    amended["steps"][-1]["selector"] = "#results, #inventory"
    path = write_candidate(library.directory / "wrapper.yaml", amended)
    case = dict(
        plan(shop.base)["cases"][0], id="new_area", covers=["changed_page"], fixture_html=shop.page
    )
    fixture = path.with_suffix(".json")
    fixture.write_text(json.dumps(case))
    params = dict(revision=diagnosis["revision"], attempt_limit=1, max_seconds=60)
    with pytest.raises(LibraryError, match="Confirm"):
        service.propose(library, trace, path, fixture, confirm=False, **params)
    draft = service.propose(library, trace, path, fixture, confirm=True, **params)
    assert check(library, draft)["state"] == "tested"
    assert shop.requests == ["/catalog"] * 2
    # A new caller with today's revision still cannot publish against a revoked parent.
    tool = original["tool"]["id"]
    library.retire(tool, revision=library.list()[0]["revision"])
    with pytest.raises(LibraryError, match="stale"):
        activate(library, library.review(tool, 2), approve=True)
    assert not library.published()


def test_unapproved_product_destination_cannot_be_repaired(published, shop):
    library, original = published
    shop.page = ORIGINAL.replace(
        'href="/products/1"', 'href="https://other.example.org/products/1"'
    )
    failure = call(library, original, shop.base, broken=True)
    answer = service.inspect_failure(library, failure, layout_confirmed=True)
    assert not answer["repairable"] and answer["category"] == "denied"
    with pytest.raises(LibraryError):
        propose(library, failure, shop.base, CHANGED)
    assert shop.requests == ["/catalog"]
    assert library.list()[0]["latest"] == 1
