"""Dispatch the existing closed set of controls. Workflow values are always data."""

import asyncio
from collections.abc import Callable
from importlib.resources import files

from playwright.async_api import Page

from browser_to_mcp.models import StepAction, WorkflowStep
from browser_to_mcp.paging import PagingPermissionError

CONTROLS = {
    StepAction.SELECT,
    StepAction.FILL,
    StepAction.CLICK,
    StepAction.PRESS,
    StepAction.WAIT_FOR_TEXT,
}


async def interact(page: Page, step: WorkflowStep, render: Callable[[str], str]) -> None:
    timeout = step.timeout_seconds * 1000
    if step.search:
        value = render(step.value) if step.value else None
        if page.url != step.search.url or (
            step.action != StepAction.CLICK and value not in step.search.values
        ):
            raise PagingPermissionError(f"steps.{step.id}", "Search scope changed.")
        script = files("browser_to_mcp").joinpath("search_control.js").read_text("utf-8")
        async with asyncio.timeout(step.timeout_seconds):
            ok = await page.evaluate(
                script,
                {
                    "selector": step.selector,
                    "action": step.action,
                    "url": step.search.url,
                    "label": step.search.label,
                    "value": value,
                },
            )
        if ok is not True or page.url != step.search.url:
            raise PagingPermissionError(
                f"steps.{step.id}", "The reviewed search control is unavailable or unsafe."
            )
    elif step.action == StepAction.WAIT_FOR_TEXT:
        await page.get_by_text(render(step.text)).first.wait_for(state="visible", timeout=timeout)
    elif step.action == StepAction.PRESS:
        key = render(step.key)
        if step.selector is None:
            await asyncio.wait_for(page.keyboard.press(key), timeout=step.timeout_seconds)
        else:
            await page.locator(render(step.selector)).press(key, timeout=timeout)
    elif step.action == StepAction.FILL:
        await page.locator(render(step.selector)).fill(render(step.value), timeout=timeout)
    elif step.action == StepAction.CLICK:
        await page.locator(render(step.selector)).click(timeout=timeout)
    else:
        raise ValueError("Unsupported control.")
