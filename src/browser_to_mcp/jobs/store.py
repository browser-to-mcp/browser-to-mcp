"""Transactional local job state. Reading a job never schedules or repairs work."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

from browser_to_mcp import listing_reads
from browser_to_mcp.access.diagnostics import Diagnostic
from browser_to_mcp.observation.frames import FrameNotice, note_frame
from browser_to_mcp.planner.recovery import classify
from browser_to_mcp.resources import BlockedResource, note_block
from browser_to_mcp.runtime.budgets import can_correct, remaining

from .candidate import MAX_SOURCE_BYTES, check_candidate
from .models import (
    MESSAGES,
    QUESTION_TEXT,
    TERMINAL,
    TRANSITIONS,
    Budgets,
    BuildReport,
    JobError,
    JobSnapshot,
    Retrieval,
    State,
    Usage,
)
from .retrieval import prepare_listing, static_read, static_retrieval

RETENTION_SECONDS = 7 * 86400
MAX_JOBS = 1000
MAX_REQUESTS = 10000


def _digest(value: bytes):
    return hashlib.sha256(value).hexdigest()


def _identifier(value, *, error="invalid_request"):
    try:
        parsed = UUID(value)
        if str(parsed) != value or parsed.version != 4:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise JobError(error) from None
    return value


class JobStore:
    def __init__(self, directory: Path, *, clock=time.time, temporary=False):
        self.directory = Path(directory).expanduser().absolute()
        self.database = self.directory / "jobs.sqlite3"
        self.clock = clock
        self.temporary = temporary
        self.lease_fd: int | None = None
        self._initialized = False

    def initialize(self):
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.directory.is_symlink() or self.directory.stat().st_mode & 0o077:
                raise JobError("store_unavailable")
            try:
                fd = os.open(self.database, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
            if self.database.is_symlink() or self.database.stat().st_mode & 0o077:
                raise JobError("store_unavailable")
            with sqlite3.connect(self.database, timeout=5) as db:
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1):
                    raise JobError("store_unavailable")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, "
                    "state TEXT NOT NULL, updated REAL NOT NULL, data TEXT NOT NULL)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS requests (key_hash TEXT PRIMARY KEY, "
                    "request_hash TEXT NOT NULL, job_id TEXT NOT NULL)"
                )
                db.execute("PRAGMA user_version=1")
            self._initialized = True
        except (OSError, sqlite3.Error):
            raise JobError("store_unavailable") from None

    @contextmanager
    def _db(self, *, write=False):
        db = None
        try:
            if self.database.is_symlink():
                raise JobError("store_unavailable")
            if write and not self._initialized:
                self.initialize()
            elif not self.database.is_file():
                raise JobError("not_found")
            db = sqlite3.connect(
                f"file:{quote(str(self.database))}?mode={'rw' if write else 'ro'}",
                uri=True,
                timeout=5,
            )
            db.row_factory = sqlite3.Row
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise JobError("store_unavailable")
            if write:
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("PRAGMA query_only=ON")
            try:
                yield db
            except JobError:
                # Expected errors may follow an intentional expiry transition.
                if write:
                    db.commit()
                raise
            else:
                if write:
                    db.commit()
        except (OSError, sqlite3.Error, json.JSONDecodeError):
            raise JobError("store_unavailable") from None
        finally:
            if db is not None:
                db.close()

    def _load(self, db, job_id):
        _identifier(job_id)
        row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise JobError("not_found")
        return json.loads(row["data"])

    def _save(self, db, job):
        job["revision"] += 1
        job["updated_at"] = self.clock()
        db.execute(
            "UPDATE jobs SET state=?, updated=?, data=? WHERE id=?",
            (job["state"], job["updated_at"], json.dumps(job), job["id"]),
        )

    def _transition(self, job, state, error=None):
        if state not in TRANSITIONS[job["state"]]:
            raise JobError("invalid_transition")
        job["state"] = state
        job["error"] = {"code": error, "message": MESSAGES[error]} if error else None
        if error == "page_write_request" and job.get("blocked_resources"):
            job["error"]["message"] += (
                " Approving a host cannot enable a blocked method. No request was sent to it "
                "using that method."
            )
        if error in {"task_missing_data", "listing_not_ready", "preview_failed"}:
            if static_read(job):
                job["error"]["message"] += (
                    " Static reads disable JavaScript. Results are unverified."
                )
            elif job.get("read_profile"):
                job["error"]["message"] += (
                    " The reviewed listing did not load. Results are unverified. "
                    "Check for a changed script, operation or response."
                )
            elif job.get("blocked_resources"):
                job["error"]["message"] += (
                    " A blocked script or data request may be needed. A stylesheet usually "
                    "controls presentation. Review the exact host and type before retrying."
                )
        if error and error.startswith("chromium_"):
            job["progress"] = "launch_browser"
        if state in TERMINAL:
            if not job.get("temporary") and job.get("execution"):
                # Only the checked draft and value-free evidence survive review.
                job["execution"].pop("result", None)
            job["question"] = None
            job["answer"] = None
            job["resume_phase"] = None
            if state != State.COMPLETED:
                job["artifact"] = None

    def _public(self, job):
        public = {key: job[key] for key in JobSnapshot.model_fields if key in job}
        public["stage"] = job.get("progress", job["phase"])
        if job["kind"] == "generate_workflow":
            public["generation"] = job.get("generation", "provider")
        if recovery := job.get("recovery"):
            public["recovery"] = {
                **recovery,
                "remaining": remaining(
                    job, job["updated_at"] if job["state"] in TERMINAL else self.clock()
                ),
                "outcome": job["error"]["code"] if job["error"] else job["state"],
            }
        result = JobSnapshot.model_validate(public).model_dump(mode="json")
        if job.get("retrieval"):
            result["retrieval"] = job["retrieval"]
            if job["state"] in TERMINAL or job["state"] == State.REVIEW:
                result["elapsed_seconds"] = job.get(
                    "elapsed_seconds", max(0, job["updated_at"] - job["created_at"])
                )
                result["execution"] = job.get("execution") or {
                    "status": "incomplete" if job.get("preview") else "not_started",
                    "verified_count": 0,
                    "stop_reason": (job["error"] or {}).get("code", "failed"),
                }
                if "preview" in job:
                    result["preview"] = job["preview"]
        return result

    def read(self, job_id):
        with self._db() as db:
            return self._public(self._load(db, job_id))

    def internal(self, job_id):
        with self._db() as db:
            return self._load(db, job_id)

    def artifact_path(self, job_id, kind):
        _identifier(job_id)
        if kind not in {"input", "draft", "context", "proposal"}:
            raise JobError("invalid_request")
        return self.directory / f"{job_id}.{kind}.candidate"

    def _write_artifact(self, path, data):
        temporary = self.directory / (uuid4().hex + ".tmp")
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def read_artifact(self, job_id, kind):
        return self._read_artifact(self.internal(job_id), kind)

    def _read_artifact(self, job, kind):
        path = self.artifact_path(job["id"], kind)
        if path.is_symlink() or not path.is_file():
            raise JobError("invalid_candidate")
        limit = job["budgets"]["output_bytes"] if kind == "draft" else MAX_SOURCE_BYTES
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        expected = {
            "input": job["source_sha256"],
            "draft": job["artifact"]["sha256"] if job["artifact"] else None,
            "context": job.get("context_sha256"),
            "proposal": job.get("proposal_sha256"),
        }[kind]
        if len(data) > limit or _digest(data) != expected:
            raise JobError("invalid_candidate")
        if kind == "draft" and static_retrieval(job):
            # Older plain-list drafts can have a valid digest but no saved restriction.
            loaded, _ = check_candidate(data.decode("utf-8"))
            if not loaded.workflow.static_listing:
                raise JobError("missing_static_restriction")
        if kind == "draft" and job.get("feed_only"):
            # The operator can revoke the profile while the draft awaits review.
            loaded, _ = check_candidate(data.decode("utf-8"))
            permissions = loaded.workflow.permissions
            if not permissions.feed_only or (
                job.get("read_profile") and permissions.read_profile != job["read_profile"]["key"]
            ):
                raise JobError("invalid_candidate")
        return data

    def start(self, request_key: str, source: str, budgets: Budgets):
        loaded, data = check_candidate(source)
        workflow = loaded.workflow
        return self._start(
            request_key,
            data,
            budgets,
            kind="prepare_workflow",
            phase="prepare",
            feed_duplicates=(
                workflow.steps[-1].record.duplicates if workflow.permissions.feed_only else None
            ),
        )

    def read_task(self, job, *, resolve_profile=False):
        """Apply the saved shape and pinned rule without rewriting the request receipt."""
        from browser_to_mcp.builder.contracts import check_task

        request = json.loads(self._read_artifact(job, "input"))
        if job.get("output_shape"):
            request["shape"] = job["output_shape"]
            if job.get("read_profile"):
                request["read_profile"] = job["read_profile"]["key"]
        task, _ = check_task(request, automatic=resolve_profile and not job.get("temporary"))
        return task

    def start_task(
        self,
        request_key: str,
        task,
        budgets: Budgets,
        *,
        generation="client",
        retrieval: Retrieval | None = None,
    ):
        from browser_to_mcp.builder.contracts import check_task

        infer_paging = False
        if retrieval:
            checked, data, infer_paging = prepare_listing(task, generation, retrieval)
        else:
            checked, data = check_task(task, automatic=not self.temporary)
        if (
            self.temporary
            and not retrieval
            and (
                generation != "client"
                or checked.inventory
                or checked.details
                or checked.max_pages != 1
                or checked.frame_reads
                or checked.resource_hosts
                or checked.read_profile
            )
        ):
            raise JobError("temporary_task")
        if not isinstance(generation, str) or generation not in {"client", "provider"}:
            raise JobError("invalid_request")
        return self._start(
            request_key,
            data,
            budgets,
            kind="generate_workflow",
            phase="generate",
            generation=generation,
            infer_paging=infer_paging,
            read_profile=checked.read_profile,
            feed_duplicates="deduplicate" if checked.feed_only else None,
            retrieval=retrieval,
        )

    def _start(
        self,
        request_key,
        data,
        budgets,
        *,
        kind,
        phase,
        generation=None,
        infer_paging=False,
        read_profile=None,
        feed_duplicates=None,
        retrieval=None,
    ):
        _identifier(request_key, error="invalid_request_key")
        if not isinstance(budgets, Budgets):
            raise JobError("invalid_request")
        # Preserve existing prepare-job receipts, and separate new task requests by kind.
        identity = data if kind == "prepare_workflow" else kind.encode() + b"\n" + data
        if generation == "client":
            identity = b"client\n" + identity
        if retrieval:
            identity = retrieval.model_dump_json().encode() + b"\n" + identity
        if infer_paging:
            identity = b"infer-paging\n" + identity
        request_hash = _digest(identity + json.dumps(budgets.model_dump(), sort_keys=True).encode())
        key_hash = _digest(request_key.encode())
        with self._db(write=True) as db:
            previous = db.execute("SELECT * FROM requests WHERE key_hash=?", (key_hash,)).fetchone()
            if previous:
                if previous["request_hash"] != request_hash:
                    raise JobError("conflict")
                try:
                    return self._public(self._load(db, previous["job_id"]))
                except JobError as error:
                    if error.code == "not_found":
                        raise JobError("expired_key") from None
                    raise
            if (
                db.execute("SELECT count(*) FROM jobs").fetchone()[0] >= MAX_JOBS
                or db.execute("SELECT count(*) FROM requests").fetchone()[0] >= MAX_REQUESTS
            ):
                raise JobError("capacity")
            now = self.clock()
            job = dict(
                id=str(uuid4()),
                kind=kind,
                state=State.QUEUED,
                revision=1,
                created_at=now,
                updated_at=now,
                deadline=now + budgets.wall_seconds,
                budgets=budgets.model_dump(),
                usage=Usage().model_dump(),
                phase=phase,
                question=None,
                answer=None,
                resume_phase=None,
                cancel_requested=False,
                error=None,
                artifact=None,
                source_sha256=_digest(data),
            )
            if infer_paging:
                job["infer_paging"] = True
            if retrieval:
                job["retrieval"] = retrieval.model_dump()
            if read_profile:
                try:
                    job["read_profile"] = listing_reads.describe(
                        read_profile, json.loads(data)["start_url"]
                    )
                except ValueError:
                    raise JobError(
                        "invalid_feed_task" if feed_duplicates else "invalid_task"
                    ) from None
            if feed_duplicates:
                job["feed_only"] = True
                job["feed_duplicates"] = feed_duplicates
            if generation is not None:
                job["generation"] = generation
            if self.temporary:
                job["temporary"] = True
            self._write_artifact(self.artifact_path(job["id"], "input"), data)
            db.execute(
                "INSERT INTO jobs VALUES (?,?,?,?)", (job["id"], job["state"], now, json.dumps(job))
            )
            db.execute(
                "INSERT INTO requests VALUES (?,?,?)",
                (key_hash, request_hash, job["id"]),
            )
            return self._public(job)

    def record_report(self, job_id, report: BuildReport):
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            job["report"] = BuildReport.model_validate(report).model_dump()
            self._save(db, job)

    def save_context(self, job_id, context, *, initial_list=None):
        data = json.dumps(context, ensure_ascii=False, allow_nan=False).encode()
        if len(data) > 131072:
            raise JobError("page_too_large")
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            self._charge(job, output_bytes=len(data))
            self._write_artifact(self.artifact_path(job_id, "context"), data)
            job["context_sha256"] = _digest(data)
            if initial_list:
                job["initial_list"] = initial_list
            self._save(db, job)

    def note_requests(self, job_id, left, dependencies):
        with self._db(write=True) as db:
            job = self._load(db, job_id)
            if job["state"] == State.RUNNING:
                job["requests_left"] = left
                job["dependencies"] = dependencies
                self._save(db, job)

    def begin_correction(self, job_id, code, digest, requests_left):
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            job["requests_left"] = requests_left
            if not can_correct(job, self.clock()):
                return False
            job["failed_manifest"] = digest
            job["recovery"] = {
                "original_failure": code,
                "reason": classify(code),
                "strategies": ["check_draft" if digest else "inspect_page", "reobserve"],
            }
            job["progress"] = "reobserve"
            self._save(db, job)
            return True

    def _proposal_context(self, job):
        if (
            job.get("generation") != "client"
            or job["state"] != State.WAITING
            or not job["question"]
            or job["question"]["kind"] != "draft_proposal"
        ):
            raise JobError("invalid_transition")
        if self.clock() >= job["deadline"]:
            raise JobError("budget_wall_seconds")
        return json.loads(self._read_artifact(job, "context"))

    def read_context(self, job_id):
        job = self.internal(job_id)
        context = self._proposal_context(job)
        return dict(
            job_id=job_id,
            question_id=job["question"]["id"],
            revision=job["revision"],
            context=context,
        )

    def submit_proposal(self, job_id, question_id, revision, proposal):
        from browser_to_mcp.builder.contracts import check_task, make_candidate

        # Validate before storing; recheck the question under the write lock below.
        job = self.internal(job_id)
        self._question(job, question_id, revision)
        context = self._proposal_context(job)
        try:
            if not isinstance(proposal, dict):
                raise ValueError
            data = json.dumps(proposal, ensure_ascii=False, allow_nan=False).encode()
            if len(data) > 65536:
                raise ValueError
        except (ValueError, TypeError, RecursionError):
            raise JobError("invalid_proposal") from None
        unsupported = None
        try:
            loaded, _ = make_candidate(
                check_task(context["task"])[0], data.decode(), static_only=static_retrieval(job)
            )
            if loaded.manifest_digest == job.get("failed_manifest"):
                unsupported = "repeated_proposal"
        except JobError as error:
            if not error.code.startswith("task_"):
                raise
            unsupported = error.code
        with self._db(write=True) as db:
            job = self._load(db, job_id)
            self._question(job, question_id, revision)
            if self.clock() >= job["deadline"]:
                self._transition(job, State.FAILED, "budget_wall_seconds")
                self._save(db, job)
                raise JobError("budget_wall_seconds")
            try:
                self._charge(job, output_bytes=len(data))
            except JobError as error:
                self._transition(job, State.FAILED, error.code)
                self._save(db, job)
                raise
            if unsupported:
                self._transition(job, State.FAILED, unsupported)
            else:
                self._write_artifact(self.artifact_path(job_id, "proposal"), data)
                job["proposal_sha256"] = _digest(data)
                job["phase"] = "check_proposal"
                job["question"] = job["answer"] = job["resume_phase"] = None
                self._transition(job, State.QUEUED)
            self._save(db, job)
            return self._public(job)

    def _question(self, job, question_id, revision):
        if (
            type(revision) is not int
            or revision != job["revision"]
            or not job["question"]
            or question_id != job["question"]["id"]
            or job["state"] not in {State.WAITING, State.REVIEW}
        ):
            raise JobError("stale_answer")

    def _charge(self, job, **amounts):
        for key, amount in amounts.items():
            if job["usage"][key] + amount > job["budgets"][key]:
                raise JobError("budget_" + key)
        for key, amount in amounts.items():
            job["usage"][key] += amount

    def set_stage(self, job_id, stage):
        if stage not in {"inspect_page", "ask_model", "check_draft"}:
            raise JobError("invalid_request")
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            job["progress"] = stage
            if recovery := job.get("recovery"):
                recovery["strategies"].append(stage)
            self._save(db, job)

    def note_frames(self, job_id, frames):
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            notices = [FrameNotice(**item) for item in job.get("frames", [])]
            for item in frames:
                note_frame(notices, item)
            job["frames"] = [item.model_dump() for item in notices]
            self._save(db, job)

    def note_resources(self, job_id, resources):
        """Save only bounded, validated host, type and method diagnostics."""
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            records = [BlockedResource(**r) for r in job.get("blocked_resources", [])]
            for resource in resources:
                note_block(records, resource)
            job["blocked_resources"] = [r.model_dump() for r in records]
            self._save(db, job)

    def _running(self, db, job_id):
        job = self._load(db, job_id)
        if job["cancel_requested"]:
            raise JobError("cancelled")
        if job["state"] != State.RUNNING:
            raise JobError("invalid_transition")
        if self.clock() >= job["deadline"]:
            raise JobError("budget_wall_seconds")
        return job

    def claim(self, job_id=None):
        with self._db(write=True) as db:
            if job_id is None:
                row = db.execute(
                    "SELECT id FROM jobs WHERE state=? ORDER BY updated,id LIMIT 1", (State.QUEUED,)
                ).fetchone()
                if row is None:
                    return None
                job_id = row["id"]
            job = self._load(db, job_id)
            if job["state"] != State.QUEUED:
                return None
            if self.clock() >= job["deadline"]:
                self._transition(job, State.FAILED, "budget_wall_seconds")
                self._save(db, job)
                return None
            self._transition(job, State.RUNNING)
            self._save(db, job)
            return job

    def reserve(self, job_id, **amounts):
        if not amounts or any(
            key not in Usage.model_fields or type(amount) is not int or amount < 0
            for key, amount in amounts.items()
        ):
            raise JobError("invalid_request")
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            self._charge(job, **amounts)
            self._save(db, job)

    def ask(self, job_id, kind, resume_phase, *, ready=False):
        if kind not in QUESTION_TEXT or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", resume_phase):
            raise JobError("invalid_request")
        if ready and kind != "review_draft":
            raise JobError("invalid_request")
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            self._set_question(job, kind, resume_phase, ready)
            self._save(db, job)
            return self._public(job)

    def _set_question(self, job, kind, resume_phase, ready):
        prompt, choices = QUESTION_TEXT[kind]
        if kind == "review_draft" and job.get("feed_only"):
            prompt = f"{listing_reads.feed_notice(job['feed_duplicates'])} {prompt}"
        job["question"] = dict(id=str(uuid4()), kind=kind, prompt=prompt, choices=choices)
        job.pop("progress", None)
        job["resume_phase"] = resume_phase
        job["answer"] = None
        self._transition(job, State.REVIEW if ready else State.WAITING)

    def answer(self, job_id, question_id, revision, value):
        with self._db(write=True) as db:
            job = self._load(db, job_id)
            question = job["question"]
            self._question(job, question_id, revision)
            if not isinstance(value, str) or value not in question["choices"]:
                raise JobError("invalid_answer")
            if self.clock() >= job["deadline"]:
                self._transition(job, State.FAILED, "budget_wall_seconds")
                self._save(db, job)
                raise JobError("budget_wall_seconds")
            if question["kind"] == "review_draft" and value == "discard":
                self._transition(job, State.CANCELLED, "cancelled")
            else:
                if question["kind"] == "output_shape":
                    job["output_shape"] = "object" if value == "single" else "array"
                    if job["kind"] == "generate_workflow" and value == "list":
                        task = self.read_task(job, resolve_profile=True)
                        if task.read_profile:
                            job["read_profile"] = listing_reads.describe(
                                task.read_profile, task.start_url
                            )
                job["answer"] = {"question_id": question_id, "value": value}
                job["phase"] = job["resume_phase"]
                job["resume_phase"] = None
                job["question"] = None
                self._transition(job, State.QUEUED)
            self._save(db, job)
            return self._public(job)

    def cancel(self, job_id):
        with self._db(write=True) as db:
            job = self._load(db, job_id)
            if job["state"] in TERMINAL or job["cancel_requested"]:
                return self._public(job)
            job["cancel_requested"] = True
            if job["state"] != State.RUNNING:
                self._transition(job, State.CANCELLED, "cancelled")
            self._save(db, job)
            return self._public(job)

    def save_draft(self, job_id, data, manifest_digest):
        self.reserve(job_id, output_bytes=len(data))
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            path = self.artifact_path(job_id, "draft")
            self._write_artifact(path, data)
            job["artifact"] = dict(
                filename=path.name, sha256=_digest(data), manifest_digest=manifest_digest
            )
            self._save(db, job)

    def begin_execution(self, job_id, preview):
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            job["progress"] = "execute_listing"
            job["preview"] = {"partial": True, "returned": len(preview)}
            self._save(db, job)

    def finish_execution(self, job_id, execution):
        """Expose results only after the browser has closed."""
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            if not job.get("retrieval") or job.get("progress") != "execute_listing":
                raise JobError("invalid_transition")
            job["execution"] = execution
            job["elapsed_seconds"] = max(0, self.clock() - job["created_at"])
            if job.get("temporary"):
                self._transition(job, State.COMPLETED)
            else:
                if not job["artifact"]:
                    raise JobError("invalid_transition")
                self._set_question(job, "review_draft", "finish", True)
            self._save(db, job)

    def complete_preview(self, job_id, result):
        """Only the temporary client phase can return its already checked first page."""
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            if (
                not job.get("temporary")
                or job.get("generation") != "client"
                or job["phase"] != "check_proposal"
                or not isinstance(result, (dict, list))
            ):
                raise JobError("invalid_transition")
            job["preview"] = {"result": result}
            self._transition(job, State.COMPLETED)
            self._save(db, job)

    def complete(self, job_id):
        data = self.read_artifact(job_id, "draft")
        with self._db(write=True) as db:
            job = self._running(db, job_id)
            artifact = job["artifact"]
            if not artifact:
                raise JobError("invalid_transition")
            if _digest(data) != artifact["sha256"]:
                raise JobError("invalid_candidate")
            self._transition(job, State.COMPLETED)
            self._save(db, job)

    def finish_failure(
        self, job_id, code, *, only_running=False, diagnostic: Diagnostic | None = None
    ):
        if code not in MESSAGES:
            code = "worker_failed"
        with self._db(write=True) as db:
            job = self._load(db, job_id)
            if job["state"] in TERMINAL or only_running and job["state"] != State.RUNNING:
                return
            cancelled = job["cancel_requested"] or code == "cancelled"
            self._transition(
                job,
                State.CANCELLED if cancelled else State.FAILED,
                "cancelled" if cancelled else code,
            )
            if diagnostic and not cancelled:
                job["error"]["message"] = diagnostic.explain(job["error"]["message"])
            self._save(db, job)

    def recover(self):
        """Call only while holding the worker lock; never replay interrupted phases."""
        with self._db(write=True) as db:
            for row in db.execute("SELECT id FROM jobs WHERE state=?", (State.RUNNING,)).fetchall():
                job = self._load(db, row["id"])
                cancelled = job["cancel_requested"]
                self._transition(
                    job,
                    State.CANCELLED if cancelled else State.FAILED,
                    "cancelled" if cancelled else "interrupted",
                )
                self._save(db, job)

    def maintain(self):
        """Explicit worker/cleanup operation. Polling does not expire or delete jobs."""
        now = self.clock()
        with self._db(write=True) as db:
            jobs = [json.loads(row["data"]) for row in db.execute("SELECT data FROM jobs")]
            for job in jobs:
                state = job["state"]
                if state not in TERMINAL and state != State.RUNNING and now >= job["deadline"]:
                    self._transition(job, State.FAILED, "budget_wall_seconds")
                    self._save(db, job)
                    state = job["state"]
                if state in TERMINAL and now - job["updated_at"] >= RETENTION_SECONDS:
                    db.execute("DELETE FROM jobs WHERE id=?", (job["id"],))
                if state in TERMINAL or state == State.REVIEW:
                    for kind in ("input", "context", "proposal"):
                        self.artifact_path(job["id"], kind).unlink(missing_ok=True)
                if state in {State.FAILED, State.CANCELLED} or (
                    state in TERMINAL and now - job["updated_at"] >= RETENTION_SECONDS
                ):
                    self.artifact_path(job["id"], "draft").unlink(missing_ok=True)
            known = {row[0] for row in db.execute("SELECT id FROM jobs")}
            for path in self.directory.iterdir():
                if re.fullmatch(r"[0-9a-f]{32}\.tmp", path.name):
                    path.unlink(missing_ok=True)
                    continue
                parts = path.name.split(".")
                if len(parts) != 3 or parts[1:] not in (
                    ["input", "candidate"],
                    ["draft", "candidate"],
                    ["context", "candidate"],
                    ["proposal", "candidate"],
                ):
                    continue
                try:
                    _identifier(parts[0])
                except JobError:
                    continue
                if parts[0] not in known:
                    path.unlink(missing_ok=True)
