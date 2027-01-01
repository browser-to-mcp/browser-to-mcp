import asyncio
import json
import os
from pathlib import Path
from time import monotonic

from builder_site import proposal, task
from evaluation_site import candidate, write_candidate
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pilot import PROPOSAL, pilot, plan
from playwright.async_api import async_playwright, expect
from test_security import interface

from browser_to_mcp.builder.contracts import TaskRequest, make_candidate
from browser_to_mcp.compiler import compile_workflow


def test_run_form_omits_optional_page_limit_and_accepts_explicit_override(tmp_path):
    loaded, _ = make_candidate(
        TaskRequest.model_validate(
            task("http://127.0.0.1:12345", max_pages=20, max_pages_input="max_pages")
        ),
        json.dumps(proposal()),
    )
    compiled = compile_workflow(loaded)
    submitted = []

    async def exercise(server):
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()

            async def api(route):
                request = route.request.post_data_json
                operation = request["operation"]
                if operation == "status":
                    result = dict(
                        worker_ready=False,
                        jobs=[],
                        operations=[],
                        mcp_servers={},
                        tools=[
                            dict(
                                id="demo", name="Catalog", display_name="Catalog", live=1, latest=1
                            )
                        ],
                    )
                elif operation == "review":
                    # Loading tool details is asynchronous, including on slower CI workers.
                    await asyncio.sleep(0.15)
                    result = {
                        "tool": {"id": "demo"},
                        "version": {"version": 1, "sha": "candidate-hash"},
                        "workflow": loaded.workflow.model_dump(mode="json"),
                    }
                else:
                    assert operation == "run"
                    args = request["arguments"]
                    assert args["tool_id"] == "demo"
                    assert args["version"] == 1
                    assert args["candidate_sha256"] == "candidate-hash"
                    submitted.append(compiled.input_model.model_validate(args["inputs"]))
                    result = {"operation_id": "demo-run"}
                await route.fulfill(json=result)

            # Isolate form behavior; validate submissions with the real tool input model.
            await page.route("**/api", api)
            await page.goto(server.url)
            await page.get_by_role("button", name="Run tool", exact=True).click()
            inputs = page.get_by_label("Inputs (JSON)", exact=True)
            await expect(inputs).to_have_value(json.dumps({"query": ""}, indent=2))
            await page.locator("#run-fields input[aria-label=query]").fill("notebook")
            assert json.loads(await inputs.input_value()) == {"query": "notebook"}
            await page.get_by_role("button", name="Run published version").click()
            await until(lambda: len(submitted) == 1)
            assert submitted[0].max_pages == 20
            await expect(page.locator("#runs")).to_be_visible()
            await page.get_by_role("button", name="Tools", exact=True).click()
            await page.get_by_role("button", name="Run tool", exact=True).click()
            await expect(inputs).to_have_value(json.dumps({"query": ""}, indent=2))
            await inputs.fill('{"query":"notebook","max_pages":1}')
            await expect(page.locator("#run-fields input[aria-label=max_pages]")).to_have_value("1")
            await page.get_by_role("button", name="Run published version").click()
            await until(lambda: len(submitted) == 2)
            assert submitted[1].max_pages == 1
            await browser.close()

    with interface(tmp_path) as (_, server):
        asyncio.run(exercise(server))


