"""Deterministic replay of the V0 read-only reference workflow."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import platform
import re
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path
from time import monotonic
from typing import Protocol
from urllib.parse import quote
from uuid import uuid4

from playwright.async_api import Page, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from pydantic import ValidationError

from browser_to_mcp import listing_reads
from browser_to_mcp.access.detection import RESTRICTED
from browser_to_mcp.browser.manager import open_browser
from browser_to_mcp.browser.providers.local import LocalChromium
from browser_to_mcp.browser_policy import (
    BrowserBoundary,
    BrowserViolation,
    request_violation,
)
from browser_to_mcp.chromium import ChromiumLaunchError
from browser_to_mcp.chromium_install import ChromiumInstallError
from browser_to_mcp.http_lookup.client import LookupError
from browser_to_mcp.http_lookup.lookup import lookup, lookup_with_counts
from browser_to_mcp.listing_reads.native import MAX_BYTES as MAX_FEED_BYTES
from browser_to_mcp.listing_reads.session import EmptyFeed
from browser_to_mcp.loader import LoadedWorkflow, Publication
from browser_to_mcp.models import (
    OutputValue,
    StepAction,
    StructuredOutput,
    SuccessAssertion,
    Workflow,
    WorkflowInput,
)
from browser_to_mcp.observation.frames import FrameNotice
from browser_to_mcp.operations import collection, extraction, interaction, navigation
from browser_to_mcp.operations.continuation import Continuation
from browser_to_mcp.paging import PagingPermissionError
from browser_to_mcp.planner.recovery import HTTP_FALLBACK
from browser_to_mcp.runtime.budgets import MAX_ATTEMPTS, MAX_WEB_REQUESTS, input_limits
from browser_to_mcp.runtime.usage import ReplayUsage, measure_usage
from browser_to_mcp.structured_outputs import (
    OutputValidationError,
    RecordConflict,
    validate_outputs,
)
from browser_to_mcp.tracing import (
    TRACE_STORAGE_MESSAGE,
    TraceAction,
    TraceAssertion,
    TraceAttempt,
    TraceError,
    TraceMetadata,
    TracePage,
    TraceStatus,
    WorkflowTrace,
    has_sensitive_outputs,
    redact_inputs,
    redact_outputs,
    redact_text,
    write_trace,
)
from browser_to_mcp.url_templates import TEMPLATE_PATTERN, validate_url_template
from browser_to_mcp.validation import validate_workflow_policy
from browser_to_mcp.verification.accuracy import verify_inventory
from browser_to_mcp.verification.completeness import (
    Verification,
    as_preview,
    failed_reports,
    replay_reports,
)

RUNTIME_VIOLATIONS = {"network_error", "page_check_timeout", "page_check_failed"}


class ExecutionFailureCategory(StrEnum):
    """Stable failures surfaced by replay without changing workflow validation errors."""

    ASSERTION = "assertion"
    INPUT = "input"
    PERMISSION = "permission"
    RUNTIME = "runtime"


class ActionStatus(StrEnum):
    """Result state for a declared browser action."""

    COMPLETED = "completed"
    FAILED = "failed"


class AssertionStatus(StrEnum):
    """Result state for a post-run workflow assertion."""

    PASSED = "passed"
    FAILED = "failed"


@dataclass(slots=True)
class WorkflowExecutionError(Exception):
    """An execution failure that can be returned by the CLI or future MCP server."""

    category: ExecutionFailureCategory
    path: str
    message: str
    actions: tuple[ActionResult, ...] = ()
    assertions: tuple[AssertionResult, ...] = ()
    browser_version: str = "unknown"
    screenshot_path: str | None = None
    trace_path: str | None = None
    trace_error: str | None = None
    attempts: tuple[TraceAttempt, ...] = ()
    verification: dict[str, Verification] = field(default_factory=dict)
    conflict: bool = False
    frames: tuple[FrameNotice, ...] = ()

    def __str__(self) -> str:
        return f"{self.category}: {self.path}: {self.message}"


@dataclass(frozen=True, slots=True)
class ReplayResult:
    """The structured result of one successful workflow replay."""

    workflow: str
    manifest_digest: str
    outputs: dict[str, OutputValue]
    actions: tuple[ActionResult, ...]
    duration_seconds: float
    trace_path: str | None = None
    trace_error: str | None = None
    attempts: tuple[TraceAttempt, ...] = ()
    verification: dict[str, Verification] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ActionResult:
    """Structured outcome for one successfully executed workflow step."""

    step_id: str
    action: StepAction
    status: ActionStatus
    output_key: str | None = None
    duration_seconds: float = 0.0
    pages: tuple[TracePage, ...] = ()
    rows_read: int | None = None


@dataclass(frozen=True, slots=True)
class AssertionResult:
    """Structured outcome for one post-run assertion."""

    assertion_id: str
    assertion: str
    field: str
    status: AssertionStatus


@dataclass(frozen=True, slots=True)
class StepExecution:
    """Collected outputs and action outcomes from one workflow run."""

    outputs: dict[str, OutputValue]
    actions: tuple[ActionResult, ...]


@dataclass(frozen=True, slots=True)
class EngineResult:
    """Structured output from one isolated browser execution."""

    execution: StepExecution
    assertions: tuple[AssertionResult, ...]
    browser_version: str
    attempts: tuple[TraceAttempt, ...] = ()
    frames: tuple[FrameNotice, ...] = ()
    incomplete: bool = False
    http_inspected: int | None = None


class ReplayEngine(Protocol):
    """Async interface shared by CLI replay and future MCP callers."""

    async def run(
        self,
        workflow: Workflow,
        inputs: dict[str, object],
        failure_screenshot_path: Path | None = None,
    ) -> EngineResult:
        """Execute one validated workflow in an isolated browser context."""


class PlaywrightReplayEngine:
    """Run a validated workflow in a fresh, policy-bound Playwright context."""

    def __init__(
        self,
        overall_timeout_seconds: int = 300,
        playwright_factory: Callable[[], object] | None = None,
        evaluation_html: str | None = None,
        draft_preview: bool = False,
        publication: Publication | None = None,
        evaluation_feed: bytes | None = None,
    ) -> None:
        self._publication = publication
        if overall_timeout_seconds <= 0:
            raise ValueError("overall_timeout_seconds must be positive.")
        self._evaluation_html = evaluation_html
        self._evaluation_feed = evaluation_feed
        self._stage = "preview" if draft_preview else "execution"
        self.overall_timeout_seconds = overall_timeout_seconds
        self._playwright_factory = playwright_factory or async_playwright
        self.feed_transport = None

    async def run(
        self,
        workflow: Workflow,
        inputs: dict[str, object],
        failure_screenshot_path: Path | None = None,
    ) -> EngineResult:
        """Bound the complete run while allowing cancellation to clean up normally."""

        validate_workflow_policy(workflow)
        _check_feed_fixture(self._evaluation_html, self._evaluation_feed)
        if self._evaluation_html is not None and (
            workflow.permissions.feed_only != (self._evaluation_feed is not None)
        ):
            raise WorkflowExecutionError(
                ExecutionFailureCategory.INPUT,
                "inputs",
                "Supply a feed fixture only for feed-only workflows, alongside the page fixture.",
            )
        if workflow.http_listing and (
            self._evaluation_html is not None
            or set(inputs) != set(workflow.inputs)
            or any(
                not isinstance(v, str) or v not in workflow.http.choices for v in inputs.values()
            )
        ):
            raise WorkflowExecutionError(
                ExecutionFailureCategory.INPUT,
                "inputs",
                "Use only the reviewed listing choice without HTML fixtures.",
            )
        inputs = _checked_limits(workflow, inputs)
        resume = None
        if workflow.resumable:
            try:
                resume = Continuation.start(workflow, inputs, self._publication)
            except ValueError as error:
                raise WorkflowExecutionError(
                    ExecutionFailureCategory.INPUT, "inputs.cursor", str(error)
                ) from None
        _check_search_values(workflow, inputs)
        # Preflight every navigation, including later steps, before launching Chromium.
        for step in workflow.steps:
            if step.action is StepAction.GOTO:
                for match in TEMPLATE_PATTERN.finditer(step.url or ""):
                    name = match.group(1)
                    if name not in workflow.inputs:
                        raise WorkflowExecutionError(
                            ExecutionFailureCategory.INPUT,
                            f"inputs.{name}",
                            "Input is not declared by the workflow.",
                        )
                url = render_url_template(step.url or "", inputs)
                violation = request_violation(
                    url, "GET", workflow.permissions.allowed_domains, navigation=True
                )
                if violation:
                    raise WorkflowExecutionError(
                        ExecutionFailureCategory.PERMISSION,
                        f"steps.{step.id}.url",
                        violation.message,
                    )
        attempts: list[TraceAttempt] = []
        limit = self.overall_timeout_seconds
        try:
            if workflow.inventory or workflow.details:
                limit = min(limit, workflow.steps[-1].timeout_seconds)
            if workflow.http:
                limit = min(limit, workflow.http.total_timeout_seconds)
            async with asyncio.timeout(limit) as deadline:
                # An evaluation fixture is offline and can only exercise the browser path.
                if workflow.http and self._evaluation_html is None:
                    return await self._run_lookup(workflow, inputs, deadline, attempts)
                if resume:
                    return await self._run(workflow, inputs, failure_screenshot_path, resume)
                return await self._run(workflow, inputs, failure_screenshot_path)
        except (asyncio.CancelledError, WorkflowExecutionError) as error:
            error.attempts = tuple(attempts)
            raise
        except TimeoutError as error:
            failure = ""
            if len(attempts) == 2:
                http = attempts[0]
                field = f" at {http.path}" if http.path else ""
                failure = f"HTTP {http.outcome.replace('_', ' ')}{field}. Playwright timed out. "
            raise WorkflowExecutionError(
                ExecutionFailureCategory.RUNTIME,
                "replay",
                failure
                + f"Workflow exceeded overall timeout of {limit} seconds."
                + (
                    " Collection is incomplete."
                    if any(s.paging or s.for_each for s in workflow.steps)
                    else ""
                ),
                attempts=tuple(attempts),
                actions=getattr(error.__cause__, "actions", ()),
                frames=getattr(error.__cause__, "frames", ()),
                browser_version=getattr(error.__cause__, "browser_version", "unknown"),
            ) from error

    async def _run_lookup(
        self,
        workflow: Workflow,
        inputs: dict[str, object],
        deadline: asyncio.Timeout,
        attempts: list[TraceAttempt],
    ) -> EngineResult:
        config = workflow.http
        choice = next(iter(inputs.values())) if config.choices else None
        bindings = config.choices[choice] if config.choices else inputs
        url = render_url_template(config.url, bindings)
        started = monotonic()

        def record(method: str, outcome: str, path: str | None = None) -> None:
            attempts.append(
                TraceAttempt(
                    method=method,
                    attempt_limit=1 if config.listing_only else MAX_ATTEMPTS,
                    duration_seconds=monotonic() - started,
                    outcome=outcome,
                    path=path,
                    remaining_seconds=max(0, deadline.when() - asyncio.get_running_loop().time()),
                )
            )

        try:
            inspected = None
            if config.projection or config.choices:
                outputs, inspected = await lookup_with_counts(workflow, url, choice=choice)
            else:
                outputs = await lookup(workflow, url)
            assertions = evaluate_success_assertions(workflow.success, outputs)
        except asyncio.CancelledError:
            record("http", "deadline" if deadline.expired() else "cancelled")
            raise
        except (OutputValidationError, WorkflowExecutionError) as error:
            if (
                isinstance(error, WorkflowExecutionError)
                and error.category != ExecutionFailureCategory.ASSERTION
            ):
                record("http", str(error.category))
                raise
            record("http", "invalid_output", error.path)
            if config.listing_only:
                if isinstance(error, WorkflowExecutionError):
                    raise
                raise WorkflowExecutionError(
                    ExecutionFailureCategory.ASSERTION,
                    error.path,
                    error.message,
                    conflict=isinstance(error, RecordConflict),
                ) from None
            reason = f"HTTP failed at {error.path}. {error.message}"
        except LookupError as error:
            record("http", error.code)
            if config.listing_only or not error.recoverable or error.code not in HTTP_FALLBACK:
                category = (
                    ExecutionFailureCategory.PERMISSION
                    if error.code in {"restricted", "redirect", "blocked_destination"}
                    else ExecutionFailureCategory.RUNTIME
                )
                raise WorkflowExecutionError(category, "http", str(error)) from None
            reason = f"HTTP failed. {error}"
        except Exception:
            record("http", "failed")
            raise WorkflowExecutionError(
                ExecutionFailureCategory.RUNTIME, "http", "HTTP request failed."
            ) from None
        else:
            record("http", "completed")
            return EngineResult(
                StepExecution(outputs, ()),
                assertions,
                "not_started",
                tuple(attempts),
                http_inspected=inspected,
            )

        # Yield to pending cancellation before starting Playwright. Never merge attempts.
        await asyncio.sleep(0)
        if len(attempts) >= MAX_ATTEMPTS or asyncio.get_running_loop().time() >= deadline.when():
            raise TimeoutError
        started = monotonic()
        try:
            result = await self._run(workflow, inputs, None)
        except asyncio.CancelledError:
            record("playwright", "deadline" if deadline.expired() else "cancelled")
            raise
        except WorkflowExecutionError as error:
            record("playwright", "failed", error.path)
            error.message = f"{reason} Playwright failed. {error.message}"
            raise
        except Exception as error:
            record("playwright", "failed")
            message = (
                str(error)
                if isinstance(error, (ChromiumLaunchError, ChromiumInstallError))
                else (
                    "Browser timed out."
                    if isinstance(error, PlaywrightTimeoutError)
                    else "Browser execution failed."
                )
            )
            raise WorkflowExecutionError(
                ExecutionFailureCategory.RUNTIME, "replay", f"{reason} Playwright failed. {message}"
            ) from None
        record("playwright", "completed")
        return replace(result, attempts=tuple(attempts))

    async def _run(
        self,
        workflow: Workflow,
        inputs: dict[str, object],
        failure_screenshot_path: Path | None,
        resume: Continuation | None = None,
    ) -> EngineResult:
        async with open_browser(
            provider=LocalChromium(install_missing=True),
            playwright_factory=self._playwright_factory,
        ) as session:
            browser_version = getattr(session.browser, "version", "unknown")
            evaluation_page = None
            if self._evaluation_html is not None:
                if (
                    workflow.permissions.frame_reads
                    or workflow.details
                    or (len(workflow.steps) != 2 and not workflow.inventory)
                    or workflow.steps[0].action != StepAction.GOTO
                    or workflow.steps[1].action != StepAction.EXTRACT_RECORDS
                ):
                    raise ValueError(
                        "Evaluation fixtures support one navigation and extraction only."
                    )
                evaluation_page = (
                    render_url_template(workflow.steps[0].url, inputs),
                    self._evaluation_html,
                )
            reads = None
            if workflow.permissions.read_profile and (
                evaluation_page is None or self._evaluation_feed is not None
            ):
                paging = workflow.steps[-1].paging
                batches = (
                    inputs.get(paging.max_pages_input, paging.max_pages)
                    if paging and "count" in inputs
                    else 1
                )
                reads = listing_reads.start_session(
                    workflow.permissions.read_profile,
                    workflow.steps[0].url,
                    session.playwright.request if evaluation_page is None else None,
                    batches,
                )
            boundary = BrowserBoundary(
                workflow.permissions.allowed_domains,
                evaluation_page=evaluation_page,
                evaluation_feed=self._evaluation_feed,
                document_only=workflow.static_listing,
                requests_left=MAX_WEB_REQUESTS - 1 if workflow.http else None,
                reads=reads,
                feed_only=workflow.permissions.feed_only,
                listing=workflow.single_page_listing,
                frame_stage=self._stage if workflow.listing else None,
                access_stage=self._stage,
                resource_hosts=tuple(workflow.permissions.resource_hosts),
                frame_reads=tuple(workflow.permissions.frame_reads),
            )
            if self._evaluation_feed is not None:
                self.feed_transport = "fixture"
            elif boundary.feed_only:
                self.feed_transport = "chromium" if boundary.native_listing else "isolated_http"
            context = await session.context(boundary)
            page = await context.new_page()
            try:
                execution = await execute_steps(
                    page,
                    workflow,
                    inputs,
                    allowed_domains=workflow.permissions.allowed_domains,
                    boundary=boundary,
                    resume=resume,
                )
                execution = StepExecution(
                    process_outputs(workflow, execution.outputs), execution.actions
                )
                if boundary.incomplete_reason and not execution.outputs[workflow.steps[-1].id]:
                    raise WorkflowExecutionError(
                        ExecutionFailureCategory.PERMISSION,
                        workflow.steps[-1].id,
                        "A blocked request prevented verification of an empty listing.",
                    )
                if workflow.inventory:
                    try:
                        verify_inventory(execution.outputs, inputs)
                    except OutputValidationError as error:
                        raise WorkflowExecutionError(
                            ExecutionFailureCategory.ASSERTION, error.path, error.message
                        ) from None
                assertions = evaluate_success_assertions(workflow.success, execution.outputs)
            except asyncio.CancelledError as error:
                if boundary.frames:
                    error.frames = tuple(boundary.frames.notices)
                error.browser_version = browser_version
                raise
            except WorkflowExecutionError as error:
                if boundary.frames:
                    error.frames = tuple(boundary.frames.notices)
                await boundary.check_access()
                if boundary.access_stop or boundary.access.status in RESTRICTED:
                    error.category = ExecutionFailureCategory.PERMISSION
                error.message = redact_text(
                    boundary.diagnostic().explain(error.message), workflow, inputs
                )
                error.browser_version = browser_version
                if not error.actions and "execution" in locals():
                    error.actions = execution.actions
                # Screenshots cannot use structured-text redaction safely.
                has_sensitive_input = any(
                    definition.sensitive and name in inputs
                    for name, definition in workflow.inputs.items()
                )
                if (
                    not has_sensitive_input
                    and not has_sensitive_outputs(workflow)
                    and boundary.failure is None
                    and error.category is not ExecutionFailureCategory.PERMISSION
                ):
                    error.screenshot_path = await _capture_failure_screenshot(
                        page, failure_screenshot_path
                    )
                raise
            return EngineResult(
                execution,
                assertions,
                browser_version,
                frames=tuple(boundary.frames.notices) if boundary.frames else (),
                incomplete=bool(boundary.incomplete_reason),
            )


def render_input_pairs(workflow: Workflow, values: dict[str, object]) -> list[str]:
    pairs: list[str] = []
    for name in workflow.inputs:
        value = values.get(name)
        if value is None:
            continue
        rendered = json.dumps(value) if isinstance(value, (bool, list)) else str(value)
        pairs.append(f"{name}={rendered}")
    return pairs


def parse_input_pairs(input_pairs: list[str], workflow: Workflow) -> dict[str, object]:
    """Parse and type-check CLI input pairs before browser startup."""

    raw_inputs: dict[str, str] = {}
    for pair in input_pairs:
        if "=" not in pair:
            raise WorkflowExecutionError(
                ExecutionFailureCategory.INPUT,
                "inputs",
                "Inputs must use NAME=VALUE format.",
            )
        name, value = pair.split("=", maxsplit=1)
        if not name:
            raise WorkflowExecutionError(
                ExecutionFailureCategory.INPUT,
                "inputs",
                "Input names cannot be empty.",
            )
        if name in raw_inputs:
            raise WorkflowExecutionError(
                ExecutionFailureCategory.INPUT,
                f"inputs.{name}",
                "Each input may be provided only once.",
            )
        raw_inputs[name] = value

    unknown_inputs = sorted(set(raw_inputs).difference(workflow.inputs))
    if unknown_inputs:
        name = unknown_inputs[0]
        raise WorkflowExecutionError(
            ExecutionFailureCategory.INPUT,
            f"inputs.{name}",
            "Input is not declared by the workflow.",
        )

    parsed_inputs: dict[str, object] = {}
    for name, definition in workflow.inputs.items():
        raw_value = raw_inputs.get(name)
        if raw_value is None:
            if definition.required:
                raise WorkflowExecutionError(
                    ExecutionFailureCategory.INPUT,
                    f"inputs.{name}",
                    "A required input was not provided.",
                )
            continue
        parsed_inputs[name] = _parse_input_value(name, raw_value, definition)
    if workflow.inventory:
        from browser_to_mcp.compiler import compile_input_model
        from browser_to_mcp.inventory.schema import input_error

        try:
            return (
                compile_input_model(workflow)
                .model_validate(parsed_inputs, strict=True)
                .model_dump()
            )
        except ValidationError as error:
            path, message = input_error(error)
            raise WorkflowExecutionError(ExecutionFailureCategory.INPUT, path, message) from None
    _check_search_values(workflow, parsed_inputs)
    return _checked_limits(workflow, parsed_inputs)


def _checked_limits(workflow: Workflow, inputs: dict[str, object]) -> dict[str, object]:
    """CLI, MCP and direct replay can only lower a reviewed budget."""
    parsed_inputs = inputs.copy()
    for name, limit in input_limits(workflow).items():
        if name not in parsed_inputs and limit.default is None:
            continue
        if not limit.accepts(parsed_inputs.setdefault(name, limit.default)):
            raise WorkflowExecutionError(
                ExecutionFailureCategory.INPUT,
                f"inputs.{name}",
                f"Choose a whole {limit.label} from 1 to {limit.maximum}.",
            )
    return parsed_inputs


def _check_search_values(workflow: Workflow, inputs: dict[str, object]) -> None:
    for name, definition in workflow.inputs.items():
        if definition.page_choices and inputs.get(name) not in definition.page_choices:
            raise WorkflowExecutionError(
                ExecutionFailureCategory.INPUT, f"inputs.{name}", "Choose a reviewed page."
            )
    for step in workflow.steps:
        if step.search and (match := TEMPLATE_PATTERN.fullmatch(step.value or "")):
            name = match.group(1)
            if inputs.get(name) not in step.search.values:
                raise WorkflowExecutionError(
                    ExecutionFailureCategory.INPUT,
                    f"inputs.{name}",
                    "Choose a reviewed search value.",
                )


def _parse_input_value(name: str, value: str, definition: WorkflowInput) -> object:
    if definition.type == "string":
        if definition.min_length is not None and len(value) < definition.min_length:
            raise WorkflowExecutionError(
                ExecutionFailureCategory.INPUT,
                f"inputs.{name}",
                f"Input must contain at least {definition.min_length} characters.",
            )
        return value

    try:
        if definition.type == "array":
            return json.loads(value)
        if definition.type == "integer":
            return int(value)
        if definition.type == "number":
            number = float(value)
            if not math.isfinite(number):
                raise WorkflowExecutionError(
                    ExecutionFailureCategory.INPUT,
                    f"inputs.{name}",
                    "Input must be a finite number.",
                )
            return number
        if definition.type == "boolean" and value.lower() in {"true", "false"}:
            return value.lower() == "true"
    except (ValueError, RecursionError) as error:
        raise WorkflowExecutionError(
            ExecutionFailureCategory.INPUT,
            f"inputs.{name}",
            f"Input must be a {definition.type}.",
        ) from error

    raise WorkflowExecutionError(
        ExecutionFailureCategory.INPUT,
        f"inputs.{name}",
        f"Input must be a {definition.type}.",
    )


def _check_feed_fixture(html: str | None, feed: bytes | None) -> None:
    if feed is not None and (
        not isinstance(html, str)
        or not html
        or not isinstance(feed, bytes)
        or len(feed) > MAX_FEED_BYTES
    ):
        raise WorkflowExecutionError(
            ExecutionFailureCategory.INPUT,
            "inputs",
            "A feed fixture needs a page and at most 2 MiB of JSON bytes.",
        )


def evaluation_fixture_digest(html: str | None, feed: bytes | None) -> str | None:
    """Bind the exact fixture bytes to the trace, keeping legacy HTML digests intact."""
    _check_feed_fixture(html, feed)
    if html is None:
        return None
    markup = html.encode()
    digest = hashlib.sha256()
    if feed is not None:
        # The prefix cannot occur in UTF-8 HTML. Length framing separates the two inputs.
        digest.update(b"\xffbrowser-to-mcp/feed-fixture/v1\0")
        digest.update(len(markup).to_bytes(8, "big"))
    digest.update(markup)
    if feed is not None:
        digest.update(feed)
    return "sha256:" + digest.hexdigest()


async def replay_workflow(
    loaded: LoadedWorkflow,
    input_pairs: list[str],
    trace_dir: Path | None = None,
    timeout_seconds: int = 300,
    *,
    evaluation_html: str | None = None,
    evaluation_feed: bytes | None = None,
    draft_preview: bool = False,
) -> ReplayResult:
    """Replay a workflow and optionally persist a redacted provenance trace."""

    validate_workflow_policy(loaded.workflow)
    fixture_hash = evaluation_fixture_digest(evaluation_html, evaluation_feed)
    run_id = uuid4().hex
    started_at = monotonic()
    started_at_utc = datetime.now(UTC)
    inputs: dict[str, object] = {}
    outputs: dict[str, OutputValue] = {}
    actions: tuple[ActionResult, ...] = ()
    assertions: tuple[AssertionResult, ...] = ()
    attempts: tuple[TraceAttempt, ...] = ()
    browser_version = "unknown"
    usage = None

    engine = None

    def save_failure(error: WorkflowExecutionError, *, cancelled=False):
        error.verification = failed_reports(
            loaded.workflow,
            inputs,
            error,
            monotonic() - started_at,
            preview=draft_preview,
            cancelled=cancelled,
        )
        error.trace_path, error.trace_error = _persist_trace(
            trace_dir,
            run_id,
            loaded,
            started_at_utc,
            started_at,
            inputs,
            actions=error.actions,
            outputs={},
            assertions=error.assertions,
            evaluation_fixture_sha256=fixture_hash,
            browser_version=error.browser_version
            if error.browser_version != "unknown"
            else browser_version,
            error=error,
            verification=error.verification,
            usage=usage,
            feed_transport=getattr(engine, "feed_transport", None),
        )

    try:
        inputs = parse_input_pairs(input_pairs, loaded.workflow)
        engine = PlaywrightReplayEngine(
            overall_timeout_seconds=timeout_seconds,
            **({"publication": loaded.publication} if loaded.workflow.resumable else {}),
            **({"draft_preview": True} if draft_preview else {}),
            **({"evaluation_html": evaluation_html} if evaluation_html is not None else {}),
            **({"evaluation_feed": evaluation_feed} if evaluation_feed is not None else {}),
        )
        with measure_usage() as usage:
            engine_result = await engine.run(
                loaded.workflow,
                inputs,
                _failure_screenshot_path(trace_dir, run_id),
            )
        attempts = getattr(engine_result, "attempts", ())
        browser_version = engine_result.browser_version
        outputs = engine_result.execution.outputs
        actions = engine_result.execution.actions
        assertions = engine_result.assertions
        verification = replay_reports(
            loaded.workflow,
            inputs,
            outputs,
            actions,
            monotonic() - started_at,
            attempts[-1].method if attempts else "playwright",
            frames=engine_result.frames,
            blocked=engine_result.incomplete,
            http_inspected=engine_result.http_inspected,
        )
        if draft_preview:
            verification = as_preview(verification)
    except asyncio.CancelledError as error:
        execution_error = WorkflowExecutionError(
            ExecutionFailureCategory.RUNTIME,
            "replay",
            "Collection was cancelled and is incomplete; no results were returned.",
            attempts=getattr(error, "attempts", ()),
            frames=getattr(error, "frames", ()),
            actions=getattr(error, "actions", ()),
            browser_version=getattr(error, "browser_version", browser_version),
        )
        save_failure(execution_error, cancelled=True)
        raise
    except WorkflowExecutionError as error:
        error.message = redact_text(error.message, loaded.workflow, inputs)
        save_failure(error)
        raise
    except Exception as error:
        message = (
            "Browser operation timed out."
            if isinstance(error, PlaywrightTimeoutError)
            else redact_text(_runtime_message(error), loaded.workflow, inputs)
        )
        execution_error = WorkflowExecutionError(
            ExecutionFailureCategory.RUNTIME,
            "replay",
            message,
            actions=actions,
            assertions=assertions,
            attempts=attempts,
        )
        save_failure(execution_error)
        raise execution_error from error

    trace_path, trace_error = _persist_trace(
        trace_dir,
        run_id,
        loaded,
        started_at_utc,
        started_at,
        inputs,
        actions=actions,
        outputs=outputs,
        assertions=assertions,
        evaluation_fixture_sha256=fixture_hash,
        browser_version=browser_version,
        attempts=attempts,
        verification=verification,
        usage=usage,
        feed_transport=getattr(engine, "feed_transport", None),
    )
    return ReplayResult(
        verification=verification,
        attempts=attempts,
        workflow=loaded.workflow.name,
        manifest_digest=loaded.manifest_digest,
        outputs=outputs,
        actions=actions,
        duration_seconds=monotonic() - started_at,
        trace_path=trace_path,
        trace_error=trace_error,
    )


def _persist_trace(
    trace_dir: Path | None,
    run_id: str,
    loaded: LoadedWorkflow,
    started_at_utc: datetime,
    started_at: float,
    inputs: dict[str, object],
    *,
    actions: tuple[ActionResult, ...],
    outputs: dict[str, OutputValue],
    assertions: tuple[AssertionResult, ...],
    browser_version: str,
    usage: ReplayUsage | None,
    error: WorkflowExecutionError | None = None,
    attempts: tuple[TraceAttempt, ...] = (),
    evaluation_fixture_sha256: str | None = None,
    verification: dict[str, Verification] | None = None,
    feed_transport: str | None = None,
) -> tuple[str | None, str | None]:
    """Return a saved trace path or a safe diagnostic for storage failure."""

    if trace_dir is None:
        return None, None

    finished_at = datetime.now(UTC)
    if error:
        attempts = error.attempts
    trace = WorkflowTrace(
        verification=verification or {},
        attempts=list(attempts),
        final_method=attempts[-1].method if attempts and not error else None,
        schema_version=4
        if loaded.workflow.http
        else 3
        if any(s.paging or s.for_each for s in loaded.workflow.steps)
        else 2
        if any(isinstance(d, StructuredOutput) for d in loaded.workflow.outputs.values())
        else 1,
        status=TraceStatus.FAILED if error else TraceStatus.COMPLETED,
        metadata=TraceMetadata(
            usage=usage,
            feed_transport=feed_transport,
            evaluation_fixture_sha256=evaluation_fixture_sha256,
            run_id=run_id,
            started_at=started_at_utc,
            finished_at=finished_at,
            duration_seconds=max(0.0, monotonic() - started_at),
            workflow_name=loaded.workflow.name,
            workflow_version=loaded.workflow.version,
            manifest_digest=loaded.manifest_digest,
            python_version=platform.python_version(),
            playwright_version=_package_version("playwright"),
            browser_name="none"
            if loaded.workflow.http
            and not evaluation_fixture_sha256
            and not any(a.method == "playwright" for a in attempts)
            else "chromium",
            browser_version=browser_version,
            platform=platform.platform(),
            publication=(
                {
                    "tool_id": loaded.publication.tool_id,
                    "version": loaded.publication.version,
                    "candidate_sha256": loaded.publication.candidate_sha256,
                }
                if loaded.publication
                else None
            ),
        ),
        inputs=redact_inputs(loaded.workflow, inputs),
        actions=[
            TraceAction(
                step_id=action.step_id,
                action=str(action.action),
                status=str(action.status),
                output_key=action.output_key,
                duration_seconds=max(0.0, action.duration_seconds),
                pages=list(action.pages),
            )
            for action in actions
        ],
        outputs=redact_outputs(outputs, loaded.workflow, inputs),
        assertions=[
            TraceAssertion(
                assertion_id=assertion.assertion_id,
                assertion=assertion.assertion,
                field=assertion.field,
                status=str(assertion.status),
            )
            for assertion in assertions
        ],
        error=(
            TraceError(
                category=str(error.category),
                path=error.path,
                message=redact_text(error.message, loaded.workflow, inputs),
                screenshot_path=error.screenshot_path,
            )
            if error
            else None
        ),
        screenshots=[error.screenshot_path] if error and error.screenshot_path else [],
    )
    try:
        return str(write_trace(trace, trace_dir, run_id)), None
    except OSError:
        if error and error.screenshot_path:
            with suppress(OSError):
                Path(error.screenshot_path).unlink(missing_ok=True)
            error.screenshot_path = None
        return None, TRACE_STORAGE_MESSAGE


def _failure_screenshot_path(trace_dir: Path | None, run_id: str) -> Path | None:
    if trace_dir is None:
        return None
    return trace_dir / f"{run_id}-failure.png"


async def _capture_failure_screenshot(page: Page, path: Path | None) -> str | None:
    """Capture a best-effort failure screenshot without hiding the original error."""

    if path is None:
        return None
    try:
        await page.screenshot(path=str(path), full_page=True)
    except Exception:
        return None
    return str(path)


def _package_version(package_name: str) -> str:
    try:
        return package_version(package_name)
    except PackageNotFoundError:
        return "unknown"


async def execute_steps(
    page: Page,
    workflow: Workflow,
    inputs: dict[str, object],
    *,
    allowed_domains: list[str] | None = None,
    boundary: BrowserBoundary | None = None,
    resume: Continuation | None = None,
) -> StepExecution:
    """Execute the declared read-only steps in their authored order."""

    outputs: dict[str, OutputValue] = {}
    actions: list[ActionResult] = []
    plan = workflow.inventory
    for step in workflow.steps:
        page_evidence: list[TracePage] = []
        output_key: str | None = step.id if step.id in workflow.outputs else None
        step_started_at = monotonic()
        try:
            _check_boundary(boundary, step.id)
            if boundary is not None:
                boundary.download_active = (
                    step.action is StepAction.DOWNLOAD and workflow.permissions.downloads
                )
            if step.action is StepAction.GOTO:
                url = render_url_template(step.url or "", inputs)
                response = await navigation.navigate(
                    page, workflow, step, url, allowed_domains, boundary
                )
                if (
                    workflow.http
                    or workflow.details
                    or workflow.permissions.static_only
                    or any(s.paging or s.for_each for s in workflow.steps)
                ) and (response is None or not 200 <= response.status < 300):
                    _check_boundary(boundary, step.id)
                    raise WorkflowExecutionError(
                        ExecutionFailureCategory.RUNTIME,
                        f"steps.{step.id}",
                        "The page returned an unsuccessful response."
                        + ("" if workflow.http else " Collection is incomplete."),
                    )
            elif step.action in interaction.CONTROLS:
                if step.search and boundary is None:
                    raise PagingPermissionError(
                        f"steps.{step.id}", "Search needs a protected browser."
                    )
                await interaction.interact(page, step, lambda value: render_template(value, inputs))
            elif step.action is StepAction.EXTRACT_TEXT:
                selector = render_template(step.selector or "", inputs)
                value = await extraction.text(page, step, selector)
                if output_key is not None:
                    outputs[output_key] = value
            elif step.action is StepAction.EXTRACT_RECORDS:
                outputs.update(
                    await extraction.records(
                        page,
                        workflow,
                        step,
                        inputs,
                        boundary,
                        lambda: _check_boundary(boundary, step.id),
                        page_evidence,
                        allowed_domains,
                        resume,
                    )
                )
            elif step.action is StepAction.FOR_EACH:
                outputs.update(
                    await collection.visit_details(
                        page,
                        workflow,
                        boundary,
                        lambda: _check_boundary(boundary, step.id),
                        page_evidence,
                        outputs[step.for_each.source],
                        inputs,
                    )
                )
            elif step.action is StepAction.DOWNLOAD:
                async with page.expect_download(
                    timeout=step.timeout_seconds * 1000
                ) as download_info:
                    await page.locator(render_template(step.selector or "", inputs)).click(
                        timeout=step.timeout_seconds * 1000,
                    )
                download = await download_info.value
                if output_key is not None:
                    outputs[output_key] = download.suggested_filename
            else:
                raise WorkflowExecutionError(
                    ExecutionFailureCategory.RUNTIME,
                    f"steps.{step.id}",
                    f"Replay does not support action '{step.action}'.",
                )
            if boundary:
                if workflow.static_listing:
                    await boundary.check_blocked_frames()
                await boundary.check_access()
            _check_boundary(boundary, step.id)
        except asyncio.CancelledError as error:
            error.actions = tuple(actions) + (
                ActionResult(
                    step_id=step.id,
                    action=step.action,
                    status=ActionStatus.FAILED,
                    output_key=output_key,
                    duration_seconds=monotonic() - step_started_at,
                    pages=tuple(page_evidence),
                ),
            )
            raise
        except OutputValidationError as error:
            raise WorkflowExecutionError(
                ExecutionFailureCategory.PERMISSION
                if isinstance(error, PagingPermissionError)
                else ExecutionFailureCategory.ASSERTION,
                error.path,
                error.message + (" Collection is incomplete." if step.paging or plan else ""),
                conflict=isinstance(error, RecordConflict),
                actions=tuple(actions)
                + (
                    ActionResult(
                        step_id=step.id,
                        action=step.action,
                        status=ActionStatus.FAILED,
                        output_key=output_key,
                        duration_seconds=monotonic() - step_started_at,
                        pages=tuple(page_evidence),
                    ),
                ),
            ) from None
        except WorkflowExecutionError as error:
            if step.paging or plan:
                error.message += " Collection is incomplete; no results were returned."
            if not error.actions:
                error.actions = tuple(actions) + (
                    ActionResult(
                        step_id=step.id,
                        action=step.action,
                        status=ActionStatus.FAILED,
                        output_key=output_key,
                        duration_seconds=monotonic() - step_started_at,
                        pages=tuple(page_evidence),
                    ),
                )
            raise
        except Exception as error:
            violation = boundary.failure if boundary is not None else None
            if violation:
                category = (
                    ExecutionFailureCategory.RUNTIME
                    if violation.code in RUNTIME_VIOLATIONS
                    else ExecutionFailureCategory.PERMISSION
                )
                message = violation.message
            elif isinstance(error, (TimeoutError, PlaywrightTimeoutError)):
                category = ExecutionFailureCategory.RUNTIME
                message = f"Action '{step.action}' timed out after {step.timeout_seconds} seconds."
            else:
                category = ExecutionFailureCategory.RUNTIME
                message = "Browser action failed." if workflow.http else _runtime_message(error)
            if step.paging or plan:
                if violation:
                    message = violation.message
                elif isinstance(error, TimeoutError):
                    message = "Paging exceeded its total deadline."
                elif isinstance(error, PlaywrightTimeoutError):
                    message = "A paging browser operation timed out."
                else:
                    message = "A paging browser operation failed."
                message += " Collection is incomplete; no results were returned."
            raise WorkflowExecutionError(
                category,
                f"steps.{step.id}",
                message,
                actions=tuple(actions)
                + (
                    ActionResult(
                        step_id=step.id,
                        action=step.action,
                        status=ActionStatus.FAILED,
                        output_key=output_key,
                        duration_seconds=monotonic() - step_started_at,
                        pages=tuple(page_evidence),
                        rows_read=0 if isinstance(error, EmptyFeed) else None,
                    ),
                ),
            ) from error
        finally:
            if boundary is not None:
                boundary.download_active = False

        actions.append(
            ActionResult(
                step_id=step.id,
                action=step.action,
                status=ActionStatus.COMPLETED,
                output_key=output_key,
                rows_read=len(outputs[step.id])
                if step.record and isinstance(outputs.get(step.id), list)
                else None,
                duration_seconds=monotonic() - step_started_at,
                pages=tuple(page_evidence),
            )
        )
    return StepExecution(outputs=outputs, actions=tuple(actions))


def _check_boundary(boundary: BrowserBoundary | None, step_id: str) -> None:
    if boundary and boundary.access_stop and not boundary.failure:
        raise WorkflowExecutionError(
            ExecutionFailureCategory.PERMISSION, f"steps.{step_id}", "No results were returned."
        )
    violation: BrowserViolation | None = boundary.failure if boundary is not None else None
    if violation:
        raise WorkflowExecutionError(
            ExecutionFailureCategory.RUNTIME
            if violation.code in RUNTIME_VIOLATIONS
            else ExecutionFailureCategory.PERMISSION,
            f"steps.{step_id}",
            violation.message,
        )


def render_template(template: str, inputs: dict[str, object]) -> str:
    """Render declared workflow input placeholders without evaluating arbitrary expressions."""

    def replace(match: re.Match[str]) -> str:
        return _template_value(match.group(1), inputs)

    return TEMPLATE_PATTERN.sub(replace, template)


def render_url_template(template: str, inputs: dict[str, object]) -> str:
    """Encode raw inputs once as URL component data, preserving authored URL text."""

    parsed = validate_url_template(template)
    path_inputs = set(TEMPLATE_PATTERN.findall(parsed.path))

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        value = _template_value(name, inputs)
        # Chromium normalizes dot segments even when their dots are percent-encoded.
        if name in path_inputs and value in {"", ".", ".."}:
            raise WorkflowExecutionError(
                ExecutionFailureCategory.INPUT,
                f"inputs.{name}",
                "A path-segment input cannot be empty, '.' or '..'.",
            )
        return quote(value, safe="")

    return TEMPLATE_PATTERN.sub(replace, template)


def _template_value(name: str, inputs: dict[str, object]) -> str:
    if name not in inputs:
        raise WorkflowExecutionError(
            ExecutionFailureCategory.INPUT,
            f"inputs.{name}",
            "Template references an input that was not provided.",
        )
    value = inputs[name]
    return str(value).lower() if isinstance(value, bool) else str(value)


def process_outputs(workflow: Workflow, raw_outputs: dict[str, object]) -> dict[str, OutputValue]:
    """Convert browser text once and validate the complete, closed output contract.

    Errors describe the expected type without echoing page values. Numbers use
    finite floats that retain the JSON decimal value when serialized. Overflow,
    underflow and precision loss are refused instead of silently changing data.
    """

    try:
        return validate_outputs(workflow, raw_outputs)
    except OutputValidationError as error:
        raise WorkflowExecutionError(
            ExecutionFailureCategory.ASSERTION,
            error.path,
            error.message,
            conflict=isinstance(error, RecordConflict),
        ) from None


def evaluate_success_assertions(
    assertions: list[SuccessAssertion], outputs: dict[str, OutputValue]
) -> tuple[AssertionResult, ...]:
    """Verify V0 post-run output assertions before reporting replay success."""

    results: list[AssertionResult] = []
    for assertion in assertions:
        value = outputs.get(assertion.field)
        if assertion.assertion == "output_not_empty" and (
            value is None
            or isinstance(value, str)
            and not value.strip()
            or isinstance(value, (list, dict))
            and not value
        ):
            raise WorkflowExecutionError(
                ExecutionFailureCategory.ASSERTION,
                f"success.{assertion.id}",
                f"Output '{assertion.field}' is empty or was not extracted.",
                assertions=tuple(results)
                + (
                    AssertionResult(
                        assertion_id=assertion.id,
                        assertion=assertion.assertion,
                        field=assertion.field,
                        status=AssertionStatus.FAILED,
                    ),
                ),
            )
        if assertion.assertion == "output_matches_schema" and value is None:
            raise WorkflowExecutionError(
                ExecutionFailureCategory.ASSERTION,
                f"success.{assertion.id}",
                "The required structured output was not extracted.",
            )
        results.append(
            AssertionResult(
                assertion_id=assertion.id,
                assertion=assertion.assertion,
                field=assertion.field,
                status=AssertionStatus.PASSED,
            )
        )
    return tuple(results)


def _runtime_message(error: Exception) -> str:
    return str(error) or error.__class__.__name__
