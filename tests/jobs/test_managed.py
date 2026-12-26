"""Managed execution is opt-in, scoped to submitted IDs and safe around other owners."""

import asyncio
from uuid import uuid4

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from browser_to_mcp.jobs.managed import ManagedJobs
from browser_to_mcp.jobs.mcp import create_job_server
from browser_to_mcp.jobs.models import Budgets, JobError
from browser_to_mcp.jobs.worker import worker_lock


def test_only_submitted_jobs_advance_and_review_is_still_required(store, candidate):
    unrelated = store.start(str(uuid4()), candidate, Budgets())

    async def check():
        async with create_connected_server_and_client_session(
            create_job_server(store.directory, managed=True)
        ) as client:

            async def call(name, **arguments):
                reply = await client.call_tool(name, arguments)
                assert not reply.isError, reply
                return reply.structuredContent

            assert await call("read_build_job", job_id=unrelated["id"]) == unrelated
            with worker_lock(store):
                job = await call("start_build_job", request_key=str(uuid4()), candidate=candidate)
                job_id = job["id"]
                await asyncio.sleep(0.3)
                assert store.read(job_id)["state"] == "queued"

            async def poll():
                async with asyncio.timeout(15):
                    while True:
                        state = await call("read_build_job", job_id=job_id)
                        if state["state"] not in {"queued", "running"}:
                            return state
                        await asyncio.sleep(0.05)

            ready = await poll()
            assert ready["state"] == "ready_for_review"
            assert "preview" not in ready
            await call(
                "answer_build_job",
                job_id=job_id,
                question_id=ready["question"]["id"],
                revision=ready["revision"],
                value="keep",
            )
            assert (await poll())["state"] == "completed"
        assert store.read(unrelated["id"]) == unrelated

    asyncio.run(check())


def temporary_request():
    return dict(
        request_key=str(uuid4()),
        generation="client",
        task=dict(
            name="read_jobs",
            start_url="https://example.org/jobs",
            description="Read jobs",
            allowed_domains=["example.org"],
            inputs={},
            fields={"title": {"description": "Job title"}},
            shape="array",
        ),
    )


def test_temporary_build_cannot_silently_switch_to_persistent_or_paid(store):
    manager = ManagedJobs(store)
    arguments = temporary_request()
    first = manager.invoke("start-task", arguments, temporary=True)
    assert first == manager.invoke("start-task", arguments, temporary=True)
    for override, code in [
        (dict(generation="provider", request_key=str(uuid4())), "temporary_task"),
        (
            dict(task={**arguments["task"], "max_pages": 2}, request_key=str(uuid4())),
            "temporary_task",
        ),
        (dict(budgets={"browser_actions": 2}), "conflict"),
    ]:
        with pytest.raises(JobError) as caught:
            manager.invoke("start-task", {**arguments, **override}, temporary=True)
        assert caught.value.code == code
    with pytest.raises(JobError, match="already used"):
        manager.invoke("start-task", arguments)
    manager.invoke("cancel", {"job_id": first["id"]})
    manager._collect()
    assert not store.directory.exists()


def test_external_server_refuses_temporary_instead_of_saving(store):
    async def check():
        async with create_connected_server_and_client_session(
            create_job_server(store.directory)
        ) as client:
            response = await client.call_tool(
                "start_task_build_job", {**temporary_request(), "temporary": True}
            )
            assert response.isError and response.structuredContent["code"] == "temporary_task"
        assert not store.directory.exists()

    asyncio.run(check())


def test_idle_temporary_preview_expires_without_polling(store):
    async def check():
        manager = ManagedJobs(store)
        async with manager.lifespan(None):
            payload = temporary_request()
            del payload["task"]["shape"]
            payload["budgets"] = {"wall_seconds": 2}
            job = manager.invoke("start-task", payload, temporary=True)
            directory = manager._temporary[job["id"]].store.directory
            async with asyncio.timeout(8):
                while directory.exists():
                    await asyncio.sleep(0.05)
            result = manager.invoke("read", {"job_id": job["id"]})
            assert result["error"]["code"] == "budget_wall_seconds"
            assert not store.directory.exists()

    asyncio.run(check())


def test_persistent_receipt_cannot_be_replayed_as_a_temporary_job(store):
    manager = ManagedJobs(store)
    arguments = temporary_request()
    original = manager.invoke("start-task", arguments)
    with pytest.raises(JobError, match="already used"):
        manager.invoke("start-task", arguments, temporary=True)
    assert manager.invoke("read", {"job_id": original["id"]}) == original


def test_temporary_store_setup_failure_is_redacted(store, monkeypatch):
    def denied(**kwargs):
        raise PermissionError("secret path")

    monkeypatch.setattr("browser_to_mcp.jobs.managed.TemporaryDirectory", denied)
    with pytest.raises(JobError) as failure:
        ManagedJobs(store).invoke("start-task", temporary_request(), temporary=True)
    assert failure.value.code == "store_unavailable"
    assert "secret" not in str(failure.value)
    assert not store.directory.exists()


def test_recover_only_abandoned_private_reads(tmp_path, monkeypatch):
    from browser_to_mcp.jobs import disposal

    monkeypatch.setattr(disposal, "gettempdir", lambda: str(tmp_path))
    abandoned, live, unrelated = [
        tmp_path / (disposal.PREFIX + x) for x in ("old", "live", "other")
    ]
    for path in (abandoned, live, unrelated):
        path.mkdir(mode=0o700)
        (path / "data").write_text("private")
    disposal.lease(abandoned).close()
    (unrelated / disposal.MARKER).symlink_to(abandoned / disposal.MARKER)
    (tmp_path / (disposal.PREFIX + "link")).symlink_to(live)
    with disposal.lease(live):
        disposal.recover_abandoned()
        assert not abandoned.exists()
        assert (live / "data").is_file()
        assert (unrelated / "data").is_file()


def test_managed_retrieval_guards_and_receipts(store):
    manager = ManagedJobs(store)
    request = temporary_request() | {"retrieval": {"count": 12}}
    for forbidden in [
        {"generation": "provider"},
        {"retrieval": {"count": True}},
        {"retrieval": {"count": 501}},
        {"task": request["task"] | {"max_items": 11}},
        {
            "task": request["task"] | {"paging_mode": "scroll", "unique_by": "title"},
            "retrieval": {"count": 12, "static_only": True},
        },
    ]:
        with pytest.raises(JobError):
            manager.invoke("start-task", request | forbidden, temporary=True)
    job = manager.invoke("start-task", request, temporary=True)
    with pytest.raises(JobError, match="already used"):
        manager.invoke("start-task", request | {"retrieval": {"count": 13}}, temporary=True)
    manager.invoke("cancel", {"job_id": job["id"]})
    manager._collect()
    assert not store.directory.exists()


def test_live_disposable_and_retained_retrievals_are_isolated(store):
    manager = ManagedJobs(store)
    payload = temporary_request() | {"retrieval": {"count": 3}}
    saved = manager.invoke("start-task", payload)
    disposable = [
        manager.invoke("start-task", payload | {"request_key": str(uuid4())}, temporary=True)
        for _ in range(2)
    ]
    first, second = [job["id"] for job in disposable]
    directories = [manager._temporary[job["id"]].store.directory for job in disposable]
    assert len({*directories, store.directory}) == 3
    for job_id, directory in zip((first, second), directories, strict=True):
        assert directory.exists()
        manager.invoke("cancel", {"job_id": job_id})
        manager._collect()
        assert not directory.exists()
        assert store.read(saved["id"]) == saved
