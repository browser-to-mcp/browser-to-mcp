"""Connection-scoped scheduling for the local jobs MCP server."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from tempfile import TemporaryDirectory
from typing import BinaryIO

from .api import dispatch
from .disposal import PREFIX, lease, recover_abandoned
from .models import TERMINAL, JobError, State
from .store import JobStore
from .worker import work

# Keep receipts and checked responses in memory for idempotent reads until disconnect.
MAX_TEMPORARY_JOBS = 32


@dataclass(frozen=True)
class DisposableJob:
    directory: TemporaryDirectory
    store: JobStore
    deadline: float
    owner: BinaryIO

    def cleanup(self):
        try:
            self.directory.cleanup()
        finally:
            self.owner.close()

    def snapshot(self, result):
        if result["state"] == State.COMPLETED and "retrieval" not in result:
            result["preview"] = self.store.internal(result["id"])["preview"]
        return {**result, "temporary": True}


class ManagedJobs:
    """Only a submission or resume can schedule a phase. Polling never starts work."""

    def __init__(self, store: JobStore):
        self.store = store
        self._pending: dict[str, JobStore] = {}
        self._temporary: dict[str, DisposableJob] = {}
        self._receipts: dict[str, tuple[str, str]] = {}
        self._persistent_keys: set[str] = set()
        self._results: dict[str, dict] = {}
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()

    @asynccontextmanager
    async def lifespan(self, server):
        recover_abandoned()
        runner = asyncio.create_task(self._run())
        try:
            yield {}
        finally:
            self._stop.set()
            self._wake.set()
            try:
                await runner
            finally:
                for preview in self._temporary.values():
                    preview.cleanup()
                self._temporary.clear()
                self._results.clear()
                self._receipts.clear()
                self._persistent_keys.clear()
                self._pending.clear()

    def _start_temporary(self, arguments):
        key = arguments["request_key"]
        if key in self._persistent_keys:
            raise JobError("conflict")
        digest = hashlib.sha256(json.dumps(arguments, sort_keys=True).encode()).hexdigest()
        if key in self._receipts:
            previous, job_id = self._receipts[key]
            if previous != digest:
                raise JobError("conflict")
            return self.invoke("read", {"job_id": job_id})
        if len(self._receipts) >= MAX_TEMPORARY_JOBS:
            raise JobError("capacity")
        try:
            directory = TemporaryDirectory(prefix=PREFIX)
        except OSError:
            raise JobError("store_unavailable") from None
        store = JobStore(directory.name, temporary=True)
        try:
            owner = lease(store.directory)
        except OSError:
            directory.cleanup()
            raise JobError("store_unavailable") from None
        store.lease_fd = owner.fileno()
        try:
            job = dispatch(store, "start-task", arguments)
        except BaseException:
            owner.close()
            directory.cleanup()
            raise
        job_id = job["id"]
        self._temporary[job_id] = DisposableJob(directory, store, job["deadline"], owner)
        self._receipts[key] = digest, job_id
        self._schedule(store, job_id)
        return {**job, "temporary": True}

    def invoke(self, operation, arguments, *, temporary=False):
        if temporary:
            if operation != "start-task":
                raise JobError("temporary_task")
            return self._start_temporary(arguments)
        if arguments.get("request_key") in self._receipts:
            raise JobError("conflict")
        job_id = arguments.get("job_id")
        if job_id in self._results:
            if operation in {"read", "cancel"}:
                return self._results[job_id]
            raise JobError("invalid_transition")
        preview = self._temporary.get(job_id)
        store = preview.store if preview else self.store
        result = dispatch(store, operation, arguments)
        if operation in {"start", "start-task"}:
            self._persistent_keys.add(arguments["request_key"])
        if operation in {"start", "start-task", "answer", "submit-proposal"}:
            if result["state"] == State.QUEUED:
                self._schedule(store, result["id"])
        if preview and operation != "context":
            if result["state"] in TERMINAL:
                # Let the phase supervisor reap Chromium before deleting its store.
                self._wake.set()
            return preview.snapshot(result)
        return result

    def _schedule(self, store, job_id):
        self._pending[job_id] = store
        self._wake.set()

    def _collect(self):
        for job_id, preview in list(self._temporary.items()):
            if time.time() >= preview.deadline:
                preview.store.maintain()
            job = preview.store.read(job_id)
            if job["state"] in TERMINAL:
                snapshot = preview.snapshot(job)
                preview.cleanup()
                self._results[job_id] = snapshot
                self._pending.pop(job_id, None)
                del self._temporary[job_id]

    def _next_wakeup(self):
        if self._pending:
            return 0.25
        if self._temporary:
            return max(0, min(p.deadline for p in self._temporary.values()) - time.time())
        return None

    async def _run(self):
        while not self._stop.is_set():
            self._wake.clear()
            self._collect()
            for job_id in list(self._pending):
                if self._stop.is_set():
                    return
                store = self._pending.pop(job_id, None)
                if store is None:
                    continue
                try:
                    await work(store, self._stop, job_id=job_id)
                except JobError as error:
                    # A dashboard, foreground worker or another session may own the lock.
                    # Leave it in charge. If it exits first, only claim this queued job.
                    if error.code == "worker_busy" and store.read(job_id)["state"] == State.QUEUED:
                        self._pending[job_id] = store
                    elif error.code != "worker_busy":
                        store.finish_failure(job_id, error.code)
                self._collect()
            try:
                await asyncio.wait_for(self._wake.wait(), self._next_wakeup())
            except TimeoutError:
                pass
