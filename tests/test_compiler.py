from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from browser_to_mcp.compiler import (
    CompiledWorkflow,
    SchemaCompilationError,
    compile_workflow,
    compile_workflows,
)
from browser_to_mcp.loader import LoadedWorkflow, load_workflow
from browser_to_mcp.models import WorkflowInput, WorkflowOutput

WORKFLOW_PATH = Path(__file__).parents[1] / "workflows" / "hn_search.yaml"


def test_compilation_is_deterministic_and_includes_provenance_schema() -> None:
    loaded = load_workflow(WORKFLOW_PATH)

    first = compile_workflow(loaded)
    second = compile_workflow(loaded)

    assert first.name == second.name == "hn_search"
    assert first.description == second.description
    assert first.input_schema == second.input_schema
    assert first.output_schema == second.output_schema
    assert first.output_schema["properties"]["workflow"] == {
        "const": "hn_search",
        "title": "Workflow",
        "type": "string",
    }
    assert first.output_schema["properties"]["manifest_digest"]["const"] == loaded.manifest_digest
    assert first.output_schema["properties"]["trace_path"] == {
        "anyOf": [{"type": "string"}, {"type": "null"}],
        "title": "Trace Path",
    }
    assert first.output_schema["properties"]["outputs"]["$ref"]
    assert "Read-only reviewed workflow" in first.description


def test_compiled_input_model_is_strict_and_preserves_constraints() -> None:
    compiled = compile_workflow(load_workflow(WORKFLOW_PATH))

    assert compiled.input_schema == {
        "additionalProperties": False,
        "properties": {
            "query": {
                "description": "Search query.",
                "minLength": 1,
                "title": "Query",
                "type": "string",
            }
        },
        "required": ["query"],
        "title": "HnSearchArguments",
        "type": "object",
    }
    assert compiled.input_model.model_validate({"query": "mcp"}).query == "mcp"

    for arguments in ({}, {"query": ""}, {"query": 42}, {"query": "mcp", "extra": True}):
        with pytest.raises(ValidationError):
            compiled.input_model.model_validate(arguments)


def test_compiled_output_model_maps_declared_fields_and_provenance() -> None:
    loaded = load_workflow(WORKFLOW_PATH)
    compiled = compile_workflow(loaded)
    result = {
        "workflow": "hn_search",
        "manifest_digest": loaded.manifest_digest,
        "outputs": {"results": "visible results"},
        "trace_path": None,
        "duration_seconds": 0.125,
    }

    validated = compiled.output_model.model_validate(result)
    assert validated.trace_error is None
    assert validated.model_dump(mode="json", exclude_unset=True) == result
    with_trace_error = {**result, "trace_error": "Could not save the replay trace."}
    assert (
        compiled.output_model.model_validate(with_trace_error).model_dump(mode="json")
        == with_trace_error
    )
    assert compiled.output_schema["properties"]["outputs"]["$ref"].endswith("Outputs")
    outputs_schema = compiled.output_schema["$defs"]["HnSearchOutputs"]
    assert outputs_schema["additionalProperties"] is False
    assert outputs_schema["properties"]["results"] == {
        "description": "Visible matching results.",
        "title": "Results",
        "type": "string",
    }
    assert outputs_schema["required"] == ["results"]


def test_compiler_maps_all_supported_primitive_types() -> None:
    source = load_workflow(WORKFLOW_PATH)
    workflow = source.workflow.model_copy(
        update={
            "inputs": {
                "text": WorkflowInput(type="string"),
                "count": WorkflowInput(type="integer"),
                "ratio": WorkflowInput(type="number"),
                "enabled": WorkflowInput(type="boolean"),
            },
            "outputs": {
                "text": WorkflowOutput(type="string"),
                "count": WorkflowOutput(type="integer"),
                "ratio": WorkflowOutput(type="number"),
                "enabled": WorkflowOutput(type="boolean"),
            },
        }
    )
    compiled = compile_workflow(LoadedWorkflow(workflow, source.manifest_digest))

    assert {
        name: compiled.input_schema["properties"][name]["type"]
        for name in ("text", "count", "ratio", "enabled")
    } == {
        "text": "string",
        "count": "integer",
        "ratio": "number",
        "enabled": "boolean",
    }
    assert {
        name: compiled.output_schema["$defs"]["HnSearchOutputs"]["properties"][name]["type"]
        for name in ("text", "count", "ratio", "enabled")
    } == {
        "text": "string",
        "count": "integer",
        "ratio": "number",
        "enabled": "boolean",
    }


@pytest.fixture
def numeric_contract() -> CompiledWorkflow:
    source = load_workflow(WORKFLOW_PATH)
    workflow = source.workflow.model_copy(
        update={
            "inputs": {
                "ratio": WorkflowInput(type="number"),
                "offset": WorkflowInput(type="number", required=False),
            }
        }
    )
    return compile_workflow(LoadedWorkflow(workflow, source.manifest_digest))


