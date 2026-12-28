"""Trusted orchestration: user boundaries -> bounded observation -> untrusted plan -> draft."""

from __future__ import annotations

import json
from time import monotonic

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from browser_to_mcp.authoring.plan import AuthoringError
from browser_to_mcp.jobs.models import BuildReport, JobError
from browser_to_mcp.jobs.retrieval import static_read, static_retrieval
from browser_to_mcp.observation.shadow_dom import COMPONENT_MESSAGES
from browser_to_mcp.operations.collection import CollectionFailure
from browser_to_mcp.planner.generation import proposal_context, propose, safe_observation
from browser_to_mcp.planner.initial import InitialList
from browser_to_mcp.planner.strategy import direct_proposal, infer_paging
from browser_to_mcp.records import RecordExtractionError
from browser_to_mcp.runtime.budgets import MAX_ATTEMPTS
from browser_to_mcp.structured_outputs import MissingField, OutputValidationError

from . import inventory
from .contracts import check_task, make_candidate
from .provider import DraftProvider, provider_from_environment


async def _inspect(browser, task):
    observation = safe_observation(await browser.inspect(), task.start_url)
    if observation.get("has_password"):
        raise JobError("task_login")
    if task.details:
        url, sample = await browser.sample_detail(task, observation["nodes"])
        observation["detail"] = safe_observation(sample, url)
        for node in observation["detail"]["nodes"]:
            node["text"] = node["text"][:96]
    return observation


async def _reobserve(context, task, error, digest=None):
    browser = context.begin_correction(task, error, digest)
    observation = await _inspect(browser, task)
    if not browser.can_reobserve(task, error.reason):
        raise error
    return observation


async def generate_phase(context, job, *, provider: DraftProvider | None = None):
    store, job_id = context.store, context.job_id
    task = store.read_task(job)
    if task.shape is None:
        return "output_shape", "generate"
    if task.feed_only:
        # The reviewed profile fully defines this plan. No DOM discovery or model call.
        return await _check_plan(context, job, task, None)
    client = job.get("generation", "provider") == "client"
    if not client:
        provider = provider or provider_from_environment()
    store.set_stage(job_id, "inspect_page")
    browser_started = monotonic()
    try:
        browser = await context.browser()
        if task.inventory:
            observation = await inventory.observe_inventory(browser, task, safe_observation)
        else:
            if task.paging_mode or task.details:
                await browser.goto(task.start_url, pinned=True)
            else:
                await browser.goto(task.start_url)
            try:
                observation = await _inspect(browser, task)
            except JobError as error:
                observation = await _reobserve(context, task, error)
    except PlaywrightTimeoutError:
        raise JobError("page_timeout") from None
    except PlaywrightError:
        raise JobError("page_unavailable") from None
    except JobError as error:
        if error.code == "worker_failed":
            raise JobError("page_unavailable") from None
        raise
    initial = browser.initial_list if job.get("retrieval") else None
    if not initial:
        task = infer_paging(task, observation, job)
    task_context = proposal_context(task, observation, static=static_read(job) or bool(initial))
    if initial:
        task_context["strategy"]["initial_html"] = True
    if client and job.get("retrieval") and not job.get("recovery"):
        direct = direct_proposal(
            task, observation, selection=browser.initial_selection if initial else None
        )
        if direct:
            task_context["browser_seconds"] = monotonic() - browser_started
            return await _check_plan(
                context, job, task, json.dumps(direct), saved=task_context, browser=browser
            )
    if client:
        store.save_context(
            job_id,
            {
                **task_context,
                "browser_seconds": monotonic() - browser_started,
            },
            initial_list=initial,
        )
        return "proposal"
    provider_seconds = 0
    replies = []
    failed = None
    for _ in range(MAX_ATTEMPTS):
        started = monotonic()
        replies.append(await propose(context, provider, task_context))
        provider_seconds += monotonic() - started
        store.set_stage(job_id, "check_draft")
        loaded, data = make_candidate(task, replies[-1].content)
        if loaded.manifest_digest == failed:
            raise JobError("repeated_proposal")
        try:
            checks, _, verification = await _check_draft(
                context, job, task, loaded, data, observation, browser=browser
            )
            break
        except JobError as error:
            if len(replies) == MAX_ATTEMPTS:
                raise
            failed = loaded.manifest_digest
            observation = await _reobserve(context, task, error, failed)
            task_context = proposal_context(task, observation, static=False)
            task_context["previous_failure"] = error.reason
    provider_name = getattr(provider, "name", "controlled")
    api_provider = provider_name == "openai"
    store.record_report(
        job_id,
        BuildReport(
            strategy=task_context["strategy"],
            provider=provider_name,
            model=replies[-1].model,
            prompt_tokens=sum(r.prompt_tokens for r in replies),
            completion_tokens=sum(r.completion_tokens for r in replies),
            model_seconds=sum(r.seconds for r in replies),
            browser_seconds=monotonic() - browser_started - provider_seconds,
            api_cost_microusd=None if api_provider else 0,
            estimated_cost_microusd=(
                sum(r.estimated_cost_microusd for r in replies)
                if all(r.estimated_cost_microusd is not None for r in replies)
                else None
            ),
            input_microusd_per_million=getattr(provider, "input_rate", None),
            output_microusd_per_million=getattr(provider, "output_rate", None),
            cost_basis="configured_rates" if api_provider else "local_no_api",
            checks=checks,
            verification=verification,
        ),
    )
    return "review"


