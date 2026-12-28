"""Exercise a builder draft with one real loopback read and paired offline examples."""

import asyncio
import json

import pytest
from test_automatic_reads import board as board
from test_feed_only_jobs import title_board as title_board
from test_feed_only_jobs import title_task

from browser_to_mcp.builder.contracts import check_task, make_candidate
from browser_to_mcp.evaluation import service
from browser_to_mcp.evaluation.models import Suite
from browser_to_mcp.replay import evaluation_fixture_digest
from browser_to_mcp.tracing import WorkflowTrace


def reviewed_plan(site, root):
    _, data = make_candidate(check_task(title_task(site))[0])
    candidate = root / "draft.yaml"
    candidate.write_bytes(data)
    plan = service.suggest_tests(data)
    cases = {case["id"]: case for case in plan["cases"]}
    assert all(case["expected"] is None for case in cases.values())
    assert "feed order" in cases["example"]["goal"]
    assert "deduplicate" in cases["duplicates"]["goal"]
    assert "Designer" not in json.dumps(plan)
    plan.update(
        mode="mixed",
        requirements_source="Show distinct role titles in feed order.",
        expectations_source="Manually prepared answers for the example board.",
    )

    def answer(*titles):
        return dict(outcome="outputs", outputs={"result": [{"title": v} for v in titles]})

    def fixture(key, roles, expected, html="<main></main>"):
        cases[key].update(
            fixture_html=html,
            fixture_feed={"data": {"roles": roles}, "total": len(roles)},
            expected=expected,
        )

    refusal = dict(outcome="error", category="permission", path="steps.result")
    cases["example"]["expected"] = answer("Designer", "Writer")
    fixture("changed", [{"name": "Editor"}, {"name": "Writer"}], answer("Editor", "Writer"))
    fixture(
        "duplicates",
        [{"name": "Writer"}, {"name": " Editor "}, {"name": " Writer"}],
        answer("Writer", "Editor"),
    )
    fixture("incomplete", [{"name": "Writer"}, {}], refusal)
    fixture("empty", [], refusal)
    fixture("denied", [{"name": "Hidden"}], refusal, "<input type=password>")
    return candidate, plan


def test_builder_draft_can_pass_independent_mixed_checks(title_board, tmp_path):
    candidate, plan = reviewed_plan(title_board, tmp_path)
    assert title_board.calls == []
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    evidence = tmp_path / "attempt"
    args = candidate, path, evidence, service.digest(path.read_bytes())
    report = asyncio.run(service.evaluate(*args))
    assert report.eligible, report.blockers
    assert service.verify_evaluation(*args) == report
    traces = [
        WorkflowTrace.model_validate_json((evidence / o.trace_file).read_bytes())
        for o in report.observations
    ]
    assert [t.metadata.feed_transport for t in traces] == ["isolated_http"] + ["fixture"] * 5
    assert [call[1] for call in title_board.calls] == ["/board", "/api?limit=25"]
    assert all(t.metadata.evaluation_fixture_sha256 for t in traces[1:])
    assert traces[4].verification["result"].inspected == 0
    assert traces[3].verification["result"].inspected is None
    assert traces[5].verification["result"].inspected is None

    # A valid hash on a different fixture cannot support these titles or the empty refusal.
    workflow = service.prepare_evaluation(candidate, path, args[-1])[0].workflow
    for index in (1, 4):
        case = Suite.model_validate(plan).cases[index]
        case.fixture_feed = {"data": {"roles": [{"name": "Unexpected"}]}, "total": 1}
        trace = traces[index]
        trace.metadata.evaluation_fixture_sha256 = evaluation_fixture_digest(
            case.fixture_html, case.feed_bytes
        )
        assert service._score(case, trace, "mixed", workflow=workflow)[0] == "failed"


@pytest.mark.parametrize("omit", ["fixture_feed", "fixture_html"])
def test_unpaired_feed_examples_stop_before_browsing(tmp_path, title_board, omit):
    candidate, plan = reviewed_plan(title_board, tmp_path)
    del plan["cases"][1][omit]
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="paired|offline page"):
        service.prepare_evaluation(candidate, path, service.digest(path.read_bytes()))
    assert title_board.calls == []


def test_over_limit_encoded_fixture_fails_before_demonstration(tmp_path, title_board):
    candidate, plan = reviewed_plan(title_board, tmp_path)
    plan["cases"][1]["fixture_feed"] = {"title": "あ" * 350_000}
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan, ensure_ascii=False))
    with pytest.raises(ValueError, match="2 MiB"):
        service.prepare_evaluation(candidate, path, service.digest(path.read_bytes()))
    assert title_board.calls == []


@pytest.mark.parametrize("blocked", ["/board", "/api?limit=25"])
def test_live_denial_stops_a_mixed_attempt(tmp_path, title_board, blocked):
    candidate, plan = reviewed_plan(title_board, tmp_path)
    title_board.fail_path, title_board.failures = blocked, [403]
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    args = candidate, path, tmp_path / "attempt", service.digest(path.read_bytes())
    report = asyncio.run(service.evaluate(*args))
    assert not report.eligible
    assert [o.status for o in report.observations] == ["blocked"] + ["untested"] * 5
    expected = ["/board"] if blocked == "/board" else ["/board", "/api?limit=25"]
    assert [call[1] for call in title_board.calls] == expected
