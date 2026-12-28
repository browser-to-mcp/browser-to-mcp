"""Suggest checks from the public contract alone. Never read previews or run a tool."""

from browser_to_mcp.compiler import CompiledWorkflow
from browser_to_mcp.evaluation.models import COVERAGE, PlanOrigin, Suite
from browser_to_mcp.loader import LoadedWorkflow
from browser_to_mcp.models import StructuredOutput
from browser_to_mcp.runtime.budgets import input_limits


def origin(loaded: LoadedWorkflow, candidate_sha256: str) -> PlanOrigin:
    return PlanOrigin(
        generator="workflow-v1",
        candidate_sha256=candidate_sha256,
        manifest_digest=loaded.manifest_digest,
        workflow_version=loaded.workflow.version,
    )


def propose_tests(compiled: CompiledWorkflow, candidate_sha256: str):
    loaded = compiled.loaded
    workflow = loaded.workflow
    properties = compiled.input_schema["properties"]
    limits = input_limits(workflow)
    inputs = {}
    for name, field in properties.items():
        choices = field.get("enum", [])
        if name in limits:
            inputs[name] = 1
        elif field.get("type") == "boolean":
            inputs[name] = True
        else:
            inputs[name] = choices[0] if choices else field.get("const", field.get("default"))
    arrays = {
        name: output
        for name, output in workflow.outputs.items()
        if isinstance(output, StructuredOutput) and output.type == "array"
    }
    cases = []

    def add(name, coverage, goal, values=None):
        cases.append(
            dict(
                id=name, covers=[coverage], goal=goal, inputs=inputs | (values or {}), expected=None
            )
        )

    fields = [
        f"{name} ({', '.join(output.record_fields)})"
        if isinstance(output, StructuredOutput)
        else name
        for name, output in workflow.outputs.items()
    ]
    add(
        "example",
        "demonstration",
        (
            "Check every title and position in feed order against an independent list for "
            if workflow.permissions.feed_only
            else "Check the requested values and order against an independent example for "
        )
        + ", ".join(fields)[:1500]
        + ".",
    )
    alternates = {}
    for index, (name, definition) in enumerate(workflow.inputs.items(), 1):
        choices = properties[name].get("enum", [])
        alternate = choices[1] if len(choices) > 1 else None
        if name in limits and limits[name].maximum > 1:
            alternate = 2
        if definition.type == "boolean":
            alternate = False
        alternates[name] = alternate
        add(
            f"unseen_{index}",
            "changed_inputs",
            f"Change {name} ({definition.type}) to a new valid value with a different answer.",
            {name: alternate},
        )
        if name in limits:
            add(
                f"limit_{index}",
                "changed_inputs",
                f"Check the maximum {name} and the stop reason.",
                {name: limits[name].maximum},
            )
        elif definition.min_length:
            add(
                f"minimum_{index}",
                "changed_inputs",
                f"Check a {name} value exactly {definition.min_length} characters long.",
            )
    if len(inputs) > 1:
        add(
            "combined",
            "combined_filters",
            "Change two inputs together and check the combined result.",
            alternates,
        )
    if inputs:
        name = next(iter(inputs))
        add(
            "invalid",
            "invalid_input",
            f"Reject an invalid {name} before browsing.",
            {name: {} if workflow.inputs[name].type == "array" else []},
        )
    if workflow.permissions.feed_only:
        rule = workflow.steps[-1].record.duplicates
        add("changed", "changed_page", "Change the feed and check the new list in feed order.")
        add("duplicates", "changed_page", f"Repeat a title and check the draft's {rule} rule.")
        add("incomplete", "changed_page", "Remove a title from one feed row. Expect a refusal.")
        add("empty", "zero_results", "Supply a valid empty feed and check the exact refusal.")
        add(
            "denied",
            "changed_page",
            "Use a restricted test page. Check that the feed stays unread.",
        )
    elif arrays:
        rules = [
            f"{step.record.duplicates} by {step.record.unique_by or 'whole row'}"
            for step in workflow.steps
            if step.record
        ]
        add(
            "empty",
            "zero_results",
            "Verify an explicit empty state or the required refusal. A failed read is never empty.",
        )
        add(
            "duplicates",
            "changed_page",
            "Repeat a row. Verify original order and confirm the intended duplicate rule "
            + (", ".join(rules) or "for this list")[:1500]
            + ".",
        )
        add(
            "incomplete",
            "changed_page",
            "Leave the last row incomplete. Check that partial data cannot count as success.",
        )
        bounds = ", ".join(f"{name} ({out.max_items})" for name, out in arrays.items())
        add("boundary", "changed_page", "Check the exact row limit for " + bounds[:1500] + ".")
    if any(step.paging or step.for_each for step in workflow.steps):
        add(
            "pages",
            "multiple_pages",
            "Verify two or more batches, including overlap, the final row and the end marker.",
            {name: min(2, limit.maximum) for name, limit in limits.items()},
        )
    if not workflow.permissions.feed_only:
        add(
            "changed",
            "changed_page",
            "Move or remove the result area and check the expected failure.",
        )
        add(
            "malformed",
            "changed_page",
            "Supply a malformed field. Check types, zero, false and currency where applicable.",
        )
    if len(cases) > 100:
        raise ValueError("This workflow exceeds the supported test plan size.")
    covered = {c["covers"][0] for c in cases}
    return {
        "schema_version": 1,
        "name": workflow.name + " checks",
        "proposed_for": origin(loaded, candidate_sha256).model_dump(),
        "requirements_source": "",
        "expectations_source": "",
        "mode": None,
        "timeout_seconds": Suite.model_fields["timeout_seconds"].default,
        "wall_seconds": Suite.model_fields["wall_seconds"].default,
        "not_applicable": {
            tag: "Not used by this workflow." for tag in COVERAGE if tag not in covered
        },
        "cases": cases,
    }
