"""Offline diagnosis and proposal. Only an explicitly approved test may read a site."""

import asyncio
import json
import re
import sqlite3
from pathlib import Path

from browser_to_mcp.evaluation.service import _json, digest, read_bytes, read_json
from browser_to_mcp.jobs.candidate import MAX_SOURCE_BYTES, check_candidate
from browser_to_mcp.jobs.models import JobError
from browser_to_mcp.library.store import Library, LibraryError, verify
from browser_to_mcp.tracing import WorkflowTrace

from .contract import check_scope, repair_plan, review_change
from .diagnosis import diagnose, diagnose_error

STALE = "The saved version or approval changed. Review the currently published tool."
MAX_ATTEMPTS = 3
MAX_SECONDS = 300


def _trace(path):
    data = read_bytes(path)
    return WorkflowTrace.model_validate(_json(data)), digest(data)


def _source(library, db, trace):
    meta = trace.metadata
    pub = meta.publication
    if not pub or not isinstance(pub.get("tool_id"), str) or meta.evaluation_fixture_sha256:
        raise LibraryError("Use a real execution trace from a published tool.")
    tool = library._tool(db, pub["tool_id"])
    if tool["live"] is None:
        raise LibraryError(STALE)
    row, tests = library._published_record(db, tool)
    if (
        meta.workflow_name != tool["name"]
        or meta.manifest_digest != row["manifest"]
        or type(pub.get("version")) is not int
        or pub["version"] != tool["live"]
        or pub.get("candidate_sha256") != row["sha"]
    ):
        raise LibraryError(STALE)
    verify(row["source"], tests["files"], tests["pin"])
    return tool, row, tests


def inspect_failure(library: Library, trace: Path, *, layout_confirmed=False):
    raw = read_json(trace)
    if isinstance(raw, dict) and "metadata" not in raw:
        # Input and policy checks can fail before a browser or trace exists.
        fields = [raw.get(k, "") for k in ("category", "path", "message")]
        if all(isinstance(v, str) for v in fields):
            return diagnose_error(*fields)
    failure = WorkflowTrace.model_validate(raw)
    result = diagnose(failure, layout_confirmed=layout_confirmed)
    if not result["repairable"]:
        return result
    try:
        with library.connection() as db:
            tool, row, _ = _source(library, db, failure)
    except (LibraryError, ValueError, JobError):
        return {"category": "revoked", "message": STALE, "repairable": False}
    loaded, _ = check_candidate(row["source"])
    try:
        check_scope(loaded.workflow)
    except ValueError as error:
        return {"category": "unsupported", "repairable": False, "message": str(error)}
    return {
        **result,
        "tool_id": tool["id"],
        "revision": tool["revision"],
        "version": row["version"],
        "next": "Use library repair inspect with the original trace. Confirm before proposing.",
    }


def failure_guidance(library: Library, error):
    """MCP keeps the original error even if the local trace is missing or unreadable."""
    if error.trace_path:
        try:
            return inspect_failure(library, Path(error.trace_path))
        except (ValueError, OSError, KeyError, RecursionError, JobError, sqlite3.Error):
            pass
    return diagnose_error(error.category, error.path, error.message)


def _bound(value, limit):
    return type(value) is int and 1 <= value <= limit


def propose(
    library,
    trace: Path,
    candidate: Path,
    regression: Path,
    *,
    revision,
    confirm,
    attempt_limit,
    max_seconds,
):
    """Spend one agreed attempt on a separate draft. No network, browser or inference."""
    if confirm is not True:
        raise LibraryError("Confirm a layout change before creating a repair draft.")
    if not _bound(attempt_limit, MAX_ATTEMPTS) or not _bound(max_seconds, MAX_SECONDS):
        raise LibraryError("Choose 1 to 3 attempts and 1 to 300 seconds per attempt.")
    failure, fingerprint = _trace(trace)
    reason = diagnose(failure, layout_confirmed=True)
    if not reason["repairable"]:
        raise LibraryError(reason["message"])
    source = read_bytes(candidate, MAX_SOURCE_BYTES).decode("utf-8")
    try:
        proposed, _ = check_candidate(source)
    except JobError:
        raise LibraryError(
            "The proposed workflow failed the schema or permission checks."
        ) from None
    case = read_json(regression)
    with library.connection(write=True) as db:
        tool, original, evidence = _source(library, db, failure)
        if type(revision) is not int or revision != tool["revision"]:
            raise LibraryError(STALE)
        key, parent = tool["id"], tool["live"]
        old, _ = check_candidate(original["source"])
        # Persist a bounded field path, never page text, screenshots or trace locations.
        step = old.workflow.steps[-1]
        path = failure.error.path
        match = re.fullmatch(r"outputs\.([^.]+)\.[0-9]{1,6}\.([^.]+)", path)
        if path not in {f"steps.{step.id}", f"outputs.{step.id}"} and not (
            match and match[1] == step.id and step.record and match[2] in step.record.fields
        ):
            raise LibraryError("Failure is outside the approved record fields.")
        previous = db.execute(
            "SELECT attempt,attempt_limit,max_seconds FROM repairs WHERE tool=? AND parent=? "
            "ORDER BY attempt DESC LIMIT 1",
            (key, parent),
        ).fetchone()
        attempt = previous["attempt"] + 1 if previous else 1
        if (
            attempt > attempt_limit
            or previous
            and (attempt_limit > previous["attempt_limit"] or max_seconds > previous["max_seconds"])
        ):
            raise LibraryError("Repair budget exhausted or increased. Keep the current version.")
        if db.execute(
            "SELECT 1 FROM repairs r JOIN states s USING(tool,version) "
            "WHERE r.tool=? AND r.parent=? AND s.state IN ('draft','checking','tested') "
            "AND NOT EXISTS (SELECT 1 FROM approvals a "
            "WHERE a.tool=r.tool AND a.version=r.version)",
            (key, parent),
        ).fetchone():
            raise LibraryError("Finish or cancel the existing repair before proposing another.")
        answers = json.loads(json.loads(evidence["files"])["plan.json"])
        try:
            review_change(old.workflow, proposed.workflow)
            plan = repair_plan(answers, case, proposed, digest(source.encode()))
        except ValueError as error:
            raise LibraryError(str(error)) from None
        data = json.dumps(plan, ensure_ascii=False, indent=2)
        if len(data.encode()) > 2_097_152:
            raise LibraryError("The combined test plan is too large.")
        _, version = library._insert_draft(
            db, source, proposed, f"Repair of published version {parent}", key, None
        )
        db.execute(
            "INSERT INTO repairs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                key,
                version,
                parent,
                original["sha"],
                library._tool(db, key)["revision"],
                fingerprint,
                path,
                reason["message"],
                attempt,
                attempt_limit,
                max_seconds,
                data,
                digest(data.encode()),
            ),
        )
    return review(library, key, version)