def test_run_form_offers_only_reviewed_listing_choices(tmp_path):
    async def exercise(server):
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            submitted = []
            tools = [
                dict(id=name, name=name, display_name=name, live=1, latest=1)
                for name in ("HTML", "JSON")
            ]

            async def api(route):
                request = route.request.post_data_json
                op = request["operation"]
                if op == "status":
                    result = dict(
                        worker_ready=False, jobs=[], operations=[], mcp_servers={}, tools=tools
                    )
                elif op == "review":
                    name = request["arguments"]["tool_id"]
                    spec = dict(type="string", required=True)
                    workflow = dict(steps=[], inputs={"topic": spec}, description="Index")
                    if name == "HTML":
                        spec["page_choices"] = ["Pines", "Oaks"]
                    else:
                        workflow["http"] = dict(
                            listing_only=True, choices={"Maps": {"id": "1"}, "Art": {"id": "2"}}
                        )
                    result = dict(
                        tool=dict(id=name), version=dict(version=1, sha="test"), workflow=workflow
                    )
                else:
                    assert op == "run"
                    submitted.append(request["arguments"]["inputs"])
                    result = {"operation_id": "demo-run"}
                await route.fulfill(json=result)

            await page.route("**/api", api)
            await page.goto(server.url)
            for index, labels in enumerate((["Pines", "Oaks"], ["Maps", "Art"])):
                await page.get_by_role("button", name="Run tool", exact=True).nth(index).click()
                control = page.locator("#run-fields select[aria-label=topic]")
                editor = page.locator("#run-inputs")
                await expect(control).to_have_value("")
                assert await control.locator("option").all_text_contents() == [
                    "Choose a reviewed value",
                    *labels,
                ]
                await editor.fill(json.dumps({"topic": labels[0]}))
                await expect(control).to_have_value(labels[0])
                for unknown in ("unknown", [labels[0]]):
                    await editor.fill(json.dumps({"topic": unknown}))
                    assert not await control.evaluate("el => el.checkValidity()")
                await control.select_option(labels[1])
                assert json.loads(await editor.input_value()) == {"topic": labels[1]}
                await page.get_by_role("button", name="Run published version").click()
                await expect(page.locator("#runs")).to_be_visible()
                assert submitted[index] == {"topic": labels[1]}
                await page.get_by_role("button", name="Tools", exact=True).click()
            await browser.close()

    with interface(tmp_path) as (_, server):
        asyncio.run(exercise(server))


def test_title_feed_form_uses_only_the_approved_page_and_one_title_field(tmp_path):
    async def exercise(server):
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            submitted = []

            async def api(route):
                request = route.request.post_data_json
                if request["operation"] == "start":
                    submitted.append(request["arguments"])
                    await route.fulfill(json={"id": "draft"})
                else:
                    await route.fallback()

            await page.route("**/api", api)
            await page.goto(server.url)
            await page.get_by_role("button", name="New task", exact=True).click()
            await page.get_by_label("Tool name", exact=True).fill("list_titles")
            await page.get_by_label("Starting URL", exact=True).fill("https://jobs.example.test/")
            await page.get_by_label("What should the tool do?").fill("Read distinct job titles")
            await page.get_by_label("Allowed website hostnames").fill("jobs.example.test")
            feed = page.get_by_label("Read distinct titles from a reviewed feed")
            await expect(feed).not_to_be_checked()
            await page.get_by_label("Maximum pages").fill("3")
            await page.get_by_label("Creation mode").select_option("provider")
            await feed.check()
            await expect(page.locator("#page-options")).to_be_hidden()
            await feed.uncheck()
            await expect(page.get_by_label("Maximum pages")).to_have_value("3")
            await feed.check()
            await page.get_by_role("button", name="Start build").click()
            await until(lambda: submitted)
            assert submitted[0]["generation"] == "client"
            assert submitted[0]["task"] == {
                "name": "list_titles",
                "description": "Read distinct job titles",
                "start_url": "https://jobs.example.test/",
                "allowed_domains": ["jobs.example.test"],
                "feed_only": True,
                "shape": "array",
                "inputs": {},
                "fields": {"title": {"description": "Listing title"}},
            }
            await browser.close()

    with interface(tmp_path) as (_, server):
        asyncio.run(exercise(server))


