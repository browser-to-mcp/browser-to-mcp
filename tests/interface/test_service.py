import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from time import monotonic, time
from unittest.mock import Mock
from uuid import uuid4

import pytest
from evaluation_site import candidate, serve, suite

from browser_to_mcp.interface.service import Interface, InterfaceError
from browser_to_mcp.jobs.models import Budgets, JobError
from browser_to_mcp.jobs.store import RETENTION_SECONDS
from browser_to_mcp.jobs.worker import execute_phase
from browser_to_mcp.library.store import LibraryError
from browser_to_mcp.loader import Publication, load_workflow
from browser_to_mcp.replay import ReplayResult


def wait(service, key):
    deadline = monotonic() + 30
    event = threading.Event()
    while monotonic() < deadline:
        result = service.operation(key)
        if result["state"] not in {"queued", "running"}:
            return result
        event.wait(0.02)
    raise AssertionError("Operation did not finish")


def instance(tmp_path):
    return Interface(tmp_path / "ui", tmp_path / "jobs", tmp_path / "library", start_worker=False)


@pytest.fixture
def completed_build(tmp_path):
    app = instance(tmp_path)
    source = Path("workflows/hn_search.yaml").read_text()
    job = app.jobs.start(str(uuid4()), source, Budgets())
    job_id = job["id"]
    assert app.jobs.claim()["id"] == job_id
    asyncio.run(execute_phase(app.jobs, job_id))
    ready = app.jobs.read(job_id)
    app.jobs.answer(job_id, ready["question"]["id"], ready["revision"], "keep")
    assert app.jobs.claim()["id"] == job_id
    asyncio.run(execute_phase(app.jobs, job_id))
    assert app.jobs.read(job_id)["state"] == "completed"
    try:
        yield app, job_id
    finally:
        app.close()


@pytest.mark.parametrize("append_version", [False, True])
def test_import_retry_after_lost_response_and_expiry(
    tmp_path, completed_build, monkeypatch, append_version
):
    app, job_id = completed_build
    args = {"job_id": job_id}
    if append_version:
        original = app.library.import_draft(Path("workflows/hn_search.yaml"), origin="migration")
        args["tool_id"] = original["tool"]["id"]
    expected_version = 2 if append_version else 1

    with monkeypatch.context() as patch:
        # Review runs after the library transaction commits.
        patch.setattr(app.library, "review", Mock(side_effect=RuntimeError("Lost response")))
        with pytest.raises(RuntimeError, match="Lost response"):
            app.dispatch("import", args)

    tool = app.library.list()[0]
    assert tool["latest"] == expected_version
    app.jobs.clock = lambda: time() + RETENTION_SECONDS + 60
    app.jobs.maintain()
    with pytest.raises(JobError) as error:
        app.jobs.read(job_id)
    assert error.value.code == "not_found"
    app.close()

    restarted = instance(tmp_path)
    try:
        result = restarted.dispatch("import", args)
        assert result["tool"]["id"] == tool["id"]
        assert result["version"]["version"] == result["tool"]["latest"] == expected_version
        assert len(restarted.library.history(tool["id"])) == expected_version
    finally:
        restarted.close()


def test_failed_import_transaction_leaves_no_version_or_receipt(completed_build, monkeypatch):
    app, job_id = completed_build
    args = {"job_id": job_id}
    with monkeypatch.context() as patch:
        patch.setattr(app.library, "_audit", Mock(side_effect=RuntimeError("Write failed")))
        with pytest.raises(RuntimeError, match="Write failed"):
            app.dispatch("import", args)

    assert app.library.list() == []
    assert app.library.imported_job(job_id) is None
    assert app.dispatch("import", args)["version"]["version"] == 1


@pytest.mark.parametrize("has_old_receipt", [False, True])
def test_import_recovers_legacy_saved_version_after_job_expiry(completed_build, has_old_receipt):
    app, job_id = completed_build
    staged = app.directory / (job_id + ".candidate")
    staged.write_bytes(app.jobs.read_artifact(job_id, "draft"))
    original = app.library.import_draft(staged, origin="build job " + job_id)
    tool = original["tool"]["id"]
    if has_old_receipt:
        with app.db() as db:
            db.execute("INSERT INTO imports VALUES(?,?,?)", (job_id, tool, 1))
    app.jobs.clock = lambda: time() + RETENTION_SECONDS + 60
    app.jobs.maintain()

    assert app.dispatch("import", {"job_id": job_id}) == original
    staged.unlink()
    assert app.dispatch("import", {"job_id": job_id}) == original
    assert len(app.library.history(tool)) == 1


