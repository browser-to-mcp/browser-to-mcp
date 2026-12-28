"""Approve only the ordered titles that a controlled page and feed returned."""

import asyncio
import json
import shutil
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from evaluation_site import write_candidate

from browser_to_mcp import listing_reads
from browser_to_mcp.evaluation.models import Case, Suite
from browser_to_mcp.evaluation.service import (
    _coverage_blockers,
    _score,
    digest,
    evaluate,
    verify_evaluation,
)
from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.jobs.models import JobError
from browser_to_mcp.library.store import Library, LibraryError
from browser_to_mcp.replay import WorkflowExecutionError, replay_workflow
from browser_to_mcp.tracing import WorkflowTrace


def draft(profile):
    step = dict(
        timeout_seconds=10, risk="read_only", retry="none", idempotency="safe", confirmation="never"
    )
    return dict(
        name="read_titles",
        description="Read distinct titles in feed order.",
        version=1,
        risk="read_only",
        manifest={"version": 1},
        permissions=dict(allowed_domains=["127.0.0.1"], read_profile=profile.key, feed_only=True),
        inputs={},
        steps=[
            dict(step, id="open", action="goto", url=profile.page),
            dict(
                step,
                id="titles",
                action="extract_records",
                selector="main",
                record=dict(
                    rows="article",
                    fields={"title": {"selector": ".title"}},
                    unique_by="title",
                    duplicates="deduplicate",
                ),
            ),
        ],
        outputs=dict(
            titles=dict(
                type="array",
                items=dict(type="object", properties={"title": {"type": "string"}}),
                max_items=10,
            )
        ),
        success=[dict(id="checked", field="titles", assertion="output_not_empty")],
    )


def plan():
    def titles(*values):
        return dict(outcome="outputs", outputs={"titles": [{"title": v} for v in values]})

    def refused(step):
        return dict(outcome="error", category="permission", path=f"steps.{step}")

    return dict(
        name="Board checks",
        requirements_source="Read one copy of each title in first-seen order.",
        expectations_source="Reviewer-written answers for the test snapshots.",
        mode="controlled",
        not_applicable={
            tag: "One batch, no inputs."
            for tag in ("changed_inputs", "combined_filters", "invalid_input", "multiple_pages")
        },
        cases=[
            dict(id=name, covers=[tag], inputs={}, expected=answer)
            for name, tag, answer in [
                ("shown", "demonstration", titles("Team Lead", "Designer")),
                ("updated", "changed_page", titles("Writer", "Team Lead")),
                ("empty", "zero_results", refused("titles")),
                ("missing_title", "changed_page", refused("titles")),
                ("cut_off", "changed_page", refused("titles")),
                ("blocked_feed", "changed_page", refused("titles")),
                ("denied", "changed_page", refused("open")),
            ]
        ],
    )


@pytest.fixture(scope="module")
def evaluated(tmp_path_factory):
    # Serve one new snapshot per navigation. The page has no visible job cards.
    feeds = [
        (200, b'{"jobs":[{"role":" Team  Lead "},{"role":"Designer"},{"role":"Team Lead"}]}'),
        (200, b'{"jobs":[{"role":"Writer"},{"role":"Team Lead"}]}'),
        (200, b'{"jobs":[]}'),
        (200, b'{"jobs":[{"role":"Developer"},{}]}'),
        (200, b'{"jobs":[{"role":"Writer"},'),
        (403, b'{"jobs":[]}'),
    ]
    visits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            visits.append(self.path)
            index = visits.count("/board") - 1
            if self.path == "/board":
                self.send_response(200 if index < len(feeds) else 403)
                mime, body = "text/html", b"<main></main>"
            elif self.path == "/feed" and 0 <= index < len(feeds):
                status, body = feeds[index]
                self.send_response(status)
                mime = "application/json"
            else:
                return self.send_error(404)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    root = tmp_path_factory.mktemp("feed-order")
    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
        pytest.MonkeyPatch.context() as m,
    ):
        base = f"http://127.0.0.1:{server.server_port}"
        profile = listing_reads.Profile(
            "board",
            base + "/board",
            (listing_reads.Read(base + "/feed", "fetch"),),
            ("jobs",),
            "role",
            10,
            ".title",
        )
        m.setattr(listing_reads, "PROFILES", (profile,))
        candidate = write_candidate(root / "draft.yaml", draft(profile))
        suite = root / "plan.json"
        suite.write_text(json.dumps(plan()))
        args = (candidate, suite, root / "attempt", digest(suite.read_bytes()))
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            report = asyncio.run(evaluate(*args))
        finally:
            server.shutdown()
            thread.join(timeout=2)
        assert visits == ["/board", "/feed"] * len(feeds) + ["/board"]
        assert report.eligible, [(o.case_id, o.status, o.reason) for o in report.observations]
        yield args, report, profile


