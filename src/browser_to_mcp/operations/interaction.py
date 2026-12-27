"""Dispatch the existing closed set of controls. Workflow values are always data."""

import asyncio
from collections.abc import Callable

from playwright.async_api import Page

from browser_to_mcp.models import StepAction, WorkflowStep

CONTROLS = {StepAction.FILL, StepAction.CLICK, StepAction.PRESS, StepAction.WAIT_FOR_TEXT}


async def interact(page: Page, step: WorkflowStep, render: Callable[[str], str]) -> None:
    timeout = step.timeout_seconds * 1000
    if step.action == StepAction.WAIT_FOR_TEXT:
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