def test_concurrent_library_imports_share_one_job_version(completed_build):
    app, job_id = completed_build
    data = app.jobs.read_artifact(job_id, "draft")

    def import_draft():
        return app.library.import_job_draft(job_id, data)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(import_draft) for _ in range(2)]
        first, second = [future.result() for future in futures]
    assert first == second
    assert first["version"]["version"] == first["tool"]["latest"] == 1
    assert len(app.library.history(first["tool"]["id"])) == 1


def test_suggestions_are_offline_and_cannot_approve_themselves(completed_build):
    app, job_id = completed_build
    review = app.dispatch("import", {"job_id": job_id})
    args = dict(tool_id=review["tool"]["id"], version=1, candidate_sha256=review["version"]["sha"])
    with pytest.raises(InterfaceError, match="current draft"):
        app.dispatch("suggest-tests", args | {"candidate_sha256": "old"})
    plan = app.dispatch("suggest-tests", args)
    assert plan["proposed_for"]["candidate_sha256"] == args["candidate_sha256"]
    assert all(case["expected"] is None for case in plan["cases"])
    with pytest.raises(InterfaceError, match="explicitly approve"):
        app.dispatch("evaluate", args | {"suite": plan})
    with pytest.raises(InterfaceError, match="Inconclusive"):
        app.dispatch("evaluate", args | {"suite": plan, "approved_plan": True})
    assert not app.status()["operations"] and not app.library.published()


def test_publish_rejects_untested_and_failed_versions(tmp_path):
    with serve() as site:
        source = tmp_path / "input.candidate"
        import yaml

        source.write_text(yaml.safe_dump(candidate(site.base)))
        app = instance(tmp_path)
        try:
            review = app.library.import_draft(source, origin="test")
            args = dict(
                tool_id=review["tool"]["id"],
                version=1,
                revision=review["tool"]["revision"],
                candidate_sha256=review["version"]["sha"],
                approve=True,
            )
            with pytest.raises(LibraryError, match="passing evidence"):
                app.dispatch("publish", args)
            plan = suite(site.base)
            plan["cases"][0]["expected"]["outputs"]["products"][0]["price_text"] = "WRONG"
            attempt = app.dispatch(
                "evaluate",
                dict(
                    tool_id=args["tool_id"],
                    version=1,
                    suite=plan,
                    approved_plan=True,
                    request_key=str(uuid4()),
                ),
            )
            result = wait(app, attempt["operation_id"])
            assert result["state"] == "completed"
            assert not result["result"]["report"]["eligible"]
            current = app.library.review(args["tool_id"], 1)
            assert current["version"]["state"] == "failed"
            args["revision"] = current["tool"]["revision"]
            with pytest.raises(LibraryError, match="passing evidence"):
                app.dispatch("publish", args)
            assert not app.library.published()
        finally:
            app.close()


def test_dashboard_plan_pins_and_errors_before_queueing(tmp_path):
    app = instance(tmp_path)
    try:
        review = app.library.import_draft(Path("workflows/hn_search.yaml"), origin="test")
        plan = suite("https://catalog.example")
        args = dict(
            tool_id=review["tool"]["id"],
            version=1,
            candidate_sha256=review["version"]["sha"],
            revision=review["tool"]["revision"],
            suite=plan,
            approved_plan=True,
            request_key=str(uuid4()),
        )
        for changed in ({"candidate_sha256": "old"}, {"revision": 0}):
            with pytest.raises(InterfaceError, match="review changed"):
                app.dispatch("evaluate", args | changed)
        plan["cases"][0]["expected"] = {"outcome": "private-value"}
        with pytest.raises(InterfaceError, match="case 1") as error:
            app.dispatch("evaluate", args)
        assert "private-value" not in str(error.value)
        assert not app.status()["operations"] and not app.library.published()
    finally:
        app.close()