def test_correct_titles_verify_in_feed_order_with_partial_coverage(evaluated):
    args, report, _ = evaluated
    _, _, directory, _ = args
    assert verify_evaluation(*args) == report
    assert report.verification_scope == "feed_order"
    assert listing_reads.FEED_SCOPE in (directory / "report.md").read_text()
    assert [o.outcome for o in report.observations] == ["outputs"] * 2 + ["error"] * 5
    trace = json.loads((directory / report.observations[0].trace_file).read_text())
    proof = trace["verification"]["titles"]
    assert (proof["scope"], proof["evidence"], proof["stop_reason"]) == (
        "feed",
        "feed_order",
        "feed_only",
    )
    assert proof["request_satisfied"] is False and proof["source_exhausted"] is None
    assert (proof["inspected"], proof["returned"]) == (3, 2)


def test_review_and_publish_only_the_tested_feed_version(evaluated, tmp_path, monkeypatch):
    (candidate, _, directory, pin), report, profile = evaluated
    library = Library(tmp_path / "library")
    tool = library.import_draft(candidate, origin="controlled board")["tool"]["id"]
    review = library.attach_tests(tool, 1, directory, pin)
    assert review["feed_notice"] == listing_reads.feed_notice("deduplicate")
    scope = review["evaluation_scope"].lower()
    assert "feed order" in scope and "partial" in scope
    assert review["version"]["state"] == "tested" and not library.published()
    kwargs = dict(revision=review["tool"]["revision"], candidate_sha256=review["version"]["sha"])
    with pytest.raises(LibraryError, match="Explicit approval"):
        library.activate(tool, 1, **kwargs)
    assert not library.published()

    library.activate(tool, 1, approve=True, **kwargs)
    reopened = Library(tmp_path / "library")
    (published,) = reopened.published()
    assert published.publication.version == 1
    assert published.publication.candidate_sha256 == report.candidate_sha256
    assert published.manifest_digest == report.manifest_digest
    assert published.workflow.permissions.read_profile == profile.key

    changed = write_candidate(tmp_path / "changed.yaml", draft(profile) | {"description": "Edited"})
    reopened.import_draft(changed, origin="revised", tool_id=tool)
    rejected = reopened.attach_tests(tool, 2, directory, pin)
    assert rejected["version"]["state"] == "failed"
    with pytest.raises(LibraryError, match="passing evidence"):
        reopened.activate(
            tool,
            2,
            approve=True,
            revision=rejected["tool"]["revision"],
            candidate_sha256=rejected["version"]["sha"],
        )
    assert reopened.published() == (published,)

    monkeypatch.setattr(listing_reads, "PROFILES", (replace(profile, title="different"),))
    with pytest.raises(JobError) as error:
        reopened.published()
    assert error.value.code == "invalid_candidate"


@pytest.mark.parametrize("case_id", ["blocked_feed", "cut_off", "missing_title"])
def test_a_refused_feed_does_not_prove_zero_results(evaluated, case_id):
    (candidate, _, directory, _), report, _ = evaluated
    loaded, _ = check_candidate(candidate.read_text())
    modified = plan()
    modified["cases"] = [c for c in modified["cases"] if c["id"] != "empty"]
    next(c for c in modified["cases"] if c["id"] == case_id)["covers"] = ["zero_results"]
    suite = Suite.model_validate(modified)
    case = next(c for c in suite.cases if "zero_results" in c.covers)
    observation = next(o for o in report.observations if o.case_id == case_id)
    trace = WorkflowTrace.model_validate_json((directory / observation.trace_file).read_bytes())
    assert _score(case, trace, "controlled", workflow=loaded.workflow)[0] == "failed"


@pytest.mark.parametrize("case_id", ["blocked_feed", "denied"])
def test_a_live_denial_cannot_pass_as_a_controlled_refusal(evaluated, case_id):
    (candidate, suite, directory, _), report, _ = evaluated
    loaded, _ = check_candidate(candidate.read_text())
    cases = Suite.model_validate_json(suite.read_bytes()).cases
    case = next(c for c in cases if c.id == case_id)
    observation = next(o for o in report.observations if o.case_id == case_id)
    trace = WorkflowTrace.model_validate_json((directory / observation.trace_file).read_bytes())
    for mode in ("live", "mixed"):
        assert _score(case, trace, mode, workflow=loaded.workflow)[0] == "blocked"


def test_recheck_rejects_a_report_that_hides_partial_scope(evaluated, tmp_path):
    (candidate, suite, source, pin), _, _ = evaluated
    directory = shutil.copytree(source, tmp_path / "attempt")
    path = directory / "report.json"
    report = json.loads(path.read_text())
    del report["verification_scope"]
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="different candidate or test plan"):
        verify_evaluation(candidate, suite, directory, pin)