def test_library_filters_and_results_keep_web_content_inert(tmp_path):
    title = "<strong>Untrusted product</strong>"
    record = {"name": title, "price": 0, "available": False}
    outputs = {
        "products": [record],
        "collection": {"complete": False, "pages_read": 1, "stop_reason": "page_limit"},
    }
    operations = [
        {"id": "result", "kind": "run", "state": "completed", "result": {"outputs": outputs}},
        {
            "id": "lookup",
            "kind": "run",
            "state": "completed",
            "result": {
                "attempts": [
                    {
                        "method": "http",
                        "duration_seconds": 0.03,
                        "outcome": "invalid_output",
                        "path": "outputs.price",
                    },
                    {"method": "playwright", "duration_seconds": 0.41, "outcome": "completed"},
                ],
                "final_method": "playwright",
                "recovery": {
                    "original_failure": "invalid_output",
                    "strategies": ["http", "playwright"],
                    "remaining": {"wall_seconds": 9.4},
                    "outcome": "completed",
                },
                "outputs": {"title": title, "available": False},
            },
        },
        {
            "id": "error",
            "kind": "run",
            "state": "completed",
            "result": {"status": "failed", "category": "permission", "message": "Blocked"},
        },
        {
            "id": "titles",
            "kind": "run",
            "state": "completed",
            "result": {
                "verification": {
                    "result": dict(
                        stage="execution",
                        scope="feed",
                        evidence="feed_order",
                        request_satisfied=False,
                        stop_reason="feed_only",
                        inspected=3,
                        returned=2,
                        unique_records=2,
                        method="playwright",
                        duration_seconds=0.25,
                    )
                }
            },
        },
        {
            "id": "title-checks",
            "kind": "evaluate",
            "state": "completed",
            "result": {"report": {"eligible": True, "verification_scope": "feed_order"}},
        },
        {
            "id": "preview-error",
            "kind": "preview",
            "state": "completed",
            "result": {
                "status": "failed",
                "category": "permission",
                "message": "Blocked",
                "verification": {
                    "products": {
                        "stage": "preview",
                        "evidence": "unknown",
                        "request_satisfied": None,
                        "stop_reason": "blocked",
                        "requested_count": 20,
                        "returned": 0,
                        "method": "playwright",
                        "duration_seconds": 0.25,
                        "frames": [
                            dict(
                                stage="preview",
                                relationship="listing",
                                host="embed.example",
                                action="blocked",
                                trigger="redirect",
                            )
                        ],
                    }
                },
            },
        },
    ]

    async def exercise(server):
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            await page.add_init_script(
                "Object.defineProperty(navigator, 'clipboard', {"
                "value: {writeText: async text => { window.copied = text; }}})"
            )

            async def status(route):
                await route.fulfill(
                    json={
                        "worker_ready": True,
                        "tools": [
                            dict(id="a", name="books", display_name="Catalog", live=1, latest=2),
                            dict(id="b", name="search", display_name="News", live=None, latest=1),
                        ],
                        "jobs": [],
                        "operations": operations,
                    }
                )

            await page.route("**/api", status)
            await page.goto(server.url)
            await expect(page.locator("#tool-list article")).to_have_count(2)
            await page.get_by_label("Search tools").fill("BOOKS")
            await expect(page.locator("#tool-list article:visible")).to_have_count(1)
            await page.get_by_label("Filter tools").select_option("offline")
            await expect(page.locator("#no-match")).to_be_visible()
            await page.get_by_label("Search tools").clear()
            await expect(page.get_by_role("button", name="Run tool")).to_have_count(0)
            await page.get_by_role("button", name="Run history", exact=True).click()
            lookup = page.locator("#run-list article").nth(1)
            await expect(lookup.locator(".summary")).to_have_text(
                [
                    "HTTP · invalid output · outputs.price · 0.03 s",
                    "Playwright · Result returned · 0.41 s",
                    "invalid output · http → playwright · completed · 9 s left",
                ]
            )
            result = page.locator("#run-list article").first
            await expect(result.locator("td")).to_have_text([title, "0", "false"])
            await expect(result.locator("td strong")).to_have_count(0)
            await expect(result.locator(".badge")).to_have_text("partial")
            await expect(result.locator(".warning")).to_contain_text("page limit")
            await expect(page.locator("#run-list article").nth(2).locator(".badge")).to_have_text(
                "failed"
            )
            titles = page.locator('#run-list [data-key="titles"]')
            await expect(titles.locator(".badge")).to_have_text("partial")
            await expect(titles.locator(".warning")).to_contain_text(
                "Feed order only · Partial coverage · 3 inspected · 2 distinct titles"
            )
            checks = page.locator('#run-list [data-key="title-checks"]')
            await expect(checks.locator(".warning")).to_contain_text(
                "Checks cover titles in feed order only. Coverage is partial."
            )
            await expect(checks).to_contain_text("Review before publishing")
            failed = page.locator("#run-list article").last
            await expect(failed.locator(".badge")).to_have_text("failed")
            await expect(failed).to_contain_text("Preview only · Coverage unverified · blocked")
            await expect(failed).not_to_contain_text("0 of 20 checked")
            await expect(failed).to_contain_text(
                "preview · listing · embed.example · blocked · redirect"
            )
            await expect(failed).to_contain_text("Embedded content · Coverage unverified")
            await expect(result.locator("pre")).to_be_hidden()
            await result.get_by_role("button", name="Copy JSON").click()
            assert json.loads(await page.evaluate("window.copied")) == outputs
            await result.locator("summary").click()
            assert json.loads(await result.locator("pre").inner_text()) == operations[0]
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            await browser.close()

    with interface(tmp_path) as (_, server):
        asyncio.run(exercise(server))