def test_dashboard_rechecks_the_draft_before_any_website_read(tmp_path, monkeypatch):
    app = instance(tmp_path)
    source = Path("workflows/hn_search.yaml")
    candidate = app._candidate
    reads = Mock(side_effect=AssertionError("A stale draft must stay offline"))
    monkeypatch.setattr("browser_to_mcp.interface.service.evaluate", reads)

    def newer_version(tool, version, root):
        app.library.import_draft(source, origin="other tab", tool_id=tool)
        return candidate(tool, version, root)

    monkeypatch.setattr(app, "_candidate", newer_version)
    try:
        review = app.library.import_draft(source, origin="test")
        args = dict(
            tool_id=review["tool"]["id"],
            version=1,
            candidate_sha256=review["version"]["sha"],
            revision=review["tool"]["revision"],
            suite=suite("https://catalog.example"),
            approved_plan=True,
            request_key=str(uuid4()),
        )
        receipt = app.dispatch("evaluate", args)
        result = wait(app, receipt["operation_id"])
        assert result["state"] == "failed" and "changed before testing" in result["error"]
        assert app.dispatch("evaluate", args) == receipt
        assert not app.library.published()
        reads.assert_not_called()
    finally:
        app.close()


def test_cancel_operation_and_restart_do_not_repeat_work(tmp_path):
    app = instance(tmp_path)
    started = threading.Event()
    closed = threading.Event()

    async def long(key):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    args = {"request_key": str(uuid4())}
    attempt = app._start("test", args, lambda: long)
    assert started.wait(5)
    assert app._start("test", args, lambda: long) == attempt
    with pytest.raises(InterfaceError, match="different operation"):
        app._start("another", args, lambda: long)
    app.dispatch("cancel-operation", attempt)
    assert closed.wait(5)
    assert wait(app, attempt["operation_id"])["state"] == "cancelled"
    app.close()
    app = instance(tmp_path)
    try:
        assert app.operation(attempt["operation_id"])["state"] == "cancelled"
        assert app._start("test", args, lambda: long) == attempt
        assert app.operation(attempt["operation_id"])["state"] == "cancelled"
    finally:
        app.close()


def test_queued_build_cancellation_and_status_reads_do_not_restart(tmp_path):
    import yaml

    app = instance(tmp_path)
    try:
        job = app.jobs.start(
            str(uuid4()), yaml.safe_dump(candidate("http://127.0.0.1:1")), Budgets()
        )
        for _ in range(3):
            assert app.dispatch("status", {})["jobs"][0]["id"] == job["id"]
        app.dispatch("cancel", {"job_id": job["id"]})
        assert app.dispatch("status", {})["jobs"][0]["state"] == "cancelled"
        assert len(app.status()["jobs"]) == 1
        assert not app.status()["tools"]
    finally:
        app.close()


def test_unreviewed_plan_and_unpublished_run_refused(tmp_path):
    app = instance(tmp_path)
    try:
        with pytest.raises(InterfaceError, match="explicitly approve"):
            app.dispatch("evaluate", {"approved_plan": False})
        with pytest.raises(InterfaceError, match="No approved version"):
            app.dispatch("run", {"tool_id": uuid4().hex, "inputs": {}, "request_key": str(uuid4())})
        assert app.status()["operations"] == []
    finally:
        app.close()


@pytest.fixture
def local_run(tmp_path, monkeypatch):
    app = instance(tmp_path)
    loaded = load_workflow(Path("workflows/hn_search.yaml"))
    tool_id = uuid4().hex
    first = replace(loaded, publication=Publication(tool_id, 1, "sha256:" + "1" * 64))
    runs = []

    async def replay(workflow, inputs, traces, timeout, *, draft_preview=False):
        assert draft_preview is False
        runs.append(workflow.publication)
        return ReplayResult(
            workflow=workflow.workflow.name,
            manifest_digest=workflow.manifest_digest,
            outputs={"results": "Local result"},
            actions=(),
            duration_seconds=0.0,
            trace_path=None,
        )

    monkeypatch.setattr("browser_to_mcp.interface.service.replay_workflow", replay)
    args = {
        "tool_id": tool_id,
        "version": 1,
        "candidate_sha256": first.publication.candidate_sha256,
        "inputs": {"query": "example"},
        "request_key": str(uuid4()),
    }
    try:
        yield app, first, args, runs
    finally:
        app.close()


