"""Fixed, bounded open-component paths shared by the builder and replay."""

import re
from importlib.resources import files
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from browser_to_mcp.models import WorkflowStep

COMPONENT_MESSAGES = {
    "component_unavailable": (
        "A required component is missing, hidden or closed. Check each >>> host. "
        "The listing could not be verified."
    ),
    "component_ambiguous": "A >>> step matched multiple components. Choose one visible host.",
    "component_limit": "The component tree exceeds the read budget. Choose a smaller listing.",
}

_HELPERS = files(__package__).joinpath("shadow_dom.js").read_text("utf-8")
# Preserve literal >>> in existing quoted attribute values.
_QUOTED = re.compile(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*" """, re.X)
_NAME = r"[a-zA-Z_][\w-]*"
_ATTRIBUTE = rf"""\[{_NAME}(?:=(?:{_NAME}|"[\w .-]+"|'[\w .-]+'))?\]"""
_SIMPLE = re.compile(rf"(?:{_NAME})?(?:[.#]{_NAME}|{_ATTRIBUTE})*")


def component_path(selector: str | None) -> bool:
    return bool(selector and ">>>" in selector and ">>>" in _QUOTED.sub("", selector))


def validate_component_path(selector: str | None) -> None:
    if not selector or not component_path(selector):
        return
    parts = [part.strip() for part in selector.split(">>>")]
    if len(parts) > 9:
        raise ValueError("Component paths allow at most eight open roots.")
    for index, part in enumerate(parts):
        if index == 0 and part == ":scope":
            continue
        if not part or not _SIMPLE.fullmatch(part):
            raise ValueError("Use a simple fixed selector for each component hop.")


def uses_components(step: "WorkflowStep") -> bool:
    selectors = [
        step.selector,
        step.record.rows,
        step.record.empty_selector,
        *(field.selector for field in step.record.fields.values()),
        step.paging.control_scope if step.paging else None,
        step.paging.container_selector if step.paging else None,
        step.paging.next_selector if step.paging else None,
        step.paging.end_selector if step.paging else None,
    ]
    return any(map(component_path, selectors))


def with_components(script: str) -> str:
    """Scope all helpers and counters to this call. Selectors stay in argument data."""
    return f"(...args) => {{const composed = ({_HELPERS})(); return ({script})(...args);}}"


def snapshot_script() -> str:
    script = files("browser_to_mcp.builder").joinpath("snapshot.js").read_text("utf-8")
    return with_components(script)
