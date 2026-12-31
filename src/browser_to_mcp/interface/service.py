"""Persistent UI state and bounded async operations; no alternate workflow engine."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import ValidationError

from browser_to_mcp.builder.provider import provider_from_environment
from browser_to_mcp.compiler import compile_workflow
from browser_to_mcp.connect import mcp_servers
from browser_to_mcp.evaluation.service import (
    ReviewRequired,
    digest,
    evaluate,
    read_bytes,
    reviewed_suite,
    suggest_tests,
)
from browser_to_mcp.jobs.api import dispatch
from browser_to_mcp.jobs.candidate import MAX_SOURCE_BYTES, check_candidate
from browser_to_mcp.jobs.models import JobError, State
from browser_to_mcp.jobs.store import JobStore
from browser_to_mcp.jobs.worker import work, worker_lock
from browser_to_mcp.library.store import Library
from browser_to_mcp.replay import render_input_pairs, replay_workflow
from browser_to_mcp.tracing import TraceStorageError, attempt_summary
from browser_to_mcp.verification.completeness import metadata as verification_metadata


class InterfaceError(ValueError):
    pass


def identifier(value):
    from uuid import UUID

    if not isinstance(value, str) or UUID(value).hex != value.replace("-", ""):
        raise InterfaceError("Invalid identifier.")
    return value


class Interface:
    def __init__(self, directory: Path, jobs: Path, library: Path, *, start_worker=True):
        self._owner = self._loop = self._thread = self._worker = None
        self._closed = False
        try:
            self._initialize(directory, jobs, library, start_worker=start_worker)
        except BaseException:
            self.close()
            raise

    def _initialize(self, directory, jobs, library, *, start_worker):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.directory.is_symlink() or self.directory.stat().st_mode & 0o077:
            raise InterfaceError("Choose a private interface directory (mode 0700).")
        self._owner = os.open(self.directory / "owner.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(self._owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self._owner)
            self._owner = None
            raise InterfaceError("Another interface owns this directory.") from None
        self.jobs = JobStore(jobs)
        self.jobs.initialize()
        self.library = Library(library)
        self.database = self.directory / "interface.sqlite3"
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY, request_key TEXT UNIQUE, request_hash TEXT,
                    kind TEXT, state TEXT, result TEXT, error TEXT);
                CREATE TABLE IF NOT EXISTS imports (
                    job TEXT PRIMARY KEY, tool TEXT, version INTEGER);
            """)
            db.execute(
                "UPDATE operations SET state='interrupted',error='Interrupted; "
                "explicitly start a new attempt.' WHERE state IN ('queued','running')"
            )
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()
        self._ready.wait()
        self._futures = {}
        self._lock = threading.RLock()
        self._worker = None
        if start_worker:
            # Fail early if a different owner already runs this directory's worker.
            with worker_lock(self.jobs):
                pass
            self._worker = asyncio.run_coroutine_threadsafe(
                self._start_worker(), self._loop
            ).result()

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _serve_loop(self):
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        self._loop.run_forever()
        self._loop.close()

    async def _start_worker(self):
        self._worker_stop = asyncio.Event()
        return asyncio.create_task(work(self.jobs, self._worker_stop))

    def close(self):
        if self._closed:
            return
        self._closed = True

        async def finish():
            if self._worker:
                self._worker_stop.set()
                await asyncio.gather(self._worker, return_exceptions=True)
            tasks = [t for t in asyncio.all_tasks() if t != asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            if self._loop and self._loop.is_running():
                asyncio.run_coroutine_threadsafe(finish(), self._loop).result(timeout=20)
        finally:
            if self._loop and self._loop.is_running():
                self._loop.call_soon_threadsafe(self._loop.stop)
            if self._thread:
                self._thread.join(timeout=5)
            if self._owner is not None:
                os.close(self._owner)
                self._owner = None

    def status(self):
        with self.jobs._db() as db:
            job_ids = [
                row["id"]
                for row in db.execute("SELECT id FROM jobs ORDER BY updated DESC LIMIT 100")
            ]
        jobs = [self.jobs.read(job_id) for job_id in job_ids]
        with self.db() as db:
            operations = [
                dict(row)
                for row in db.execute(
                    "SELECT id,kind,state,result,error FROM operations ORDER BY rowid "
                    "DESC LIMIT 100"
                )
            ]
        for operation in operations:
            operation["result"] = json.loads(operation["result"]) if operation["result"] else None
        try:
            provider_from_environment()
            provider_ready = True
        except JobError:
            provider_ready = False
        return {
            "jobs": jobs,
            "tools": self.library.list(),
            "operations": operations,
            "provider_ready": provider_ready,
            "worker_ready": bool(self._worker and not self._worker.done()),
            "mcp_servers": mcp_servers(self.jobs.directory, self.library.directory),
        }

    def operation(self, key):
        identifier(key)
        with self.db() as db:
            row = db.execute("SELECT * FROM operations WHERE id=?", (key,)).fetchone()
        if not row:
            raise InterfaceError("Unknown operation.")
        result = dict(row)
        result["result"] = json.loads(result["result"]) if result["result"] else None
        return result

    def _start(self, kind, args, prepare):
        key = identifier(args["request_key"])
        hashed = digest(json.dumps(args, sort_keys=True, allow_nan=False).encode())
        with self._lock, self.db() as db:
            previous = db.execute("SELECT * FROM operations WHERE request_key=?", (key,)).fetchone()
            if previous:
                if previous["request_hash"] != hashed or previous["kind"] != kind:
                    raise InterfaceError("Request key already belongs to a different operation.")
                return {"operation_id": previous["id"]}
            if (
                db.execute(
                    "SELECT count(*) FROM operations WHERE state IN ('queued','running')"
                ).fetchone()[0]
                >= 2
            ):
                raise InterfaceError("Two operations are already active. Wait or cancel one.")
            # Resolve mutable workflow state only for a new request.
            action = prepare()
            db.execute("BEGIN IMMEDIATE")
            operation = uuid4().hex
            db.execute(
                "INSERT INTO operations VALUES(?,?,?,?,?,?,?)",
                (operation, key, hashed, kind, "queued", None, None),
            )
            db.commit()
            self._futures[operation] = asyncio.run_coroutine_threadsafe(
                self._execute(operation, action), self._loop
            )
            self._futures[operation].add_done_callback(lambda _: self._forget(operation))
        return {"operation_id": operation}

    def _forget(self, key):
        with self._lock:
            self._futures.pop(key, None)

    async def _execute(self, key, action):
        try:
            with self.db() as db:
                db.execute(
                    "UPDATE operations SET state='running' WHERE id=? AND state='queued'", (key,)
                )
            result = await action(key)
            with self.db() as db:
                db.execute(
                    "UPDATE operations SET state='completed',result=? WHERE id=? AND "
                    "state!='cancelled'",
                    (json.dumps(result, allow_nan=False), key),
                )
        except asyncio.CancelledError:
            with self.db() as db:
                db.execute(
                    "UPDATE operations SET state='cancelled',error='Cancelled; no "
                    "automatic retry.' WHERE id=?",
                    (key,),
                )
            raise
        except Exception as error:
            message = (
                str(error)
                if isinstance(error, (TraceStorageError, ReviewRequired, InterfaceError))
                else "The operation failed. Inspect the plan, inputs, permissions and "
                "retained evidence. Correct the problem and start a new attempt."
            )
            with self.db() as db:
                db.execute(
                    "UPDATE operations SET state='failed',error=? "
                    "WHERE id=? AND state!='cancelled'",
                    (message, key),
                )

    def _saved_build(self, job_id):
        """Look up recorded imports without creating or backfilling a version."""
        record = self.library.imported_job(job_id)
        if record is not None:
            return record
        with self.db() as db:
            prior = db.execute("SELECT * FROM imports WHERE job=?", (job_id,)).fetchone()
        if prior:
            return self.library.review(prior["tool"], prior["version"])
        return None

    def _import(self, args):
        job_id = identifier(args["job_id"])
        record = self._saved_build(job_id)
        if record is not None:
            return record

        staged = self.directory / (job_id + ".candidate")
        if staged.exists():
            legacy_sha = digest(read_bytes(staged, MAX_SOURCE_BYTES))
            record = self.library.imported_job(job_id, legacy_sha=legacy_sha)
            if record is not None:
                return record

        job = self.jobs.read(job_id)
        if job["state"] != State.COMPLETED:
            raise InterfaceError(
                "Keep the checked draft before importing it for tests and publication."
            )
        data = self.jobs.read_artifact(job_id, "draft")
        return self.library.import_job_draft(job_id, data, tool_id=args.get("tool_id"))

    def _candidate(self, tool, version, root):
        review = self.library.review(tool, version)
        with self.library.connection() as db:
            source = self.library._version(db, tool, version)["source"]
        path = root / "draft.candidate"
        path.write_text(source, encoding="utf-8")
        return path, review

    def _resource_retry(self, args, *, start):
        """Review a failed immutable request, then give one new attempt a narrow grant."""
        job_id = identifier(args["job_id"])
        job = self.jobs.read(job_id)
        resource = args["resource"]
        if (
            job["kind"] != "generate_workflow"
            or job["state"] != State.FAILED
            or job["revision"] != args["revision"]
            or job["error"]["code"]
            not in {"task_missing_data", "listing_not_ready", "preview_failed"}
            or job.get("read_profile")
            or job.get("retrieval", {}).get("static_only")
            or resource not in job.get("blocked_resources", [])
            or resource["method"] != "GET"
        ):
            raise InterfaceError("This request is not eligible for a resource retry.")
        task = json.loads(self.jobs.read_artifact(job_id, "input"))
        grants = task.setdefault("resource_hosts", [])
        if not start:
            return {
                "host": urlsplit(task["start_url"]).hostname,
                "allowed_domains": task["allowed_domains"],
                "resource_hosts": grants,
            }
        if args.get("approve") is not True:
            raise InterfaceError("Review the host and request type before retrying.")
        grants.append({k: v for k, v in resource.items() if k != "method"})
        # A dashboard retry never spends another provider budget automatically.
        return dispatch(
            self.jobs,
            "start-task",
            {
                "request_key": args["request_key"],
                "task": task,
                "budgets": job["budgets"],
                "generation": "client",
            },
        )

    def dispatch(self, operation, args):
        if operation == "status":
            return self.status()
        if operation in {"review-resource", "retry-resource"}:
            return self._resource_retry(args, start=operation == "retry-resource")
        if operation == "start":
            if args.get("generation", "client") == "provider":
                provider_from_environment()  # Never accept provider URLs or keys from HTTP.
            return dispatch(self.jobs, "start-task", args)
        if operation in {"read", "answer", "context", "submit-proposal", "cancel"}:
            return dispatch(self.jobs, operation, args)
        if operation == "draft":
            job = self.jobs.read(args["job_id"])
            if job["state"] not in {State.REVIEW, State.COMPLETED}:
                raise InterfaceError("The draft is not ready for preview.")
            loaded, _ = check_candidate(self.jobs.read_artifact(job["id"], "draft").decode())
            compiled = compile_workflow(loaded)
            return {
                "candidate_sha256": digest(self.jobs.read_artifact(job["id"], "draft")),
                "workflow": loaded.workflow.model_dump(mode="json"),
                "input_schema": compiled.input_schema,
                "output_schema": compiled.output_schema,
                "limitations": [
                    "First-page preview is not independent test evidence.",
                    "Public read-only tasks only; no universal website reliability guarantee.",
                ],
            }
        if operation == "import":
            with self._lock:
                return self._import(args)
        if operation == "locate-build":
            job_id = identifier(args["job_id"])
            if saved := self._saved_build(job_id):
                return {"tool_id": saved["tool"]["id"], "version": saved["version"]["version"]}
            job = self.jobs.read(job_id)
            return {"job_id": job["id"], "state": job["state"]}
        if operation == "review":
            return self.library.review(args["tool_id"], args["version"])
        if operation == "suggest-tests":
            with self.library.connection() as db:
                row = self.library._version(db, args["tool_id"], args["version"])
            if row["state"] != "draft" or row["sha"] != args.get("candidate_sha256"):
                raise InterfaceError("Load the current draft before suggesting tests.")
            return suggest_tests(row["source"].encode())
        if operation in {"publish", "rollback"}:
            return self.library.activate(
                args["tool_id"],
                args["version"],
                revision=args["revision"],
                candidate_sha256=args["candidate_sha256"],
                approve=operation == "publish" and args.get("approve") is True,
                rollback=operation == "rollback",
            )
        if operation == "retire":
            return self.library.retire(args["tool_id"], revision=args["revision"])
        if operation == "history":
            return self.library.history(args["tool_id"])
        if operation == "operation":
            return self.operation(args["operation_id"])
        if operation == "cancel-operation":
            key = identifier(args["operation_id"])
            with self._lock, self.db() as db:
                db.execute(
                    "UPDATE operations SET state='cancelled',error='Cancelled; no "
                    "automatic retry.' WHERE id=? AND state IN ('queued','running')",
                    (key,),
                )
                future = self._futures.get(key)
                if future:
                    future.cancel()
            return self.operation(key)
        if operation == "evaluate":
            if args.get("approved_plan") is not True:
                raise InterfaceError(
                    "Review and explicitly approve the independently written expected answers."
                )
            review = self.library.review(args["tool_id"], args["version"])
            if review.get("repair"):
                raise InterfaceError("Use library repair test to run the reviewed repair plan.")
            version, tool = review["version"], review["tool"]
            try:
                suite = reviewed_suite(args["suite"], version["sha"])
            except ReviewRequired as error:
                raise InterfaceError(str(error)) from None
            except ValidationError as error:
                # Do not return parser messages or private values to the page.
                location = error.errors(include_input=False)[0]["loc"]
                if len(location) >= 2 and location[0] == "cases" and type(location[1]) is int:
                    raise InterfaceError(
                        f"Check the inputs and expected answer for case {location[1] + 1}."
                    ) from None
                raise InterfaceError(
                    "Check the test environment, sources, limits and required cases in the plan."
                ) from None
            raw = suite.model_dump_json(indent=2).encode()
            pin = digest(raw)

            async def check(key):
                root = self.directory / key
                root.mkdir(mode=0o700)
                candidate, current = self._candidate(args["tool_id"], args["version"], root)
                if (
                    current["tool"]["revision"] != tool["revision"]
                    or current["version"]["state"] != "draft"
                    or digest(candidate.read_bytes()) != version["sha"]
                ):
                    raise InterfaceError("This draft changed before testing. Review it again.")
                plan = root / "plan.json"
                plan.write_bytes(raw)
                report = await evaluate(candidate, plan, root / "evidence", pin)
                review = self.library.attach_tests(
                    args["tool_id"], args["version"], root / "evidence", pin
                )
                return {
                    "report": report.model_dump(mode="json"),
                    "review": {"tool": review["tool"], "version": review["version"]},
                }

            def prepare():
                # Resolve a retried request to its existing receipt before checking the
                # current state. Completed checks themselves advance the tool revision.
                revision = args.get("revision", tool["revision"])
                if (
                    version["state"] != "draft"
                    or args.get("candidate_sha256", version["sha"]) != version["sha"]
                    or type(revision) is not int
                    or revision != tool["revision"]
                ):
                    raise InterfaceError(
                        "The review changed. Load the current draft and review again."
                    )
                return check

            return self._start("evaluate", args, prepare)
        if operation in {"run", "preview"}:
            return self._start(operation, args, lambda: self._prepare_replay(operation, args))
        raise InterfaceError("Unknown operation.")

    def _prepare_replay(self, operation, args):
        # Pin the approved version before queueing; publication cannot retarget this run.
        if operation == "preview":
            job = self.jobs.read(args["job_id"])
            if job["state"] not in {State.REVIEW, State.COMPLETED}:
                raise InterfaceError("The draft is not ready for preview.")
            source = self.jobs.read_artifact(job["id"], "draft")
            if digest(source) != args["candidate_sha256"]:
                raise InterfaceError("Draft changed. Inspect it again before previewing.")
            loaded, _ = check_candidate(source.decode())
        else:
            loaded = next(
                (w for w in self.library.published() if w.publication.tool_id == args["tool_id"]),
                None,
            )
            if loaded is None:
                raise InterfaceError(
                    "No approved version is published. Reopen the Run form after publishing."
                )
            if (
                type(args.get("version")) is not int
                or args["version"] != loaded.publication.version
                or args.get("candidate_sha256") != loaded.publication.candidate_sha256
            ):
                raise InterfaceError("The published version changed. Reopen the Run form.")
        values = (
            compile_workflow(loaded)
            .input_model.model_validate(args["inputs"])
            .model_dump(exclude_none=True)
        )

        async def execute(key):
            pairs = render_input_pairs(loaded.workflow, values)
            timeout = loaded.workflow.steps[-1].timeout_seconds if loaded.workflow.inventory else 60
            try:
                result = await replay_workflow(
                    loaded,
                    pairs,
                    self.directory / "traces",
                    timeout,
                    draft_preview=operation == "preview",
                )
                return {
                    "publication": vars_publication(loaded),
                    "outputs": result.outputs,
                    **attempt_summary(result.attempts),
                    **verification_metadata(result.verification),
                    "trace_path": result.trace_path,
                    **({"trace_error": result.trace_error} if result.trace_error else {}),
                    "duration_seconds": result.duration_seconds,
                }
            except Exception as error:
                from browser_to_mcp.replay import WorkflowExecutionError

                if isinstance(error, WorkflowExecutionError):
                    return {
                        "publication": vars_publication(loaded),
                        "status": "failed",
                        "category": str(error.category),
                        "path": error.path,
                        "message": error.message,
                        "trace_path": error.trace_path,
                        **attempt_summary(error.attempts),
                        **verification_metadata(error.verification),
                        **({"trace_error": error.trace_error} if error.trace_error else {}),
                    }
                raise

        return execute


def vars_publication(loaded):
    from dataclasses import asdict

    return asdict(loaded.publication) if loaded.publication else None