@pytest.mark.parametrize("field", ["ratio", "offset"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_compiled_input_model_rejects_non_finite_numbers(
    numeric_contract, field: str, value: float
) -> None:
    with pytest.raises(ValidationError) as error:
        numeric_contract.input_model.model_validate({"ratio": 1, field: value})

    assert [(e["loc"], e["type"]) for e in error.value.errors()] == [((field,), "finite_number")]


@pytest.mark.parametrize("value", ["1e999", "-1e999"])
def test_compiled_input_model_rejects_json_number_overflow(numeric_contract, value: str) -> None:
    with pytest.raises(ValidationError) as error:
        numeric_contract.input_model.model_validate_json(f'{{"ratio": {value}}}')

    assert error.value.errors()[0]["loc"] == ("ratio",)
    assert error.value.errors()[0]["type"] == "finite_number"


def test_compiled_input_model_preserves_finite_and_optional_numbers(numeric_contract) -> None:
    model = numeric_contract.input_model
    validated = model.model_validate({"ratio": 1, "offset": -1250.5})
    assert validated.model_dump() == {"ratio": 1.0, "offset": -1250.5}
    assert model.model_validate({"ratio": 0}).offset is None
    assert model.model_validate({"ratio": 0, "offset": None}).offset is None
    with pytest.raises(ValidationError) as error:
        model.model_validate({"ratio": "1.25"})
    assert error.value.errors()[0]["loc"] == ("ratio",)


def test_compiler_rejects_generated_name_collisions() -> None:
    loaded = load_workflow(WORKFLOW_PATH)

    with pytest.raises(SchemaCompilationError, match="generated by workflows"):
        compile_workflows([loaded, loaded])


@pytest.mark.parametrize("name", ["Invalid-name", "1invalid", "invalid name", "class"])
def test_compiler_rejects_names_unsupported_by_mcp_models(name: str) -> None:
    source = load_workflow(WORKFLOW_PATH)
    invalid = source.workflow.model_copy(update={"name": name})

    with pytest.raises(SchemaCompilationError, match="Tool names"):
        compile_workflow(LoadedWorkflow(invalid, source.manifest_digest))


def test_compiler_rejects_unsupported_input_schema_types() -> None:
    source = load_workflow(WORKFLOW_PATH)
    invalid_input = WorkflowInput.model_construct(type="array", required=True)
    invalid = source.workflow.model_copy(update={"inputs": {"query": invalid_input}})

    with pytest.raises(SchemaCompilationError, match="not supported"):
        compile_workflow(LoadedWorkflow(invalid, source.manifest_digest))


def test_compiler_rejects_input_names_unsupported_by_python_argument_models() -> None:
    source = load_workflow(WORKFLOW_PATH)
    invalid = source.workflow.model_copy(
        update={"inputs": {"not-valid": source.workflow.inputs["query"]}}
    )

    with pytest.raises(SchemaCompilationError, match="Field names"):
        compile_workflow(LoadedWorkflow(invalid, source.manifest_digest))


def test_input_schema_preserves_its_additional_model_api_name_restriction() -> None:
    source = load_workflow(WORKFLOW_PATH)
    workflow = source.workflow.model_copy(
        update={"inputs": {"model_dump_one_level": source.workflow.inputs["query"]}}
    )
    with pytest.raises(SchemaCompilationError, match="conflicts with the schema model API"):
        compile_workflow(LoadedWorkflow(workflow, source.manifest_digest))


def test_search_control_compiles_only_the_reviewed_values():
    from browser_to_mcp.models import WorkflowStep
    from browser_to_mcp.validation import WorkflowValidationError

    loaded = load_workflow(WORKFLOW_PATH)
    workflow = loaded.workflow
    page = "https://hn.algolia.com/"
    workflow.steps[0].url = page
    fields = workflow.steps[0].model_dump(exclude_none=True)
    fields.pop("url")
    fields.update(
        action="select",
        id="choose",
        selector="#term",
        value="{{query}}",
        search={"url": page, "values": ["cats", "dogs"]},
    )
    workflow.steps.insert(1, WorkflowStep(**fields))
    compiled = compile_workflow(loaded)
    assert compiled.input_schema["properties"]["query"]["enum"] == ["cats", "dogs"]
    with pytest.raises(ValidationError):
        compiled.input_model(query="other")
    for patch in (
        {"search": None},
        {"selector": "{{query}}"},
        {"action": "evaluate"},
        {"selector": "#first, #second"},
        {"action": "press", "key": "Enter"},
    ):
        with pytest.raises(ValidationError):
            WorkflowStep(**(fields | patch))
    workflow.steps[1].search.url = page + "other"
    with pytest.raises(WorkflowValidationError, match="approved document"):
        compile_workflow(loaded)
