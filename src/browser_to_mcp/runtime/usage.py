"""Count provider requests made by one replay, including failed attempts."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from pydantic import BaseModel, ConfigDict, Field


class ReplayUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_browser_launches: int = Field(ge=0)
    hosted_browser_requests: int = Field(ge=0)
    model_requests: int = Field(ge=0)


_active: ContextVar[ReplayUsage | None] = ContextVar("replay_usage", default=None)


@contextmanager
def measure_usage() -> Iterator[ReplayUsage]:
    # Child tasks share this run's counters. Concurrent MCP calls start their own.
    usage = ReplayUsage(local_browser_launches=0, hosted_browser_requests=0, model_requests=0)
    token = _active.set(usage)
    try:
        yield usage
    finally:
        _active.reset(token)


def count_browser_request(*, local: bool) -> None:
    if (usage := _active.get()) is not None:
        if local:
            usage.local_browser_launches += 1
        else:
            usage.hosted_browser_requests += 1


def count_model_request() -> None:
    if (usage := _active.get()) is not None:
        usage.model_requests += 1
