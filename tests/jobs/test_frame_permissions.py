"""User-supplied grants never originate in page samples or model proposals."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from browser_to_mcp.builder.contracts import Proposal, check_task
from browser_to_mcp.jobs.models import Budgets, JobError, Retrieval
from browser_to_mcp.jobs.store import JobStore
from browser_to_mcp.observation.child_document import ChildStop, _read, isolated_document
from browser_to_mcp.observation.children import Budget

ROOT = "https://board.example/jobs"
CHILD = "https://list.example/open"
GRANT = {"parent_url": ROOT, "selector": "iframe#jobs", "url": CHILD}
TASK = dict(
    name="jobs",
    description="Find public roles",
    start_url=ROOT,
    allowed_domains=["board.example"],
    inputs={},
    fields={"title": {"description": "Title"}},
    shape="array",
)


def test_frame_is_not_a_domain_grant_or_model_capability(tmp_path):
    legacy, _ = check_task(TASK)
    assert "frame_reads" not in legacy.model_dump()
    request = dict(TASK, frame_reads=[GRANT])
    checked, _ = check_task(request)
    assert checked.allowed_domains == ["board.example"]
    with pytest.raises(ValidationError):
        Proposal(status="draft", frame_reads=[GRANT])
    store = JobStore(tmp_path / "temporary", temporary=True)
    for retrieval in (None, Retrieval(static_only=True)):
        with pytest.raises(JobError):
            store.start_task(
                str(uuid4()), request, Budgets(browser_actions=10), retrieval=retrieval
            )


@pytest.mark.parametrize(
    "url",
    [
        "https://user:private@board.example/jobs",
        "https://list.example/open?token=PRIVATE",
        "https://list.example/{{query}}",
        "http://list.example/jobs",
        "https://localhost/jobs",
        "https://127.0.0.1/jobs",
        "https://[::1]/jobs",
        "https://169.254.169.254/jobs",
        "https://list.example/open#one",
        "https://list.example/sign-in",
        "javascript:alert(1)",
        "data:text/html,yes",
        "about:blank",
        ROOT,
    ],
)
def test_only_exact_public_destinations(url):
    with pytest.raises(JobError):
        check_task(dict(TASK, frame_reads=[dict(GRANT, url=url)]))


@pytest.mark.parametrize(
    "rules",
    [
        [dict(GRANT, selector="iframe, *")],
        [dict(GRANT, method="POST")],
        [dict(GRANT, parent_url=ROOT + "/other")],
        [GRANT, dict(GRANT, url=CHILD + "/two")],
        [GRANT, dict(GRANT, selector="iframe.other")],
        [dict(GRANT, parent_url=CHILD + "/two"), dict(GRANT, parent_url=CHILD, url=CHILD + "/two")],
        [
            dict(GRANT, parent_url=ROOT if i == 0 else CHILD + str(i - 1), url=CHILD + str(i))
            for i in range(4)
        ],
    ],
)
def test_ambiguous_cyclic_or_unbounded_grants_fail_closed(rules):
    with pytest.raises(JobError):
        check_task(dict(TASK, frame_reads=rules))


def test_shared_child_limits_and_isolated_context_cleanup_on_cancellation():
    async def check():
        budget = Budget(None, remaining=5)

        def response():
            return httpx.Response(
                200, headers={"Content-Type": "text/html"}, stream=httpx.ByteStream(b"abc")
            )

        assert await _read(response(), budget) == "abc"
        with pytest.raises(ChildStop, match="budget"):
            await _read(response(), budget)
        budget = Budget(None)
        for _ in range(8):
            budget.reserve()
        with pytest.raises(ChildStop, match="budget"):
            budget.reserve()

        browser = AsyncMock()
        context = browser.new_context.return_value
        context.new_page.side_effect = asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            async with isolated_document(browser, CHILD, "<body>test</body>"):
                pytest.fail("Cancelled child page reached extraction")
        context.close.assert_awaited_once()

    asyncio.run(check())