async def _check_draft(context, job, task, loaded, data, observation, *, browser=None):
    if browser is None or task.inventory:
        try:
            browser = await context.browser()
            if task.inventory or task.paging_mode or task.details:
                await browser.goto(task.start_url, pinned=True)
            else:
                await browser.goto(task.start_url)
                # A client proposal opens a fresh page. Let dynamic titles settle
                # under the same metered readiness check as discovery.
                if InitialList.eligible(job, task) and not job.get("initial_list"):
                    await _inspect(browser, task)
        except PlaywrightTimeoutError:
            raise JobError("page_timeout") from None
        except PlaywrightError:
            raise JobError("page_unavailable") from None
        except JobError as error:
            if error.code == "worker_failed":
                raise JobError("page_unavailable") from None
            raise
    try:
        groups = observation.get("sampled_groups") if task.shape == "array" else None
        preview = await browser.preview(loaded.workflow, sampled_groups=groups)
    except (TimeoutError, PlaywrightTimeoutError):
        raise JobError("preview_failed", reason="selector_timeout") from None
    except MissingField:
        raise JobError("preview_failed", reason="missing_field") from None
    except RecordExtractionError as error:
        if error.code == "ambiguous_paging":
            raise JobError("listing_ambiguous") from None
        if error.code == "row_limit":
            raise JobError("listing_row_limit") from None
        if error.code == "listing_incomplete" or error.code in COMPONENT_MESSAGES:
            raise JobError(error.code) from None
        raise JobError("preview_failed", reason=error.code) from None
    except (PlaywrightError, AuthoringError, OutputValidationError):
        raise JobError("preview_failed") from None
    if not job.get("temporary"):
        context.store.save_draft(context.job_id, data, loaded.manifest_digest)
    checks = ["schema", "policy", "compiler", "first_page_preview"]
    if groups:
        checks.append("sampled_row_coverage")
    if task.read_profile:
        checks.append("reviewed_response")
    return checks, preview, browser.verification


async def check_client_proposal(context, job):
    """A separate phase checks a client-authored proposal without asking any model."""
    store, job_id = context.store, context.job_id
    saved = json.loads(store.read_artifact(job_id, "context"))
    proposal = store.read_artifact(job_id, "proposal").decode()
    task, _ = check_task(saved["task"])
    return await _check_plan(context, job, task, proposal, saved=saved)


async def _check_plan(context, job, task, proposal, *, saved=None, browser=None):
    store, job_id = context.store, context.job_id
    loaded, data = make_candidate(task, proposal, static_only=static_retrieval(job))
    engine = task.feed_only or browser is not None
    observation = saved["untrusted_page"] if saved else {}
    store.set_stage(job_id, "check_draft")
    started = monotonic()
    temporary = job.get("temporary", False)
    try:
        checks, preview, verification = await _check_draft(
            context,
            job,
            task,
            loaded,
            data,
            observation,
            browser=browser,
        )
    except JobError as error:
        if task.feed_only:
            raise
        fresh = await _reobserve(context, task, error, loaded.manifest_digest)
        saved.update(proposal_context(task, fresh, static=static_read(job)))
        saved["previous_failure"] = error.reason
        saved["browser_seconds"] += monotonic() - started
        store.save_context(job_id, saved)
        return "proposal"
    store.record_report(
        job_id,
        BuildReport(
            strategy=saved.get("strategy") if saved else None,
            provider="engine" if engine else "mcp_client",
            prompt_tokens=0 if engine else None,
            completion_tokens=0 if engine else None,
            model_seconds=0 if engine else None,
            api_cost_microusd=0 if engine else None,
            cost_basis="local_no_api" if engine else "external_client",
            browser_seconds=(saved["browser_seconds"] if saved else 0) + monotonic() - started,
            checks=checks,
            verification=verification,
        ),
    )
    if request := job.get("retrieval"):
        store.begin_execution(job_id, preview)
        browser = await context.browser()
        try:
            execution = await browser.retrieve(
                loaded.workflow, request, observation.get("sampled_groups")
            )
        except (TimeoutError, PlaywrightTimeoutError):
            raise JobError("page_timeout") from None
        except CollectionFailure as error:
            raise JobError(f"listing_{error.reason}") from None
        except RecordExtractionError as error:
            if error.code == "ambiguous_paging":
                raise JobError("listing_ambiguous") from None
            if error.code == "listing_incomplete" or error.code in COMPONENT_MESSAGES:
                raise JobError(error.code) from None
            raise JobError("execution_failed") from None
        except (PlaywrightError, AuthoringError, OutputValidationError):
            raise JobError("execution_failed") from None
        return "execution", execution
    return ("preview", preview) if temporary else "review"
