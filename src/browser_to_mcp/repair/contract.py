"""Review selector-only changes and extend an approved plan without touching the site."""

from copy import deepcopy

from pydantic import ValidationError

from browser_to_mcp.evaluation.models import Case, ExpectedOutputs, Suite
from browser_to_mcp.loader import LoadedWorkflow
from browser_to_mcp.models import Permissions, Risk, Workflow
from browser_to_mcp.observation.shadow_dom import uses_components
from browser_to_mcp.tracing import has_sensitive_outputs
from browser_to_mcp.verification.accuracy import difference
from browser_to_mcp.verification.assertions import origin


def check_scope(workflow: Workflow) -> None:
    grants = workflow.permissions
    standard = Permissions(allowed_domains=grants.allowed_domains, static_only=grants.static_only)
    if (
        not workflow.single_page_listing
        or workflow.inputs
        or workflow.details
        or len(workflow.outputs) != 1
        or workflow.risk != Risk.READ_ONLY
        or has_sensitive_outputs(workflow)
        or uses_components(workflow.steps[-1])
        or grants != standard
    ):
        raise ValueError("Repairs support only fixed public listings on one page.")


def _split(workflow: Workflow):
    """Everything outside the explicit selector list stays part of the frozen contract."""
    check_scope(workflow)
    contract = workflow.model_dump(mode="json")
    step = contract["steps"][-1]
    record = step["record"]
    prefix = f"steps.{step['id']}"
    selectors = {
        f"{prefix}.selector": step.pop("selector"),
        f"{prefix}.record.rows": record.pop("rows"),
    }
    for name, field in record["fields"].items():
        selectors[f"{prefix}.record.fields.{name}.selector"] = field.pop("selector")
    return contract, selectors


def review_change(original: Workflow, proposed: Workflow) -> dict:
    before, old = _split(original)
    after, new = _split(proposed)
    if difference(before, after):
        raise ValueError("Only the listing area, row and field selectors may change.")
    steps = [
        {"path": path, "before": value, "after": new[path]}
        for path, value in old.items()
        if new[path] != value
    ]
    if not steps:
        raise ValueError("The proposal did not change any selectors.")
    return {"steps": steps, "inputs": [], "outputs": [], "permissions": []}


def _same_answer(approved: Suite, case: Case, field: str) -> bool:
    if not isinstance(case.expected, ExpectedOutputs) or not case.expected.outputs.get(field):
        return False
    return any(
        c.required
        and "demonstration" in c.covers
        and isinstance(c.expected, ExpectedOutputs)
        and difference(c.expected.outputs, case.expected.outputs) is None
        for c in approved.cases
    )


def repair_plan(
    original_plan: dict, regression: dict, candidate: LoadedWorkflow, candidate_sha256: str
) -> dict:
    """Check the changed markup first, then every original case in its original order."""
    check_scope(candidate.workflow)
    try:
        approved = Suite.model_validate(original_plan)
        case = Case.model_validate(regression)
        if (
            not case.required
            or case.skip_reason
            or case.blocked_reason
            or case.inputs
            or case.covers != ["changed_page"]
            or not (case.fixture_html or "").strip()
            or case.fixture_feed is not None
            or any(c.fixture_html == case.fixture_html for c in approved.cases)
            or not _same_answer(approved, case, candidate.workflow.steps[-1].id)
        ):
            raise ValueError(
                "Provide a new required changed_page HTML fixture with the same independent "
                "answers as the approved demonstration."
            )
        plan = deepcopy(original_plan)
        plan["mode"] = "mixed"
        plan["cases"].insert(0, deepcopy(regression))
        if approved.proposed_for:
            plan["proposed_for"] = origin(candidate, candidate_sha256).model_dump(mode="json")
        Suite.model_validate(plan)
        return plan
    except ValidationError:
        # Raw validation errors can contain page data from the submitted fixture.
        raise ValueError(
            "Check the original plan and supply a valid, distinct repair case."
        ) from None
