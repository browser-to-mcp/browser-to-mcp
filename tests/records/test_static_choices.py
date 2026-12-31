"""Review the complete set of pages before starting an HTML-only listing."""

import asyncio
from unittest.mock import patch

import pytest
import yaml

from browser_to_mcp import load_workflow
from browser_to_mcp.compiler import compile_workflow
from browser_to_mcp.replay import PlaywrightReplayEngine, WorkflowExecutionError, replay_workflow
from browser_to_mcp.validation import WorkflowValidationError


def listing():
    raw = {
        "name": "chapters",
        "description": "Read a guide index.",
        "version": 1,
        "manifest": {"version": 1},
        "risk": "read_only",
        "permissions": {"allowed_domains": ["docs.example.org"], "static_only": True},
        "inputs": {"topic": {"type": "string", "page_choices": ["Trees", "Birds"]}},
        "steps": [
            {"action": "goto", "id": "open", "url": "https://docs.example.org/guide/{{topic}}"},
            {
                "action": "extract_records",
                "id": "sections",
                "selector": "article",
                "record": {
                    "rows": "h2",
                    "fields": {
                        "title": {"selector": "a"},
                        "url": {"selector": "a", "source": "href", "path_prefix": "/guide/"},
                    },
                    "unique_by": "url",
                },
            },
        ],
        "outputs": {
            "sections": {
                "type": "array",
                "max_items": 100,
                "items": {"properties": {"title": {"type": "string"}, "url": {"type": "string"}}},
            }
        },
        "success": [{"id": "present", "assertion": "output_not_empty", "field": "sections"}],
    }
    for step in raw["steps"]:
        step.update(
            timeout_seconds=5,
            risk="read_only",
            idempotency="safe",
            retry="none",
            confirmation="never",
        )
    return raw


def compile_listing(tmp_path, raw):
    source = tmp_path / "guide.yaml"
    source.write_text(yaml.safe_dump(raw))
    return compile_workflow(load_workflow(source))


def test_page_choices_pin_schema_and_reject_before_browser(tmp_path):
    raw = listing()
    item = compile_listing(tmp_path, raw)
    assert item.input_schema["properties"]["topic"]["enum"] == ["Trees", "Birds"]
    raw["inputs"]["topic"]["page_choices"].append("Seeds")
    assert compile_listing(tmp_path, raw).loaded.manifest_digest != item.loaded.manifest_digest
    with patch.object(PlaywrightReplayEngine, "_run") as browser:
        with pytest.raises(WorkflowExecutionError):
            asyncio.run(replay_workflow(item.loaded, ["topic=Seeds"], tmp_path))
        browser.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"page_choices": None},
        {"page_choices": []},
        {"page_choices": ["Trees", "Trees"]},
        {"page_choices": ["../secret"]},
        {"page_choices": ["A?x=2"]},
        {"type": "boolean"},
        {"required": False},
        {"sensitive": True},
    ],
)
def test_reject_unbounded_or_unsafe_input(tmp_path, change):
    raw = listing()
    raw["inputs"]["topic"].update(change)
    with pytest.raises(WorkflowValidationError):
        compile_listing(tmp_path, raw)


@pytest.mark.parametrize(
    "url",
    [
        "https://docs.example.org/guide",
        "https://{{topic}}.docs.example.org/guide",
        "https://docs.example.org/guide/{{topic}}#frag",
        "https://docs.example.org/guide/{{other}}",
        "http://docs.example.org/guide/{{topic}}",
        "https://sub.docs.example.org/guide/{{topic}}",
    ],
)
def test_choices_are_bound_to_one_reviewed_host(tmp_path, url):
    raw = listing()
    raw["steps"][0]["url"] = url
    with pytest.raises(WorkflowValidationError):
        compile_listing(tmp_path, raw)


def test_choices_never_enable_scripts(tmp_path):
    raw = listing()
    raw["permissions"]["static_only"] = False
    with pytest.raises(WorkflowValidationError):
        compile_listing(tmp_path, raw)