async def until(predicate):
    deadline = monotonic() + 60
    while monotonic() < deadline:
        result = predicate()
        if result:
            return result
        await asyncio.sleep(0.05)
    raise AssertionError("Timed out waiting for the existing worker/service.")


def test_browser_creates_previews_tests_publishes_and_runs_with_real_mcp(tmp_path):
    async def exercise(service, server, url):
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.goto(server.url)
            await page.get_by_role("button", name="New task", exact=True).click()
            items = page.get_by_label("Maximum items", exact=True)
            pages = page.get_by_label("Maximum pages", exact=True)
            await expect(items).to_have_value("500")
            await pages.fill("2")
            await expect(items).to_have_attribute("max", "100")
            await expect(items).to_have_value("50")
            await items.fill("50")
            await pages.fill("1")
            await expect(items).to_have_attribute("max", "500")
            await expect(items).to_have_value("50")
            await page.get_by_label("Tool name", exact=True).fill("book_lookup")
            await page.get_by_label("Starting URL", exact=True).fill(url)
            await page.get_by_label("What should the tool do?").fill(
                "Read the book title and displayed price."
            )
            await page.get_by_label("Allowed website hostnames, separated by commas").fill(
                "127.0.0.1"
            )
            await page.get_by_role("button", name="Add input", exact=True).click()
            row = page.locator("#input-rows .row")
            await row.get_by_label("Name", exact=True).fill("query")
            await row.get_by_label("Description", exact=True).fill("Book code in the q parameter")
            await row.get_by_label("Example value", exact=True).fill("one")
            await page.get_by_label("Result shape", exact=True).select_option("object")
            for index, (name, description) in enumerate(
                [("title", "Full book title"), ("price", "Displayed book price")]
            ):
                if index:
                    await page.get_by_role("button", name="Add result field", exact=True).click()
                row = page.locator("#field-rows .row").nth(index)
                await row.get_by_label("Name", exact=True).fill(name)
                await row.get_by_label("Description", exact=True).fill(description)
            await page.get_by_role("button", name="Start build", exact=True).click()
            job = await until(
                lambda: next(
                    (
                        j
                        for j in service.status()["jobs"]
                        if j.get("question", {}) and j["question"]["kind"] == "draft_proposal"
                    ),
                    None,
                )
            )
            before = service.jobs.read(job["id"])
            await page.reload()
            assert service.jobs.read(job["id"]) == before
            assert len(service.status()["jobs"]) == 1
            # The connected assistant supplies a proposal through the actual MCP adapter.
            params = StdioServerParameters(
                command=str(Path(__file__).parents[2] / ".venv/bin/browser-to-mcp"),
                args=["jobs", "--directory", str(service.jobs.directory), "server"],
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    context = await client.call_tool("read_task_context", {"job_id": job["id"]})
                    assert not context.isError
                    answer = await client.call_tool(
                        "submit_task_proposal",
                        dict(
                            job_id=job["id"],
                            question_id=job["question"]["id"],
                            revision=job["revision"],
                            proposal=PROPOSAL,
                        ),
                    )
                    assert not answer.isError
            await until(lambda: service.jobs.read(job["id"])["state"] == "ready_for_review")
            await page.get_by_role("button", name="Build jobs", exact=True).click()
            await expect(page.locator("#job-list")).to_contain_text("Preview only")
            await page.get_by_role("button", name="Inspect draft & schemas").click()
            draft = service.dispatch("draft", {"job_id": job["id"]})
            assert draft["output_schema"]["properties"]["outputs"]
            await page.locator("#draft-view textarea").fill('{"query":"one"}')
            await page.get_by_role("button", name="Run this draft preview").click()
            await until(
                lambda: any(
                    o["kind"] == "preview" and o["state"] == "completed"
                    for o in service.status()["operations"]
                )
            )
            preview = service.status()["operations"][0]["result"]["verification"]["result"]
            assert preview["stage"] == "preview" and preview["request_satisfied"] is None
            assert service.status()["operations"][0]["result"]["outputs"] == {
                "result": {"title": "A Light in the Attic", "price": "£51.77"}
            }
            await page.get_by_role("button", name="Build jobs", exact=True).click()
            await page.get_by_role("button", name="keep", exact=True).click()
            await until(lambda: service.jobs.read(job["id"])["state"] == "completed")
            await page.get_by_role("button", name="Keep in library for independent tests").click()
            await expect(page.locator("#review-data")).to_contain_text("book_lookup")
            await page.get_by_label("Build job ID", exact=True).fill(job["id"])
            await expect(page.locator("#review-steps")).to_be_hidden()
            await page.get_by_role("button", name="Find this build").click()
            await expect(page.locator("#review-steps")).to_be_visible()
            await expect(page.locator("#review-version")).to_have_value("1")
            await expect(page.locator("#review-data .facts")).to_contain_text("127.0.0.1")
            await expect(page.locator("#review-approved")).to_be_disabled()
            editor = page.get_by_label("JSON test plan", exact=True)
            suggest = page.get_by_role("button", name="Suggest test cases")
            await suggest.click()
            await expect(page.locator("#plan-help")).to_contain_text("No website was opened")
            proposed = json.loads(await editor.input_value())
            assert proposed["proposed_for"]["generator"] == "workflow-v1"
            assert all(case["expected"] is None for case in proposed["cases"])
            await expect(suggest).to_be_disabled()
            await page.locator("#plan-approved").check()
            await expect(page.locator("#evaluate-version")).to_be_disabled()
            await page.get_by_label("Original request").fill("Read a book")
            await expect(page.locator("#plan-approved")).not_to_be_checked()
            example = page.locator("#answer-guide .plan-case").first
            await example.get_by_label("Input · query").fill("one")
            await example.get_by_label("Expected outcome").select_option("outputs")
            await example.get_by_label("result.title").fill("Independently supplied title")
            await example.get_by_label("result.price").fill("£2")
            updated = json.loads(await editor.input_value())
            assert updated["proposed_for"] == proposed["proposed_for"]
            assert updated["cases"][0]["expected"] == {
                "outcome": "outputs",
                "outputs": {"result": {"title": "Independently supplied title", "price": "£2"}},
            }
            assert updated["cases"][0]["inputs"] == {"query": "one"}
            await page.locator("#plan-editor summary").click()
            await page.locator("#plan-approved").check()
            reviewed = proposed | plan()
            selected = {case["id"]: case for case in proposed["cases"]}
            reviewed["cases"] = [
                selected[name] | answer
                for name, answer in zip(
                    ("example", "unseen_1", "invalid", "changed"), reviewed["cases"], strict=True
                )
            ]
            await editor.fill(json.dumps(reviewed))
            await expect(page.locator("#plan-approved")).not_to_be_checked()
            await page.get_by_label(
                "I reviewed the plan and its expected answers independently."
            ).check()
            await page.get_by_role("button", name="Evaluate this exact version").click()
            op = await until(
                lambda: next(
                    (
                        o
                        for o in service.status()["operations"]
                        if o["kind"] == "evaluate" and o["state"] in {"completed", "failed"}
                    ),
                    None,
                )
            )
            assert op["state"] == "completed", op
            assert op["result"]["report"]["eligible"], op["result"]["report"]
            await page.get_by_role("button", name="Review tested version").click()
            await expect(page.locator("#test-results")).to_contain_text("4 of 4 checks passed")
            await expect(page.locator("#publish-help")).to_contain_text("this computer")
            await expect(page.locator("#publish-form button")).to_be_disabled()
            await page.get_by_label(
                "I reviewed the full contract, permissions, test outcomes and limitations."
            ).check()
            await page.get_by_role("button", name="Publish reviewed version").click()
            await until(lambda: service.library.list()[0]["live"] == 1)
            await expect(page.locator("#published-title")).to_contain_text("book_lookup · v1")
            await page.get_by_role("button", name="Connection instructions").click()
            await expect(page.locator("#setup")).to_be_visible()
            await page.get_by_role("button", name="Tools", exact=True).click()
            await page.get_by_role("button", name="Run tool", exact=True).click()
            await page.get_by_label("Inputs (JSON)", exact=True).fill('{"query":"two"}')
            await page.get_by_role("button", name="Run published version").click()
            op = await until(
                lambda: next(
                    (
                        o
                        for o in service.status()["operations"]
                        if o["kind"] == "run" and o["state"] == "completed"
                    ),
                    None,
                )
            )
            assert op["result"]["outputs"] == {
                "result": {"title": "Shakespeare's Sonnets", "price": "£20.66"}
            }
            assert op["result"]["verification"]["result"]["request_satisfied"] is True
            assert op["result"]["publication"]["version"] == 1
            await page.reload()
            await page.get_by_role("button", name="Run history", exact=True).click()
            await expect(page.locator("#run-list")).to_contain_text("Requested scope verified")
            await expect(page.locator("#run-list")).to_contain_text("Shakespeare's Sonnets")
            await page.get_by_role("button", name="MCP setup", exact=True).click()
            await expect(page.locator("#mcp-config")).to_contain_text("published_tools")
            assert "__PROJECT__" not in await page.locator("#mcp-config").inner_text()
            # Corrected builds can explicitly append a draft version through the UI.
            from uuid import uuid4

            from browser_to_mcp.jobs.models import Budgets

            replacement = service.jobs.start(
                str(uuid4()), service.jobs.read_artifact(job["id"], "draft").decode(), Budgets()
            )
            await until(lambda: service.jobs.read(replacement["id"])["state"] == "ready_for_review")
            pending = service.jobs.read(replacement["id"])
            service.jobs.answer(
                pending["id"], pending["question"]["id"], pending["revision"], "keep"
            )
            await until(lambda: service.jobs.read(pending["id"])["state"] == "completed")
            await page.get_by_role("button", name="Build jobs", exact=True).click()
            replacement_card = page.locator("#job-list article").filter(
                has=page.get_by_role("heading", name=pending["id"] + " · completed", exact=True)
            )
            tool = service.library.list()[0]
            await replacement_card.get_by_label("Save draft to", exact=True).select_option(
                tool["id"]
            )
            await replacement_card.get_by_role(
                "button", name="Keep in library for independent tests"
            ).click()
            await until(lambda: service.library.list()[0]["latest"] == 2)
            assert service.library.list()[0]["live"] == 1
            await expect(
                page.get_by_role("button", name="Publish reviewed version")
            ).to_be_disabled()
            await page.get_by_role("button", name="Tools", exact=True).click()
            if os.environ.get("BROWSER_TO_MCP_UI_SCREENSHOT"):
                await page.screenshot(
                    path=os.environ["BROWSER_TO_MCP_UI_SCREENSHOT"], full_page=True
                )
            assert errors == []
            await browser.close()

    with pilot() as url, interface(tmp_path, worker=True) as (service, server):
        asyncio.run(exercise(service, server, url))


def test_review_guides_list_answers_and_rejects_another_drafts_plan(tmp_path):
    async def exercise(server, tool):
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            await page.goto(server.url)
            await page.get_by_role("button", name="Review & tests").click()
            await page.get_by_label("Saved tool", exact=True).select_option(tool)
            await page.get_by_role("button", name="Load full review").click()
            await page.get_by_role("button", name="Suggest test cases").click()
            example = page.locator("#answer-guide .plan-case").first
            await example.get_by_label("Expected outcome").select_option("outputs")
            limit = example.get_by_label("Input · max_pages")
            await limit.fill("")
            plan = json.loads(await page.locator("#suite").input_value())
            assert plan["cases"][0]["inputs"] == {}
            await limit.fill("1")
            rows = example.get_by_label("result rows")
            await rows.fill("£10\thttps://catalog.example/goods/1\tBook")
            await example.get_by_label("collection.complete").select_option("true")
            await example.get_by_label("collection.pages_read").fill("1")
            await example.get_by_label("collection.stop_reason").fill("end")
            saved = json.loads(await page.locator("#suite").input_value())
            answer = saved["cases"][0]["expected"]["outputs"]
            assert answer["result"] == [
                dict(title="Book", price_text="£10", product_url="https://catalog.example/goods/1")
            ]
            assert answer["collection"] == dict(pages_read=1, complete=True, stop_reason="end")
            await rows.fill("Only one column")
            await expect(example).to_contain_text("needs 3 cells")
            assert (
                json.loads(await page.locator("#suite").input_value())["cases"][0]["expected"]
                is None
            )
            saved["proposed_for"]["candidate_sha256"] = "sha256:" + "1" * 64
            page.once("dialog", lambda dialog: dialog.accept())
            await page.locator("#plan-file").set_input_files(
                {
                    "name": "other.json",
                    "mimeType": "application/json",
                    "buffer": json.dumps(saved).encode(),
                }
            )
            await expect(page.locator("#plan-status")).to_contain_text("different draft")
            await expect(page.locator("#evaluate-version")).to_be_disabled()
            await expect(page.locator("#review-approved")).to_be_disabled()
            await browser.close()

    with interface(tmp_path) as (service, server):
        draft = service.library.import_draft(Path("examples/catalog/clothing.yaml"), origin="test")
        asyncio.run(exercise(server, draft["tool"]["id"]))
        assert not service.status()["operations"] and not service.library.published()


def test_review_keeps_only_the_deliberately_invalid_input_fixed(tmp_path):
    async def exercise(server):
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            await page.goto(server.url)
            await page.get_by_role("button", name="Review latest").click()
            await page.get_by_role("button", name="Suggest test cases").click()
            invalid = page.locator("#answer-guide .plan-case").filter(
                has_text="intentionally invalid"
            )
            await invalid.locator("summary").click()
            await expect(invalid.get_by_label("Input · query")).to_have_count(0)
            await invalid.get_by_label("Input · color").fill("blue")
            await invalid.get_by_label("Expected outcome").select_option("error")
            await invalid.get_by_label("Error type").select_option("input")
            await invalid.get_by_label("Error path").fill("inputs")
            plan = json.loads(await page.locator("#suite").input_value())
            case = next(c for c in plan["cases"] if c["id"] == "invalid")
            assert case["inputs"] == {"query": [], "color": "blue"}
            assert case["expected"] == {"outcome": "error", "category": "input", "path": "inputs"}
            await browser.close()

    with interface(tmp_path) as (service, server):
        path = write_candidate(tmp_path / "review.yaml", candidate("http://127.0.0.1:8767"))
        service.library.import_draft(path, origin="test")
        asyncio.run(exercise(server))
        assert not service.status()["operations"] and not service.library.published()


def test_inventory_form_retains_reviewed_category_names(tmp_path):
    async def exercise(server):
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            await page.goto(server.url)
            await page.evaluate("""async () => {
                const {inputFields} = await import('/views.js');
                const form = document.createElement('div');
                const editor = document.createElement('textarea');
                editor.id = 'inventory-test';
                document.body.append(form,editor);
                inputFields(form,editor,{categories:{type:'array',required:true}},
                            ['Books, maps', 'Travel', 'Art']);
            }""")
            categories = page.locator("select[aria-label=categories]")
            editor = page.locator("#inventory-test")
            await categories.select_option(["Books, maps", "Travel"])
            assert json.loads(await editor.input_value()) == {
                "categories": ["Books, maps", "Travel"]
            }
            await editor.fill('{"categories":["Art"],"min_stock":3}')
            await expect(categories).to_have_values(["Art"])
            await categories.select_option(["Travel"])
            assert json.loads(await editor.input_value()) == {
                "categories": ["Travel"],
                "min_stock": 3,
            }
            await browser.close()

    with interface(tmp_path) as (_, server):
        asyncio.run(exercise(server))
