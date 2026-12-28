"""Saving a listing must not turn a one-page HTML read into a scripted visit."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from builder_site import proposal, task

from browser_to_mcp.browser_policy import BrowserBoundary
from browser_to_mcp.builder.contracts import check_task, make_candidate
from browser_to_mcp.cli import run
from browser_to_mcp.compiler import compile_workflow
from browser_to_mcp.jobs.candidate import check_candidate
from browser_to_mcp.jobs.models import Budgets, JobError, Retrieval
from browser_to_mcp.jobs.retrieval import static_read, static_retrieval
from browser_to_mcp.loader import load_workflow
from browser_to_mcp.models import Workflow
from browser_to_mcp.operations.navigation import navigate
from browser_to_mcp.paging import PagingPermissionError
from browser_to_mcp.replay import WorkflowExecutionError, execute_steps
from browser_to_mcp.validation import WorkflowValidationError, validate_workflow_policy


def listing():
    return task("http://127.0.0.1:1234", max_pages=1) | {"inputs": {}}


def candidate(static=True):
    plan = proposal(paged=False) | {"bindings": {}}
    return make_candidate(check_task(listing())[0], json.dumps(plan), static_only=static)


def test_static_restriction_is_reviewed_and_pinned(tmp_path, capsys):
    static, data = candidate()
    normal, original = candidate(False)
    assert b"static_only" not in original
    assert b"static_only: true" in data
    assert normal.manifest_digest != static.manifest_digest
    assert check_candidate(data.decode()) == (static, data)
    assert check_candidate(data.decode().replace("static_only: true", "static_only: false")) == (
        normal,
        original,
    )
    path = tmp_path / "listing.yaml"
    path.write_bytes(data)
    assert load_workflow(path) == static
    assert "scripts" in compile_workflow(static).description
    assert run(["dry-run", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["static_only"] is True


def test_preview_or_model_cannot_set_the_saved_mode():
    preview = {"temporary": True}
    assert static_read(preview) and not static_retrieval(preview)
    plan = proposal(paged=False) | {"bindings": {}, "static_only": False}
    with pytest.raises(JobError) as error:
        make_candidate(check_task(listing())[0], json.dumps(plan), static_only=True)
    assert error.value.code == "invalid_proposal"
    _, data = candidate()
    with pytest.raises(JobError):
        check_candidate(data.decode().replace("static_only: true", 'static_only: "true"'))


@pytest.mark.parametrize(
    "grant",
    [
        {"read_profile": "extra_feed"},
        {"resource_hosts": [{"host": "assets.example.org", "resource_type": "stylesheet"}]},
        {
            "frame_reads": [
                {
                    "parent_url": "https://example.org/jobs",
                    "selector": "iframe",
                    "url": "https://example.org/frame",
                }
            ]
        },
    ],
)
def test_static_cannot_be_combined_with_another_read(grant):
    loaded, _ = candidate()
    raw = loaded.workflow.model_dump()
    raw["permissions"].update(grant)
    with pytest.raises(WorkflowValidationError) as error:
        validate_workflow_policy(Workflow.model_validate(raw))
    assert error.value.path == "permissions.static_only"


@pytest.mark.parametrize("pages", [1, 2])
def test_static_requires_a_fixed_single_page(pages):
    request = task("http://127.0.0.1:1234", max_pages=pages)
    draft, _ = make_candidate(check_task(request)[0], json.dumps(proposal(paged=pages > 1)))
    draft.workflow.permissions.static_only = True
    with pytest.raises(WorkflowValidationError) as error:
        compile_workflow(draft)
    assert error.value.path == "permissions.static_only"


def test_old_retained_html_job_cannot_import_an_unmarked_draft(store):
    job = store.start_task(
        str(uuid4()), listing(), Budgets(browser_actions=7), retrieval=Retrieval(static_only=True)
    )
    assert store.claim()["id"] == job["id"]
    old, data = candidate(False)
    store.save_draft(job["id"], data, old.manifest_digest)
    with pytest.raises(JobError, match="Rebuild"):
        store.read_artifact(job["id"], "draft")


@pytest.mark.parametrize("protected", [False, True])
def test_navigation_refuses_missing_or_script_enabled_context(protected):
    workflow = candidate()[0].workflow
    page = AsyncMock()
    boundary = BrowserBoundary(workflow.permissions.allowed_domains) if protected else None
    first = workflow.steps[0]
    with pytest.raises(PagingPermissionError, match="scripts disabled"):
        asyncio.run(navigate(page, workflow, first, first.url, None, boundary))
    page.goto.assert_not_called()


@pytest.mark.parametrize("status", [None, 404])
def test_static_replay_pins_url_and_refuses_unavailable_listing(status):
    workflow = candidate()[0].workflow
    page = AsyncMock()
    page.goto.return_value = None if status is None else Mock(status=status)
    boundary = BrowserBoundary(workflow.permissions.allowed_domains, document_only=True)
    boundary.expect_document = Mock(wraps=boundary.expect_document)
    with pytest.raises(WorkflowExecutionError) as error:
        asyncio.run(execute_steps(page, workflow, {}, boundary=boundary))
    assert error.value.path == "steps.open"
    boundary.expect_document.assert_called_once_with(workflow.steps[0].url)
    page.goto.assert_awaited_once()
    page.evaluate.assert_not_called()