@pytest.mark.parametrize(
    "change",
    ["wrong_order", "missing_row", "no_proof", "no_assertion", "no_action", "wrong_transport"],
)
def test_recheck_rejects_an_edited_trace_even_with_a_fresh_hash(evaluated, tmp_path, change):
    (candidate, suite, source, pin), _, _ = evaluated
    directory = shutil.copytree(source, tmp_path / "attempt")
    report_path = directory / "report.json"
    report = json.loads(report_path.read_text())
    observation = report["observations"][0]
    path = directory / observation["trace_file"]
    trace = json.loads(path.read_text())
    if change == "wrong_order":
        trace["outputs"]["titles"].reverse()
    elif change == "missing_row":
        trace["outputs"]["titles"].pop()
        trace["verification"]["titles"].update(returned=1, unique_records=1)
    elif change == "no_proof":
        trace.pop("verification")
    elif change == "no_action":
        trace["actions"].pop()
    elif change == "no_assertion":
        trace["assertions"].clear()
    elif change == "wrong_transport":
        trace["metadata"]["feed_transport"] = "fixture"
    path.write_text(json.dumps(trace))
    observation["trace_sha256"] = digest(path.read_bytes())
    report_path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="actual outcome"):
        verify_evaluation(candidate, suite, directory, pin)


def test_changed_expected_titles_cannot_reuse_approval(evaluated, tmp_path):
    (candidate, _, directory, pin), _, _ = evaluated
    changed = plan()
    changed["cases"][0]["expected"]["outputs"]["titles"].reverse()
    path = tmp_path / "different.json"
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="approved plan hash"):
        verify_evaluation(candidate, path, directory, pin)
    with pytest.raises(ValueError, match="retained candidate or test plan"):
        verify_evaluation(candidate, path, directory, digest(path.read_bytes()))


@pytest.mark.parametrize(
    "change",
    [
        dict(stage="preview", evidence="preview_only"),
        dict(evidence="unknown"),
        dict(stop_reason="blocked", evidence="validated_rows"),
        dict(stop_reason="record_limit", evidence="limit"),
        dict(inspected=11, valid_matches=11),
        dict(valid_matches=1),
        dict(request_satisfied=True),
        dict(source_exhausted=True),
        dict(conflicts=1),
    ],
)
def test_matching_answers_alone_never_override_invalid_feed_evidence(evaluated, change):
    (candidate, suite, root, _), report, _ = evaluated
    workflow = check_candidate(candidate.read_text())[0].workflow
    case = Suite.model_validate_json(suite.read_bytes()).cases[0]
    trace = WorkflowTrace.model_validate_json(
        (root / report.observations[0].trace_file).read_bytes()
    )
    assert trace.outputs == case.expected.outputs
    assert _score(case, trace, "controlled")[0] == "failed"
    trace.verification["titles"] = trace.verification["titles"].model_copy(update=change)
    assert _score(case, trace, "controlled", workflow=workflow)[0] == "failed"


def test_repeated_example_and_refusals_cannot_prove_a_changed_list(evaluated):
    (candidate, suite, _, _), report, _ = evaluated
    workflow = check_candidate(candidate.read_text())[0].workflow
    cases = Suite.model_validate_json(suite.read_bytes())
    cases.cases[1].expected = cases.cases[0].expected
    assert any(
        "different title list" in line
        for line in _coverage_blockers(workflow, cases, report.observations)
    )


@pytest.mark.parametrize("rule", ["keep", "reject"])
def test_manual_duplicate_policy_is_respected(evaluated, tmp_path, rule):
    _, _, profile = evaluated
    raw = draft(profile)
    record = raw["steps"][-1]["record"]
    record.pop("unique_by")
    record["duplicates"] = rule
    loaded = check_candidate(json.dumps(raw))[0]
    case = Case(
        id="repeated",
        covers=["changed_page"],
        inputs={},
        fixture_html="<main></main>",
        fixture_feed={"jobs": [{"role": "Writer"}, {"role": " Writer "}]},
        expected=(
            dict(outcome="outputs", outputs={"titles": [{"title": "Writer"}, {"title": "Writer"}]})
            if rule == "keep"
            else dict(outcome="error", category="assertion", path="outputs.titles.1")
        ),
    )
    try:
        asyncio.run(
            replay_workflow(
                loaded,
                [],
                tmp_path,
                evaluation_html=case.fixture_html,
                evaluation_feed=case.feed_bytes,
            )
        )
    except WorkflowExecutionError:
        assert rule == "reject"
    (path,) = tmp_path.glob("*.json")
    trace = WorkflowTrace.model_validate_json(path.read_bytes())
    assert _score(case, trace, "mixed", workflow=loaded.workflow)[0] == "passed"
