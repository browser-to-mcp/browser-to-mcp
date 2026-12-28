"""Closed public job records and fixed, safe diagnostics."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from browser_to_mcp.access.diagnostics import Diagnostic
from browser_to_mcp.browser_policy import MESSAGES as BROWSER_MESSAGES
from browser_to_mcp.chromium import LAUNCH_MESSAGES
from browser_to_mcp.observation.frames import MAX_FRAMES, FrameNotice
from browser_to_mcp.observation.shadow_dom import COMPONENT_MESSAGES
from browser_to_mcp.resources import MAX_BLOCKED_RESOURCES, BlockedResource
from browser_to_mcp.runtime.budgets import Budgets as Budgets
from browser_to_mcp.runtime.budgets import ListingLimit
from browser_to_mcp.verification.completeness import Verification


class State(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING = "waiting_for_input"
    REVIEW = "ready_for_review"
    FAILED = "failed"
    CANCELLED = "cancelled"
    COMPLETED = "completed"


TERMINAL = {State.FAILED, State.CANCELLED, State.COMPLETED}
TRANSITIONS = {
    State.QUEUED: {State.RUNNING, State.FAILED, State.CANCELLED},
    State.RUNNING: {State.WAITING, State.REVIEW, State.FAILED, State.CANCELLED, State.COMPLETED},
    State.WAITING: {State.QUEUED, State.FAILED, State.CANCELLED},
    State.REVIEW: {State.QUEUED, State.FAILED, State.CANCELLED},
    **{state: set() for state in TERMINAL},
}


class ClosedModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Retrieval(ClosedModel):
    """A bounded read requested by the caller, never by a page or proposal."""

    count: ListingLimit | None = None
    static_only: Annotated[bool, Field(strict=True)] = False


class Usage(ClosedModel):
    browser_actions: int = 0
    model_requests: int = 0
    tokens: int = 0
    cost_microusd: int = 0
    output_bytes: int = 0


QUESTION_TEXT = {
    "draft_proposal": (
        "Read this job's task context, then submit a JSON draft proposal with "
        "submit_task_proposal. No separate model installation is needed.",
        [],
    ),
    "review_draft": (
        "Keep this checked draft? Keeping it does not run or publish it.",
        ["keep", "discard"],
    ),
    "output_shape": (
        "Should the draft return one record or a list of records?",
        ["single", "list"],
    ),
}
QuestionKind = Literal["review_draft", "output_shape", "draft_proposal"]


class Question(ClosedModel):
    id: str
    kind: QuestionKind
    prompt: str
    choices: list[str]


MESSAGES = {
    **LAUNCH_MESSAGES,
    **COMPONENT_MESSAGES,
    "invalid_retrieval": (
        "Retrieve a public array with client generation on a managed server. Use a concrete "
        "URL and no inputs. Count must fit the row limit. Static-only reads cannot page "
        "or grant scripts or reviewed requests."
    ),
    "listing_source_changed": "The list changed order or skipped rows. Start a fresh read.",
    "listing_stalled": "The list stopped advancing without a verified end.",
    "listing_ambiguous": "Multiple paging controls matched. Narrow their scope.",
    "listing_record_limit": "The listing exceeded its scan limit before it could be verified.",
    "detail_unavailable": "A public detail page was blocked or unavailable. No complete result.",
    "detail_missing": "A required detail field is missing or blank. Check the detail selectors.",
    "detail_limit": "Detail visits or text exceeded the limit. Request fewer rows or fields.",
    "execution_failed": (
        "Listing execution could not be verified. Any preview is partial. "
        "No additional access was granted."
    ),
    "temporary_task": (
        "Use temporary=true only for a single public page with generation=client "
        "on a managed jobs server. Inventory and multi-page builds require normal review."
    ),
    "invalid_task": (
        "Supply a name, concrete starting URL, allowed domains, task description, "
        "input definitions, and output fields. Use public data only. "
        "Choose object or array, or answer the shape question."
    ),
    "invalid_feed_task": (
        "Choose the exact page and hostname of a reviewed feed with one public GET and no "
        "scripts. Request only a text field named title, with no inputs or paging. "
        "Check that the approved profile has not changed."
    ),
    "invalid_inventory_proposal": (
        "Submit only the inventory selectors for category links, a numbered listing "
        "with rating tokens, and all required detail fields. Keep paths and limits in the task."
    ),
    "invalid_proposal": (
        "The model draft did not match the task or supported workflow rules. "
        "Check the requested fields and URL inputs, then start a new attempt."
    ),
    "repeated_proposal": "The revised proposal repeated the failed workflow. Stopped.",
    "provider_configuration": (
        "Choose a worker provider: openai with an API key, model and price limits, "
        "or llama_cpp with a local model URL. Client generation needs neither. "
        "See the task-builder guide; never put keys in tasks or answers."
    ),
    "provider_unavailable": (
        "The configured model provider could not answer. Check setup, access and context size. "
        "This attempt was not retried."
    ),
    "provider_response": (
        "The provider returned an incomplete or invalid response. Check its model and context "
        "size, or raise the output-token limit within your budget, then start a new attempt."
    ),
    "page_too_large": (
        "The page exceeds the inspection budget even after checking for repeated rows. "
        "Choose a more specific listing."
    ),
    "listing_incomplete": (
        "The proposed rows do not match the observed listing. Check the results area and row "
        "selector, or inspect the page again if it changed. No partial result was accepted."
    ),
    "listing_row_limit": (
        "The page has more matching rows than max_items. Increase the requested limit "
        "or narrow the listing. No partial result was returned."
    ),
    "preview_failed": (
        "The proposed selectors could not read the requested fields on the starting page. "
        "Check the page and field descriptions, then start a new attempt."
    ),
    "task_login": "This task needs login. Choose a public page that works without an account.",
    "task_challenge": (
        "The page has an access challenge. Stop and choose an accessible permitted public page."
    ),
    "task_interaction": (
        "This task needs unsupported interaction. Use a listing or a search URL with input values."
    ),
    "task_ambiguous": (
        "The task or page is ambiguous. Describe the exact fields and choose a more specific page."
    ),
    "listing_not_ready": (
        "The listing stayed empty or busy during the bounded wait. No complete list could "
        "be verified. Review any blocked resources before starting a new attempt."
    ),
    "task_missing_data": (
        "The requested data was not found in the bounded page view. "
        "Check the starting page and requested fields."
    ),
    "page_unavailable": (
        "The page could not be read under the browser policy. Check the URL, access, and required "
        "hosts. Redirects, login and challenge bypass are unsupported."
    ),
    "page_timeout": "The starting page did not load within the navigation time limit.",
    "invalid_request": "Use valid job arguments and declared limits.",
    "invalid_request_key": (
        "Use a fresh lowercase, hyphenated UUIDv4 for request_key. "
        "Reuse it only to retry the identical request."
    ),
    "invalid_candidate": (
        "The candidate must be a supported public read-only workflow without secrets."
    ),
    "missing_static_restriction": (
        "This older draft did not keep the HTML-only setting. Rebuild it with scripts off "
        "before saving or importing it."
    ),
    "not_found": "This job does not exist or its retained record has expired.",
    "store_unavailable": "The local job store is unavailable or has an unsupported schema.",
    "conflict": (
        "This request key was already used for different work. Use a new key for a new attempt."
    ),
    "expired_key": (
        "This request was already handled and its job record expired. It was not restarted."
    ),
    "stale_answer": "This question is no longer current. Read the job again before answering.",
    "invalid_answer": (
        "Choose one of the current question's listed answers. Do not send credentials."
    ),
    "invalid_transition": "This job state does not allow that operation.",
    "cancelled": "The job was cancelled. No tool was published.",
    "interrupted": (
        "The worker stopped during this phase. Work was not retried; start a new attempt."
    ),
    "worker_failed": (
        "The job could not finish. Raw worker details were omitted. No tool was published."
    ),
    "worker_busy": "Another worker already owns this local job directory.",
    "budget_wall_seconds": (
        "The total time limit was reached, including time waiting for an answer."
    ),
    "budget_browser_actions": (
        "The browser-action limit was reached before another action could start."
    ),
    "budget_model_requests": (
        "The model-request limit was reached before another request could start."
    ),
    "budget_tokens": "The reserved token limit was reached before another request could start.",
    "budget_cost_microusd": (
        "The reserved cost limit was reached before another request could start."
    ),
    "budget_output_bytes": "The draft output-size limit was exceeded.",
    "capacity": (
        "The local store is full. Clean up expired jobs. If the request receipt limit is reached, "
        "choose a new private job directory for new attempts."
    ),
}

MESSAGES.update({f"page_{code}": message for code, message in BROWSER_MESSAGES.items()})


class JobError(Exception):
    def __init__(self, code: str, *, path: str | None = None, reason: str | None = None):
        self.path = path
        self.code = code
        self.reason = reason or code
        self.message = MESSAGES[code]
        self.diagnostic: Diagnostic | None = None
        super().__init__(self.message)

    def payload(self):
        payload = {"status": "error", "code": self.code, "message": self.message}
        if self.path:
            payload["path"] = self.path
        return payload


class Failure(ClosedModel):
    code: str
    message: str


class Artifact(ClosedModel):
    filename: str
    sha256: str
    manifest_digest: str


ReadPath = Literal[
    "listing_and_details",
    "reviewed_search",
    "reviewed_frames",
    "open_shadow",
    "rendered_dom",
    "visible_html",
    "structured_data",
    "accessibility",
]


class Strategy(ClosedModel):
    initial_html: bool = Field(default=False, exclude_if=lambda value: not value)
    chosen: ReadPath
    ranked: list[ReadPath] = Field(min_length=1, max_length=8)
    rejected: dict[
        ReadPath,
        Literal[
            "no_grant",
            "no_reviewed_document",
            "no_visible_root",
            "static_only",
            "no_rendering_needed",
            "conflict",
            "unverified",
            "no_repeated_roles",
        ],
    ]
    paging: Literal["numbered", "scroll", "load_more", "first_batch"]


class BuildReport(ClosedModel):
    verification: dict[str, Verification] = Field(default_factory=dict, exclude_if=lambda v: not v)
    strategy: Strategy | None = Field(default=None, exclude_if=lambda v: v is None)
    provider: Literal["engine", "mcp_client", "openai", "llama_cpp", "controlled"]
    model: str | None = None
    prompt_tokens: int | None = Field(ge=0)
    completion_tokens: int | None = Field(ge=0)
    model_seconds: float | None = Field(ge=0, allow_inf_nan=False)
    browser_seconds: float = Field(ge=0, allow_inf_nan=False)
    api_cost_microusd: Literal[0] | None = 0
    estimated_cost_microusd: int | None = Field(default=None, ge=0)
    input_microusd_per_million: int | None = Field(default=None, ge=0)
    output_microusd_per_million: int | None = Field(default=None, ge=0)
    cost_basis: Literal["local_no_api", "configured_rates", "external_client"] = "local_no_api"
    checks: list[
        Literal[
            "schema",
            "policy",
            "compiler",
            "first_page_preview",
            "sampled_row_coverage",
            "reviewed_response",
        ]
    ]


class Recovery(ClosedModel):
    original_failure: str
    reason: str
    strategies: list[str]
    remaining: dict[str, int | float]
    outcome: str


class JobSnapshot(ClosedModel):
    id: str
    kind: Literal["prepare_workflow", "generate_workflow"]
    generation: Literal["client", "provider"] | None = None
    state: State
    revision: int
    stage: str
    created_at: float
    updated_at: float
    deadline: float
    budgets: Budgets
    usage: Usage
    recovery: Recovery | None = Field(default=None, exclude_if=lambda v: v is None)
    question: Question | None
    cancel_requested: bool
    error: Failure | None
    artifact: Artifact | None
    report: BuildReport | None = None
    read_profile: dict[str, str | list[str]] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    feed_only: bool = Field(default=False, strict=True, exclude_if=lambda v: not v)
    dependencies: list[dict[str, str | int]] = Field(
        default_factory=list, max_length=16, exclude_if=lambda items: not items
    )
    frames: list[FrameNotice] = Field(
        default_factory=list, max_length=MAX_FRAMES, exclude_if=lambda items: not items
    )
    blocked_resources: list[BlockedResource] = Field(
        default_factory=list, max_length=MAX_BLOCKED_RESOURCES, exclude_if=lambda items: not items
    )
