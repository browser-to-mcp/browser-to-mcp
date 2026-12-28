"""One fixed job search shared by the release and installed-package tests."""

from uuid import uuid4

from test_managed_mcp import call, poll

BOARD = """
<link rel="stylesheet" href="/board.css">
<main>
  <article><a class="title" href="/jobs/1">Designer</a></article>
  <article><a class="title" href="/jobs/2">Designer</a></article>
  <article><a class="title" href="/jobs/2">Designer</a></article>
</main>
<script>document.querySelector("article a").textContent = "From script"</script>
"""


def expected(base, first_title="Designer"):
    return [
        {"title": first_title, "job_url": base + "/jobs/1"},
        {"title": "Designer", "job_url": base + "/jobs/2"},
    ]


async def build(session, base, *, static_only, temporary):
    job = await call(
        session,
        "start_task_build_job",
        request_key=str(uuid4()),
        task=dict(
            name="job_search",
            start_url=base + "/jobs",
            description="List job titles and links in page order.",
            allowed_domains=["127.0.0.1"],
            inputs={},
            shape="array",
            unique_by="job_url",
            allow_empty=True,
            fields={
                "title": {"description": "Job title"},
                "job_url": {"description": "Job link", "link_path_prefix": "/jobs/"},
            },
        ),
        retrieve=True,
        static_only=static_only,
        temporary=temporary,
        budgets={"browser_actions": 7},
    )
    key = job["id"]
    waiting = await poll(session, key)
    assert waiting["state"] == "waiting_for_input", waiting
    context = await call(session, "read_task_context", job_id=key)
    await call(
        session,
        "submit_task_proposal",
        job_id=key,
        question_id=context["question_id"],
        revision=context["revision"],
        proposal=dict(
            status="draft",
            area="main",
            record=dict(
                rows="article",
                fields={
                    "title": {"selector": ".title"},
                    "job_url": {"selector": "a", "source": "href", "path_prefix": "/jobs/"},
                },
                empty_selector=".empty",
                duplicates="deduplicate",
                unique_by="job_url",
            ),
        ),
    )
    ready = await poll(session, key)
    assert ready["state"] == ("completed" if temporary else "ready_for_review"), ready
    assert ready["usage"]["model_requests"] == 0
    return ready


def plan(base):
    return dict(
        name="Check the job board",
        requirements_source="First page, one row per job link",
        expectations_source="Two different openings with the same title",
        mode="controlled",
        not_applicable={
            name: "Fixed single-page search"
            for name in ("changed_inputs", "invalid_input", "combined_filters", "multiple_pages")
        },
        cases=[
            dict(
                id="jobs",
                covers=["demonstration"],
                inputs={},
                expected=dict(outcome="outputs", outputs={"result": expected(base)}),
            ),
            dict(
                id="empty",
                covers=["zero_results"],
                inputs={},
                expected=dict(outcome="outputs", outputs={"result": []}),
            ),
            dict(
                id="broken",
                covers=["changed_page"],
                inputs={},
                expected=dict(outcome="error", category="assertion", path="outputs.result.0.title"),
            ),
        ],
    )


async def keep(session, saved):
    await call(
        session,
        "answer_build_job",
        job_id=saved["id"],
        question_id=saved["question"]["id"],
        revision=saved["revision"],
        value="keep",
    )
    assert (await poll(session, saved["id"]))["state"] == "completed"


def prepare_checks(site):
    site.documents["empty_board"] = '<main><p class="empty">No openings</p></main>'
    site.documents["broken_board"] = (
        '<main><article><a href="/jobs/1">New layout</a></article></main>'
    )
    site.scenarios = ["normal", "empty_board", "broken_board"]
    site.hits.clear()
