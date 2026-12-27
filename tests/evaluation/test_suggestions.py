"""Answer-free plans and independent evidence for local, invented catalogs."""

import asyncio
import json
from pathlib import Path

import pytest
from evaluation_site import candidate, suite, write_candidate

from browser_to_mcp.cli import run
from browser_to_mcp.evaluation import service
from browser_to_mcp.evaluation.models import COVERAGE
from browser_to_mcp.verification.accuracy import difference


def draft(tmp_path, site, *, constant=False):
    source = candidate(site.base)
    if constant:
        source["steps"][0]["url"] = site.base + "/catalog?q=notebook&color=all"
    path = write_candidate(tmp_path / "draft.yaml", source)
    suggestion = service.suggest_tests(path.read_bytes())
    plan = suite(site.base) | {"proposed_for": suggestion["proposed_for"]}
    return path, plan


def attempt(path, plan):
    file = path.with_name("plan.json")
    file.write_text(json.dumps(plan))
    return path, file, path.with_name("attempt"), service.digest(file.read_bytes())


def test_offline_suggestions_are_not_evidence(evaluation_site, tmp_path, capsys):
    path, _ = draft(tmp_path, evaluation_site)
    assert run(["suggest-tests", str(path)]) == 0
    proposal = json.loads(capsys.readouterr().out)
    assert proposal["proposed_for"]["candidate_sha256"] == service.digest(path.read_bytes())
    assert proposal["mode"] is None and not proposal["expectations_source"]
    assert proposal["timeout_seconds"] == 30 and proposal["wall_seconds"] == 300
    cases = {c["id"]: c for c in proposal["cases"]}
    assert {tag for case in cases.values() for tag in case["covers"]} == set(COVERAGE)
    assert {"duplicates", "incomplete", "malformed", "changed", "boundary"} <= cases.keys()
    assert all(c["expected"] is None for c in cases.values())
    assert "deduplicate by product_url" in cases["duplicates"]["goal"]
    assert "price_text" in cases["example"]["goal"]
    assert "Blue Notebook" not in json.dumps(proposal)
    _, file, directory, pin = attempt(path, proposal)
    assert (
        run(
            [
                "evaluate",
                str(path),
                str(file),
                "--suite-sha256",
                pin,
                "--evidence-dir",
                str(directory),
            ]
        )
        == 2
    )
    assert json.loads(capsys.readouterr().err)["status"] == "inconclusive"
    assert not directory.exists() and not evaluation_site.hits


@pytest.mark.parametrize(
    "change", ["draft", "plan", "removed", "version", "source", "repeat", "input"]
)
def test_inconclusive_before_browsing(tmp_path, evaluation_site, change):
    path, plan = draft(tmp_path, evaluation_site)
    if change == "version":
        plan["proposed_for"]["workflow_version"] += 1
    if change == "source":
        plan["expectations_source"] = ""
    if change == "repeat":
        plan["cases"][-1]["inputs"] = plan["cases"][0]["inputs"]
    if change == "input":
        plan["cases"][0]["inputs"]["query"] = None
    _, file, _, pin = attempt(path, plan)
    if change == "plan":
        file.write_text(file.read_text().replace("12.50", "12.99"))
    if change == "removed":
        file.unlink()
    if change == "draft":
        path.write_text(path.read_text().replace(".price", ".cost"))
    with pytest.raises(service.ReviewRequired, match="Inconclusive"):
        service.prepare_evaluation(path, file, pin)
    assert not evaluation_site.hits


def test_constant_preview_fails_fresh_inputs(tmp_path, evaluation_site):
    args = attempt(*draft(tmp_path, evaluation_site, constant=True))
    report = asyncio.run(service.evaluate(*args))
    assert not report.eligible
    statuses = {o.case_id: o.status for o in report.observations}
    assert statuses["shown"] == "passed"
    assert statuses["query_changed"] == statuses["color_changed"] == "failed"
    with pytest.raises(ValueError, match="Required checks"):
        service.verify_evaluation(*args)


def test_answer_edit_during_run_stops_replay(tmp_path, evaluation_site, monkeypatch):
    args = attempt(*draft(tmp_path, evaluation_site))
    _, file, directory, _ = args
    replay = service.replay_workflow

    async def change_answers(*args, **kwargs):
        result = await replay(*args, **kwargs)
        file.write_text(file.read_text().replace("12.50", "12.99"))
        return result

    monkeypatch.setattr(service, "replay_workflow", change_answers)
    report = asyncio.run(service.evaluate(*args))
    assert not report.eligible and all(o.status == "inconclusive" for o in report.observations)
    assert sum(bool(o.trace_file) for o in report.observations) == 1
    assert "12.99" not in (directory / "plan.json").read_text()
    assert not any("q=red" in url for url in evaluation_site.hits)


def test_exact_values_are_not_interchangeable():
    expected = [{"price": "£0.00", "stock": 0, "available": False}, {"price": "£1.00"}]
    for change in ({"price": "$0.00"}, {"stock": False}, {"available": 0}):
        assert difference([expected[0] | change, expected[1]], expected)
    for rows in (expected[:1], expected[::-1], [expected[0], {}], expected * 2):
        assert difference(rows, expected)


def test_suggestions_observe_declared_page_limit_without_running_it():
    plan = service.suggest_tests(Path("examples/catalog/clothing.yaml").read_bytes())
    cases = {case["id"]: case for case in plan["cases"]}
    assert cases["example"]["inputs"] == {"max_pages": 1}
    assert cases["unseen_1"]["inputs"] == {"max_pages": 2}
    assert cases["limit_1"]["inputs"] == {"max_pages": 20}
    assert cases["pages"]["inputs"] == {"max_pages": 2}


def test_offline_suggestions_reject_sensitive_record_fields():
    with pytest.raises(ValueError, match="public inputs and outputs only"):
        service.suggest_tests(Path("examples/records/catalog.yaml").read_bytes())