@pytest.mark.parametrize("change", ["version", "digest"])
def test_run_refuses_a_stale_form_before_queueing(local_run, monkeypatch, change):
    app, first, args, runs = local_run
    publication = replace(first.publication, candidate_sha256="sha256:" + "2" * 64)
    if change == "version":
        publication = replace(first.publication, version=2)
        args = {**args, "candidate_sha256": publication.candidate_sha256}
    current = replace(first, publication=publication)
    monkeypatch.setattr(app.library, "published", lambda: (current,))

    with pytest.raises(InterfaceError, match="Reopen the Run form"):
        app.dispatch("run", args)

    assert not app.status()["operations"]
    assert not runs


def test_run_retry_returns_saved_receipt_after_retirement(local_run, monkeypatch):
    app, first, args, runs = local_run
    monkeypatch.setattr(app.library, "published", lambda: (first,))
    receipt = app.dispatch("run", args)
    result = wait(app, receipt["operation_id"])
    assert result["state"] == "completed"
    assert result["result"]["publication"]["version"] == 1
    assert runs == [first.publication]

    monkeypatch.setattr(app.library, "published", lambda: ())
    assert app.dispatch("run", args) == receipt
    with pytest.raises(InterfaceError, match="different operation"):
        app.dispatch("run", {**args, "inputs": {"query": "changed"}})
    assert len(app.status()["operations"]) == 1
    assert runs == [first.publication]


def test_shutdown_cancels_resources_and_next_start_marks_unfinished_records(tmp_path):
    app = instance(tmp_path)
    key = uuid4().hex
    with app.db() as db:
        db.execute(
            "INSERT INTO operations VALUES(?,?,?,?,?,?,?)",
            (key, str(uuid4()), "hash", "run", "running", None, None),
        )
    app.close()
    app = instance(tmp_path)
    try:
        assert app.operation(key)["state"] == "interrupted"
        assert app.operation(key)["error"]
    finally:
        app.close()


def test_status_releases_listing_lock_before_reading_each_job(tmp_path, monkeypatch):
    import sqlite3

    import yaml

    app = instance(tmp_path)
    try:
        for _ in range(3):
            app.jobs.start(str(uuid4()), yaml.safe_dump(candidate("http://127.0.0.1:1")), Budgets())
        read = app.jobs.read

        def read_while_worker_commits(job_id):
            # A worker must be able to commit between the listing and individual reads.
            with sqlite3.connect(app.jobs.database, timeout=0.05) as writer:
                writer.execute("UPDATE jobs SET updated=updated WHERE id=?", (job_id,))
            return read(job_id)

        monkeypatch.setattr(app.jobs, "read", read_while_worker_commits)
        assert len(app.status()["jobs"]) == 3
    finally:
        app.close()


def test_locate_build_finds_original_version_after_restart(tmp_path):
    job_id = str(uuid4())
    source = Path("workflows/hn_search.yaml").read_bytes()
    app = instance(tmp_path)
    try:
        first = app.library.import_job_draft(job_id, source)
        tool_id = first["tool"]["id"]
        app.library.import_job_draft(str(uuid4()), source, tool_id=tool_id)
    finally:
        app.close()
    app = instance(tmp_path)
    try:
        result = app.dispatch("locate-build", {"job_id": job_id})
        assert result == {"tool_id": tool_id, "version": 1}
        assert app.library.list()[0]["latest"] == 2
        assert not app.library.published() and not app.status()["operations"]
    finally:
        app.close()


def test_locate_build_cannot_import_or_start_a_read(tmp_path):
    app = instance(tmp_path)
    try:
        source = Path("workflows/hn_search.yaml").read_text()
        job = app.jobs.start(str(uuid4()), source, Budgets())
        result = app.dispatch("locate-build", {"job_id": job["id"]})
        assert result == {"job_id": job["id"], "state": job["state"]}
        with pytest.raises(JobError):
            app.dispatch("locate-build", {"job_id": str(uuid4())})
        assert not app.library.list() and not app.status()["operations"]
    finally:
        app.close()
