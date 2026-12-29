"""Transactional library. Immutable source/evidence records; audited live pointers."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from browser_to_mcp import listing_reads
from browser_to_mcp.compiler import compile_workflow
from browser_to_mcp.evaluation.models import Report
from browser_to_mcp.evaluation.service import digest, read_bytes, verify_evaluation
from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.loader import LoadedWorkflow, Publication, manifest_digest
from browser_to_mcp.validation import WorkflowValidationError, validate_workflow_policy


class LibraryError(ValueError):
    """Safe local lifecycle error without candidate/parser contents."""


def now():
    return datetime.now(UTC).isoformat()


def snapshot(directory):
    if directory.is_symlink() or (directory / "traces").is_symlink():
        raise LibraryError("Evidence directories must not be symbolic links.")
    report = Report.model_validate_json(read_bytes(directory / "report.json"))
    names = ["report.json", "draft.candidate", "plan.json"]
    names += [o.trace_file for o in report.observations if o.trace_file]
    files = {name: read_bytes(directory / name).decode("utf-8") for name in names}
    value = json.dumps(files, sort_keys=True)
    if len(value.encode()) > 32 * 1024 * 1024:
        raise LibraryError("Evidence exceeds the 32 MiB library limit.")
    return value


def verify(source, evidence, pin):
    """Recreate only the closed set of evaluation files and use the existing verifier."""
    files = json.loads(evidence)
    report = Report.model_validate_json(files["report.json"])
    allowed = {"report.json", "draft.candidate", "plan.json"} | {
        o.trace_file for o in report.observations if o.trace_file
    }
    if set(files) != allowed:
        raise LibraryError("Unexpected evidence files.")
    with tempfile.TemporaryDirectory(prefix="browser-to-mcp-review-") as temporary:
        root = Path(temporary)
        (root / "traces").mkdir()
        for name, data in files.items():
            (root / name).write_text(data, encoding="utf-8")
        candidate = root / "candidate"
        candidate.write_text(source, encoding="utf-8")
        return verify_evaluation(candidate, root / "plan.json", root, pin)


class Library:
    def __init__(self, directory: Path):
        # Only digests from the last complete, verified snapshot on this instance.
        self._verified: dict[Publication, tuple[str, str, str]] = {}
        self.directory = directory.expanduser().resolve()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.directory / "library.sqlite3"
        if self.path.is_symlink():
            raise LibraryError("The library database must not be a symbolic link.")
        fd = (
            os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            if not self.path.exists()
            else None
        )
        if fd is not None:
            os.close(fd)
        with self.connection(write=True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tools (
                    id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, display_name TEXT NOT NULL,
                    revision INTEGER NOT NULL, live INTEGER, latest INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS versions (
                    tool TEXT NOT NULL REFERENCES tools(id), version INTEGER NOT NULL,
                    source TEXT NOT NULL, sha TEXT NOT NULL, manifest TEXT NOT NULL,
                    origin TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY(tool,version));
                CREATE TABLE IF NOT EXISTS job_imports (
                    job TEXT PRIMARY KEY, tool TEXT NOT NULL, version INTEGER NOT NULL,
                    FOREIGN KEY(tool,version) REFERENCES versions(tool,version));
                CREATE TABLE IF NOT EXISTS states (
                    tool TEXT NOT NULL, version INTEGER NOT NULL, state TEXT NOT NULL,
                    PRIMARY KEY(tool,version), FOREIGN KEY(tool,version) REFERENCES versions);
                CREATE TABLE IF NOT EXISTS evidence (
                    tool TEXT NOT NULL, version INTEGER NOT NULL, files TEXT NOT NULL,
                    pin TEXT NOT NULL, sha TEXT NOT NULL, PRIMARY KEY(tool,version),
                    FOREIGN KEY(tool,version) REFERENCES versions);
                CREATE TABLE IF NOT EXISTS approvals (
                    tool TEXT NOT NULL, version INTEGER NOT NULL, evidence_sha TEXT NOT NULL,
                    approved TEXT NOT NULL, PRIMARY KEY(tool,version),
                    FOREIGN KEY(tool,version) REFERENCES versions);
                CREATE TABLE IF NOT EXISTS repairs (
                    tool TEXT NOT NULL, version INTEGER NOT NULL, parent INTEGER NOT NULL,
                    parent_sha TEXT NOT NULL, revision INTEGER NOT NULL,
                    failure_sha TEXT NOT NULL, failure_path TEXT NOT NULL, reason TEXT NOT NULL,
                    attempt INTEGER NOT NULL, attempt_limit INTEGER NOT NULL,
                    max_seconds INTEGER NOT NULL, plan TEXT NOT NULL, pin TEXT NOT NULL,
                    PRIMARY KEY(tool,version), UNIQUE(tool,parent,attempt),
                    FOREIGN KEY(tool,version) REFERENCES versions,
                    FOREIGN KEY(tool,parent) REFERENCES versions);
                CREATE TABLE IF NOT EXISTS audit (
                    sequence INTEGER PRIMARY KEY, tool TEXT NOT NULL, version INTEGER,
                    action TEXT NOT NULL, at TEXT NOT NULL, revision INTEGER NOT NULL);
            """)

    @contextmanager
    def connection(self, *, write=False):
        if self.path.is_symlink():
            raise LibraryError("The library database must not be a symbolic link.")
        mode = "rw" if write else "ro"
        db = sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _tool(self, db, tool):
        row = db.execute("SELECT * FROM tools WHERE id=?", (tool,)).fetchone()
        if row is None:
            raise LibraryError("Unknown tool ID. Use library list.")
        return row

    def _version(self, db, tool, version):
        row = db.execute(
            """SELECT v.*,s.state FROM versions v JOIN states s
            ON v.tool=s.tool AND v.version=s.version WHERE v.tool=? AND v.version=?""",
            (tool, version),
        ).fetchone()
        if row is None:
            raise LibraryError("Unknown tool version.")
        return row

    def _audit(self, db, tool, version, action):
        db.execute("UPDATE tools SET revision=revision+1 WHERE id=?", (tool,))
        revision = self._tool(db, tool)["revision"]
        db.execute(
            "INSERT INTO audit(tool,version,action,at,revision) VALUES(?,?,?,?,?)",
            (tool, version, action, now(), revision),
        )

    def import_draft(self, candidate: Path, *, origin: str, tool_id=None, display_name=None):
        if not origin.strip() or len(origin) > 2000:
            raise LibraryError("Provide a short public draft origin, such as a build job ID.")
        source = read_bytes(candidate, 262144).decode("utf-8")
        return self._import_source(
            source, origin=origin, tool_id=tool_id, display_name=display_name
        )

    def _job_import(self, db, job_id):
        return db.execute("SELECT tool, version FROM job_imports WHERE job=?", (job_id,)).fetchone()

    def imported_job(self, job_id, *, legacy_sha=None):
        with self.connection(write=legacy_sha is not None) as db:
            record = self._job_import(db, job_id)
            if record is None and legacy_sha is not None:
                # Older interfaces staged the candidate before committing the library version.
                # Match both its origin and bytes before recovering a missing receipt.
                matches = db.execute(
                    "SELECT tool, version FROM versions WHERE origin=? AND sha=? LIMIT 2",
                    ("build job " + job_id, legacy_sha),
                ).fetchall()
                if len(matches) > 1:
                    raise LibraryError(
                        "Multiple versions match this old import. Use version history."
                    )
                if matches:
                    record = matches[0]
                    db.execute(
                        "INSERT INTO job_imports VALUES(?,?,?)",
                        (job_id, record["tool"], record["version"]),
                    )
        return self.review(record["tool"], record["version"]) if record else None

    def import_job_draft(self, job_id, data, *, tool_id=None):
        return self._import_source(
            data.decode("utf-8"), origin="build job " + job_id, tool_id=tool_id, job_id=job_id
        )

    def _import_source(self, source, *, origin, tool_id, display_name=None, job_id=None):
        loaded, _ = check_candidate(source)
        compile_workflow(loaded)
        with self.connection(write=True) as db:
            previous = self._job_import(db, job_id) if job_id is not None else None
            if previous is not None:
                tool_id, version = previous["tool"], previous["version"]
            else:
                tool_id, version = self._insert_draft(
                    db, source, loaded, origin, tool_id, display_name
                )
                if job_id is not None:
                    db.execute("INSERT INTO job_imports VALUES(?,?,?)", (job_id, tool_id, version))
        return self.review(tool_id, version)

    def _insert_draft(self, db, source, loaded, origin, tool_id, display_name):
        if tool_id is None:
            tool_id = uuid4().hex
            try:
                db.execute(
                    "INSERT INTO tools VALUES(?,?,?,?,?,?)",
                    (
                        tool_id,
                        loaded.workflow.name,
                        display_name or loaded.workflow.name,
                        0,
                        None,
                        0,
                    ),
                )
            except sqlite3.IntegrityError:
                raise LibraryError(
                    "Callable name already exists. Import a new version by tool ID."
                ) from None
        tool = self._tool(db, tool_id)
        if loaded.workflow.name != tool["name"]:
            raise LibraryError(
                "Versions must keep the callable name. Create another tool to rename it."
            )
        version = tool["latest"] + 1
        db.execute(
            "INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
            (
                tool_id,
                version,
                source,
                digest(source.encode()),
                loaded.manifest_digest,
                origin,
                now(),
            ),
        )
        db.execute("INSERT INTO states VALUES(?,?,?)", (tool_id, version, "draft"))
        db.execute("UPDATE tools SET latest=? WHERE id=?", (version, tool_id))
        self._audit(db, tool_id, version, "import")
        return tool_id, version

    def review(self, tool, version):
        with self.connection() as db:
            meta = dict(self._tool(db, tool))
            record = dict(self._version(db, tool, version))
            repair = db.execute(
                "SELECT parent, failure_path, pin FROM repairs WHERE tool=? AND version=?",
                (tool, version),
            ).fetchone()
            evidence = db.execute(
                "SELECT * FROM evidence WHERE tool=? AND version=?", (tool, version)
            ).fetchone()
            approval = db.execute(
                "SELECT * FROM approvals WHERE tool=? AND version=?", (tool, version)
            ).fetchone()
        loaded, _ = check_candidate(record.pop("source"))
        return {
            **listing_reads.review(loaded.workflow),
            **({"repair": dict(repair)} if repair else {}),
            "tool": meta,
            "version": record,
            "workflow": loaded.workflow.model_dump(mode="json"),
            "evidence": json.loads(evidence["files"]) if evidence else None,
            "approval": dict(approval) if approval else None,
        }

    def attach_tests(self, tool, version, directory: Path, pin: str):
        files = snapshot(directory)
        with self.connection(write=True) as db:
            row = self._version(db, tool, version)
            if row["state"] != "draft":
                raise LibraryError("Only a fresh draft can receive evidence. Import a new version.")
            if db.execute(
                "SELECT 1 FROM repairs WHERE tool=? AND version=?", (tool, version)
            ).fetchone():
                raise LibraryError("Use repair test to check the break and the original answers.")
            self._record_tests(db, row, files, pin)
        return self.review(tool, version)

    def _record_tests(self, db, row, files, pin, *, require_all=False):
        tool, version = row["tool"], row["version"]
        try:
            report = verify(row["source"], files, pin)
            failed = require_all and any(o.status != "passed" for o in report.observations)
            state = "failed" if failed else "tested"
        except (ValueError, OSError, KeyError):
            state = "failed"
        db.execute(
            "INSERT INTO evidence VALUES(?,?,?,?,?)",
            (tool, version, files, pin, digest(files.encode())),
        )
        db.execute("UPDATE states SET state=? WHERE tool=? AND version=?", (state, tool, version))
        self._audit(db, tool, version, state)
        return state

    def activate(self, tool, version, *, revision, candidate_sha256, approve=False, rollback=False):
        with self.connection(write=True) as db:
            meta = self._tool(db, tool)
            row = self._version(db, tool, version)
            if meta["revision"] != revision or row["sha"] != candidate_sha256:
                raise LibraryError("Review is stale. Read the complete version and review again.")
            if not rollback and version != meta["latest"]:
                raise LibraryError(
                    "A newer draft exists. Review it or explicitly roll back an approved version."
                )
            evidence = db.execute(
                "SELECT * FROM evidence WHERE tool=? AND version=?", (tool, version)
            ).fetchone()
            approval = db.execute(
                "SELECT * FROM approvals WHERE tool=? AND version=?", (tool, version)
            ).fetchone()
            if not evidence or row["state"] not in {"tested", "retired", "published"}:
                raise LibraryError("Publication requires passing evidence for this exact version.")
            repair = db.execute(
                "SELECT * FROM repairs WHERE tool=? AND version=?", (tool, version)
            ).fetchone()
            if repair and not approval:
                if (
                    meta["live"] != repair["parent"]
                    or meta["revision"] != repair["revision"]
                    or evidence["pin"] != repair["pin"]
                ):
                    raise LibraryError("Repair review is stale. Check the current publication.")
                parent, parent_tests = self._published_record(db, meta)
                if parent["sha"] != repair["parent_sha"]:
                    raise LibraryError("The version under repair changed.")
                verify(parent["source"], parent_tests["files"], parent_tests["pin"])
            if rollback and not approval:
                raise LibraryError("Rollback requires a previously approved version.")
            if not rollback and not approve:
                raise LibraryError("Explicit approval of the complete review is required.")
            try:
                verify(row["source"], evidence["files"], evidence["pin"])
            except Exception:
                raise LibraryError(
                    "Saved test evidence no longer verifies. Import and test a new version."
                ) from None
            if approval and approval["evidence_sha"] != digest(evidence["files"].encode()):
                raise LibraryError("Approved evidence has changed.")
            db.execute(
                "INSERT OR IGNORE INTO approvals VALUES(?,?,?,?)",
                (tool, version, digest(evidence["files"].encode()), now()),
            )
            db.execute(
                "UPDATE states SET state='tested' WHERE tool=? AND state='published'", (tool,)
            )
            db.execute(
                "UPDATE states SET state='published' WHERE tool=? AND version=?", (tool, version)
            )
            db.execute("UPDATE tools SET live=? WHERE id=?", (version, tool))
            self._audit(db, tool, version, "rollback" if rollback else "publish")
        return self.review(tool, version)

    def retire(self, tool, *, revision):
        with self.connection(write=True) as db:
            meta = self._tool(db, tool)
            if meta["revision"] != revision or meta["live"] is None:
                raise LibraryError("Review is stale or the tool is already inactive.")
            db.execute(
                "UPDATE states SET state='retired' WHERE tool=? AND version=?", (tool, meta["live"])
            )
            db.execute("UPDATE tools SET live=NULL WHERE id=?", (tool,))
            self._audit(db, tool, meta["live"], "retire")
        return self.list()

    def list(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute("SELECT * FROM tools ORDER BY name")]

    def history(self, tool):
        with self.connection() as db:
            self._tool(db, tool)
            return [
                dict(row)
                for row in db.execute("SELECT * FROM audit WHERE tool=? ORDER BY sequence", (tool,))
            ]

    def _published_record(self, db, meta):
        key = (meta["id"], meta["live"])
        row = self._version(db, *key)
        approval = db.execute("SELECT * FROM approvals WHERE tool=? AND version=?", key).fetchone()
        evidence = db.execute("SELECT * FROM evidence WHERE tool=? AND version=?", key).fetchone()
        if row["state"] != "published" or not approval or not evidence:
            raise LibraryError(
                "Published version has incomplete approval records; no tools registered."
            )
        if (
            not isinstance(evidence["files"], str)
            or evidence["sha"] != approval["evidence_sha"]
            or digest(evidence["files"].encode()) != evidence["sha"]
        ):
            raise LibraryError("Published evidence changed; no tools registered.")
        if not isinstance(row["source"], str) or digest(row["source"].encode()) != row["sha"]:
            raise LibraryError("Published version identity changed; no tools registered.")
        return row, evidence

    def published(self):
        """Load one consistent, validated snapshot; servers retain it until restart."""
        result = []
        verified = {}
        with self.connection() as db:
            for meta in db.execute("SELECT * FROM tools WHERE live IS NOT NULL ORDER BY name"):
                row, evidence = self._published_record(db, meta)
                verify(row["source"], evidence["files"], evidence["pin"])
                loaded, _ = check_candidate(row["source"])
                if (
                    loaded.manifest_digest != row["manifest"]
                    or loaded.workflow.name != meta["name"]
                ):
                    raise LibraryError("Published version identity changed; no tools registered.")
                publication = Publication(meta["id"], meta["live"], row["sha"])
                verified[publication] = (row["manifest"], evidence["sha"], evidence["pin"])
                result.append(LoadedWorkflow(loaded.workflow, loaded.manifest_digest, publication))
        self._verified = verified
        return tuple(result)

    def is_current(self, loaded: LoadedWorkflow) -> bool:
        """Recheck one member of this library's verified snapshot without rebuilding evidence."""
        publication = loaded.publication
        if publication is None or (expected := self._verified.get(publication)) is None:
            return False
        manifest, evidence_sha, plan_sha = expected
        try:
            if loaded.manifest_digest != manifest or manifest_digest(loaded.workflow) != manifest:
                return False
            # A profile approval can change independently of the library database.
            validate_workflow_policy(loaded.workflow)
            with self.connection() as db:
                meta = self._tool(db, publication.tool_id)
                if meta["live"] != publication.version or meta["name"] != loaded.workflow.name:
                    return False
                row, evidence = self._published_record(db, meta)
                return (
                    row["sha"] == publication.candidate_sha256
                    and row["manifest"] == manifest
                    and evidence["sha"] == evidence_sha
                    and evidence["pin"] == plan_sha
                )
        except (OSError, sqlite3.Error, ValueError, WorkflowValidationError):
            return False
