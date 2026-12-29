"""Bound each approved check to one draft, one publication and one independent plan."""

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from browser_to_mcp.evaluation.service import digest, evaluate, prepare_evaluation, read_json
from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.library.store import LibraryError, snapshot, verify
from browser_to_mcp.loader import LoadedWorkflow
from browser_to_mcp.replay import WorkflowExecutionError, replay_workflow
from browser_to_mcp.tracing import WorkflowTrace

from .contract import repair_plan, review_change
from .diagnosis import diagnose
from .service import STALE, _repair


@dataclass(frozen=True)
class Check:
    tool: str
    version: int
    revision: int
    parent: LoadedWorkflow
    path: str
    source: str
    plan: str
    pin: str
    max_seconds: int


def claim(library, tool, version, revision, pin):
    # Reserve the only execution of this attempt before launching anything.
    with library.connection(write=True) as db:
        meta = library._tool(db, tool)
        row = library._version(db, tool, version)
        repair = _repair(db, tool, version)
        if (
            meta["revision"] != revision
            or repair["revision"] != revision
            or meta["latest"] != version
            or meta["live"] != repair["parent"]
            or row["state"] != "draft"
            or repair["pin"] != pin
            or digest(repair["plan"].encode()) != pin
            or digest(row["source"].encode()) != row["sha"]
        ):
            raise LibraryError("Repair or plan is stale. Check the current draft and revision.")
        base, tests = library._published_record(db, meta)
        if base["sha"] != repair["parent_sha"]:
            raise LibraryError(STALE)
        verify(base["source"], tests["files"], tests["pin"])
        original, _ = check_candidate(base["source"])
        proposed, _ = check_candidate(row["source"])
        review_change(original.workflow, proposed.workflow)
        plan = json.loads(repair["plan"])
        previous = json.loads(json.loads(tests["files"])["plan.json"])
        if plan != repair_plan(previous, plan["cases"][0], proposed, row["sha"]):
            raise LibraryError("Test cases differ from the reviewed answers.")
        db.execute("UPDATE states SET state='checking' WHERE tool=? AND version=?", (tool, version))
        return Check(
            tool,
            version,
            revision,
            original,
            repair["failure_path"],
            row["source"],
            repair["plan"],
            pin,
            repair["max_seconds"],
        )


def _current(library, db, job):
    meta = library._tool(db, job.tool)
    draft = library._version(db, job.tool, job.version)
    if meta["revision"] != job.revision or draft["state"] != "checking":
        raise LibraryError("Repair cancelled or changed. No replacement was approved.")
    return draft


async def _reproduce(job, case, root):
    # Only the supplied, script-disabled HTML is used with the broken version.
    try:
        await replay_workflow(
            job.parent, [], root / "original", job.max_seconds, evaluation_html=case.fixture_html
        )
    except WorkflowExecutionError as error:
        if error.trace_path and error.path == job.path:
            trace = WorkflowTrace.model_validate(read_json(Path(error.trace_path)))
            if diagnose(trace, layout_confirmed=True)["repairable"]:
                return
    raise LibraryError("The new example did not reproduce the original failure.")


def _check_deadline(deadline):
    # Synchronous file and database work can delay the event loop's timeout callback.
    if asyncio.get_running_loop().time() >= deadline:
        raise TimeoutError


async def _execute(library, job, root, deadline):
    def check_active():
        with library.connection() as db:
            _current(library, db, job)
        _check_deadline(deadline)

    candidate = root / "candidate.yaml"
    plan = root / "plan.json"
    candidate.write_text(job.source, encoding="utf-8")
    plan.write_text(job.plan, encoding="utf-8")
    _, _, suite, _, _ = prepare_evaluation(candidate, plan, job.pin)
    check_active()
    await _reproduce(job, suite.cases[0], root)
    directory = root / "evidence"
    await evaluate(
        candidate, plan, directory, job.pin, stop_on_failure=True, before_replay=check_active
    )
    return snapshot(directory)


def _record(library, job, files, deadline):
    with library.connection(write=True) as db:
        _check_deadline(deadline)
        draft = _current(library, db, job)
        state = library._record_tests(db, draft, files, job.pin, require_all=True)
        revision = library._tool(db, job.tool)["revision"]
        db.execute(
            "UPDATE repairs SET revision=? WHERE tool=? AND version=?",
            (revision, job.tool, job.version),
        )
        # Roll back the evidence, state and audit entry together on a late result.
        _check_deadline(deadline)
    if state != "tested":
        raise LibraryError("Repair tests failed. Review the results. The live tool did not change.")


async def run_checks(library, job, deadline):
    # A separate CLI invocation can cancel a slow browser read. Wait for browser
    # cleanup before removing its files, including on a timeout or Ctrl-C.
    with TemporaryDirectory(prefix="browser-to-mcp-repair-") as tmp:
        task = asyncio.create_task(_execute(library, job, Path(tmp), deadline))
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=0.2)
                if not done:
                    with library.connection() as db:
                        _current(library, db, job)
            files = await task
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
    # Only the owner may commit, after the cancellable task and its cleanup finish.
    _record(library, job, files, deadline)