def _repair(db, tool, version):
    row = db.execute("SELECT * FROM repairs WHERE tool=? AND version=?", (tool, version)).fetchone()
    if not row:
        raise LibraryError("Unknown repair. Check the tool and version.")
    return row


def review(library, tool, version):
    with library.connection() as db:
        repair = _repair(db, tool, version)
        meta = library._tool(db, tool)
        draft = dict(library._version(db, tool, version))
        original = library._version(db, tool, repair["parent"])
        evidence = db.execute(
            "SELECT files FROM evidence WHERE tool=? AND version=?", (tool, version)
        ).fetchone()
    before, _ = check_candidate(original["source"])
    after, _ = check_candidate(draft.pop("source"))
    checks = []
    if evidence:
        report = json.loads(json.loads(evidence["files"])["report.json"])
        checks = [
            {k: case[k] for k in ("case_id", "status", "seconds")}
            for case in report["observations"]
        ]
    return {
        "tool": dict(meta),
        "version": draft,
        "state": draft["state"],
        "original_failure": {
            "version": repair["parent"],
            "trace_sha256": repair["failure_sha"],
            "path": repair["failure_path"],
            "message": repair["reason"],
        },
        "changes": review_change(before.workflow, after.workflow),
        "plan_sha256": repair["pin"],
        "plan": json.loads(repair["plan"]),
        "checks": checks,
        "budget": {
            "attempt": repair["attempt"],
            "attempt_limit": repair["attempt_limit"],
            "max_seconds": repair["max_seconds"],
            "model_requests": 0,
            "hosted_requests": 0,
        },
    }


def _stop(library, tool, version, state, *, revision=None):
    with library.connection(write=True) as db:
        _repair(db, tool, version)
        meta = library._tool(db, tool)
        row = library._version(db, tool, version)
        if revision is None:
            if row["state"] != "checking":
                return
        elif (
            revision != meta["revision"]
            or row["state"] not in ("draft", "checking", "tested")
            or db.execute(
                "SELECT 1 FROM approvals WHERE tool=? AND version=?", (tool, version)
            ).fetchone()
        ):
            raise LibraryError(
                "Review the current version. Only an unapproved repair can be cancelled."
            )
        db.execute("UPDATE states SET state=? WHERE tool=? AND version=?", (state, tool, version))
        library._audit(db, tool, version, "repair_" + state)


def cancel(library, tool, version, *, revision):
    if type(revision) is not int:
        raise LibraryError(STALE)
    _stop(library, tool, version, "cancelled", revision=revision)
    return review(library, tool, version)


async def test_repair(library, tool, version, *, revision, plan_sha256, approved_plan):
    from .checks import claim, run_checks

    if type(revision) is not int or approved_plan is not True:
        raise LibraryError("Review and approve the combined plan before any browser checks.")
    job = claim(library, tool, version, revision, plan_sha256)
    try:
        deadline = asyncio.get_running_loop().time() + job.max_seconds
        async with asyncio.timeout_at(deadline):
            await run_checks(library, job, deadline)
    except asyncio.CancelledError:
        _stop(library, tool, version, "cancelled")
        raise
    except Exception as error:
        _stop(library, tool, version, "failed")
        if isinstance(error, LibraryError):
            raise
        if isinstance(error, TimeoutError):
            raise LibraryError(
                "The repair time limit expired. The live version is unchanged."
            ) from None
        raise LibraryError("Repair checks stopped. The live version is unchanged.") from None
    return review(library, tool, version)


test_repair.__test__ = False
