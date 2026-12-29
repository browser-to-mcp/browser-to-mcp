"""Exercise the stop conditions without opening a browser or sleeping."""

import asyncio
import json
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from evaluation_site import write_candidate
from repair_site import CHANGED, activate, check, plan, propose, workflow
from test_repair_diagnosis import trace

from browser_to_mcp.evaluation import service as evaluation
from browser_to_mcp.library import store
from browser_to_mcp.repair import checks, service

BASE = "http://127.0.0.1:47244"


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"skip_reason": "Sample unavailable"}, "untested"),
        ({"blocked_reason": "Access unavailable"}, "blocked"),
        ({"inputs": {"unexpected": True}}, "failed"),
    ],
)
@pytest.mark.parametrize("strict", [True, False])
def test_preflight_failure_stops_only_strict_replays(tmp_path, monkeypatch, change, status, strict):
    candidate = write_candidate(tmp_path / "candidate.yaml", workflow(BASE, ".price"))
    suite = plan(BASE)
    demo = suite["cases"][0]
    # An expected refusal passes without a browser. The next case cannot pass.
    refusal = dict(
        demo,
        id="refusal",
        inputs={"unexpected": True},
        expected=dict(outcome="error", category="input", path="inputs"),
    )
    suite["cases"][:0] = [refusal, dict(demo, id="optional", required=False, **change)]
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(suite))
    evidence = tmp_path / "evidence"
    replay = AsyncMock(side_effect=RuntimeError("reached the next replay"))
    monkeypatch.setattr(evaluation, "replay_workflow", replay)
    run = evaluation.evaluate(
        candidate, path, evidence, evaluation.digest(path.read_bytes()), stop_on_failure=strict
    )
    if strict:
        report = asyncio.run(run)
        replay.assert_not_awaited()
        assert not report.eligible
        assert [o.status for o in report.observations] == [
            "passed",
            status,
            "untested",
            "untested",
            "untested",
        ]
        assert not any((evidence / "traces").iterdir())
    else:
        with pytest.raises(RuntimeError, match="reached the next replay"):
            asyncio.run(run)
        replay.assert_awaited_once()


@pytest.fixture
def pending_repair(tmp_path, monkeypatch):
    # Use real transactions and version checks with stand-ins for browser evidence.
    library = store.Library(tmp_path / "library")
    source = write_candidate(tmp_path / "original.yaml", workflow(BASE, ".price"))
    original = library.import_draft(source, origin="Test catalog")
    tool = original["tool"]["id"]
    answers = json.dumps(plan(BASE))
    evidence = json.dumps({"plan.json": answers, "report.json": '{"observations": []}'})
    monkeypatch.setattr(store, "snapshot", lambda _: evidence)
    monkeypatch.setattr(store, "verify", lambda *_: SimpleNamespace(observations=[]))
    monkeypatch.setattr(service, "verify", store.verify)
    monkeypatch.setattr(checks, "verify", store.verify)
    tested = library.attach_tests(tool, 1, tmp_path, evaluation.digest(answers.encode()))
    live = activate(library, tested, approve=True)
    failure = trace()
    failure.metadata.workflow_name = live["tool"]["name"]
    failure.metadata.manifest_digest = live["version"]["manifest"]
    failure.metadata.publication = asdict(library.published()[0].publication)
    path = tmp_path / "trace.json"
    path.write_text(failure.model_dump_json())
    draft = propose(library, path, BASE, CHANGED, attempt_limit=1)
    monkeypatch.setattr(checks, "_reproduce", AsyncMock())
    return library, draft


def expire(monkeypatch, draft):
    loop = asyncio.get_running_loop()
    now = loop.time
    monkeypatch.setattr(loop, "time", lambda: now() + draft["budget"]["max_seconds"] + 1)


def test_on_time_evidence_still_needs_explicit_publication(pending_repair, monkeypatch):
    library, draft = pending_repair
    monkeypatch.setattr(checks, "evaluate", AsyncMock())
    monkeypatch.setattr(checks, "snapshot", store.snapshot)
    completed = check(library, draft)
    assert completed["state"] == "tested"
    assert library.published()[0].publication.version == 1
    activate(library, completed, approve=True)
    assert library.published()[0].publication.version == 2


def test_deadline_during_evidence_verification_rolls_back_pass(pending_repair, monkeypatch):
    library, draft = pending_repair
    tool = draft["tool"]["id"]
    monkeypatch.setattr(checks, "evaluate", AsyncMock())
    monkeypatch.setattr(checks, "snapshot", store.snapshot)
    record = library._record_tests

    def delayed_record(*args, **kwargs):
        state = record(*args, **kwargs)
        assert state == "tested"
        expire(monkeypatch, draft)
        return state

    monkeypatch.setattr(library, "_record_tests", delayed_record)
    with pytest.raises(store.LibraryError, match="time limit"):
        check(library, draft)
    failed = library.review(tool, 2)
    assert failed["version"]["state"] == "failed"
    assert failed["evidence"] is None
    with pytest.raises(store.LibraryError, match="passing evidence"):
        activate(library, failed, approve=True)
    assert library.published()[0].publication.version == 1
    with pytest.raises(store.LibraryError, match="stale"):
        check(library, draft)


@pytest.mark.parametrize("stop", ["cancelled", "time limit"])
def test_stop_between_fixture_and_website_prevents_next_read(pending_repair, monkeypatch, stop):
    library, draft = pending_repair
    tool = draft["tool"]["id"]
    replayed = []

    async def replay(_loaded, _pairs, folder, _timeout, **kwargs):
        replayed.append(kwargs.get("evaluation_html"))
        if len(replayed) > 1:
            raise AssertionError("Started a replay after the attempt stopped")
        path = folder / ("a" * 32 + ".json")
        path.write_text(trace().model_dump_json())
        return SimpleNamespace(trace_path=path, trace_error=None)

    def score(*args, **kwargs):
        if stop == "cancelled":
            service.cancel(
                store.Library(library.directory), tool, 2, revision=draft["tool"]["revision"]
            )
        else:
            expire(monkeypatch, draft)
        return "passed", "Simulated offline fixture"

    monkeypatch.setattr(evaluation, "replay_workflow", replay)
    monkeypatch.setattr(evaluation, "_score", score)
    with pytest.raises(store.LibraryError, match=stop):
        check(library, draft)
    assert replayed == [CHANGED]
    expected = "cancelled" if stop == "cancelled" else "failed"
    assert library.review(tool, 2)["version"]["state"] == expected
    assert library.published()[0].publication.version == 1
