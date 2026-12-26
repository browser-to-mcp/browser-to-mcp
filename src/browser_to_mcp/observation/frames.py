"""Bounded evidence about the embedding elements of a read-only listing."""

import re
from importlib.resources import files
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_FRAMES = 32
HOST = r"^[a-z0-9-]+(\.[a-z0-9-]+)*$"
EMBEDDINGS = files("browser_to_mcp.observation").joinpath("embeddings.js").read_text("utf-8")


class FrameNotice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    stage: Literal["inspection", "preview", "execution"]
    relationship: Literal[
        "hidden",
        "peripheral",
        "detached",
        "listing",
        "uncertain",
        "nested",
        "unsupported",
        "access_check",
        "limit",
    ]
    host: str | None = Field(default=None, pattern=HOST, max_length=253, exclude_if=lambda v: not v)
    action: Literal["skipped", "blocked"]


def note_frame(notices: list[FrameNotice], notice: FrameNotice):
    if notice in notices:
        return
    if len(notices) >= MAX_FRAMES:
        if notice.action == "skipped":
            return
        notices.pop()
    notices.append(notice)


class FrameBlocked(Exception):
    """Stop extraction before returning any data from an uncertain listing."""


class ListingFrames:
    def __init__(self, stage, deny):
        self.stage = stage
        self.deny = deny
        self.notices: list[FrameNotice] = []
        self.attached = 0
        self.active = set()

    def record(self, relationship, host=None):
        if not isinstance(host, str) or len(host) > 253 or not re.fullmatch(HOST, host):
            host = None
        optional = relationship in {"hidden", "peripheral", "detached"}
        note_frame(
            self.notices,
            FrameNotice(
                stage=self.stage,
                relationship=relationship,
                host=host,
                action="skipped" if optional else "blocked",
            ),
        )
        if not optional:
            self.deny("frame")

    def attach(self, frame):
        if frame.parent_frame != frame.page.main_frame:
            self.record("nested")
        elif self.attached >= MAX_FRAMES:
            self.record("limit")
        else:
            self.attached += 1
            self.active.add(frame)

    def detach(self, frame):
        if frame in self.active:
            self.active.remove(frame)
            self.record("detached")

    def check(self, observations):
        # Shadow trees and disappearing handles may prevent mapping an attachment
        # to a reviewed parent element. Never infer that such a frame is optional.
        if len(observations) < len(self.active):
            self.record("uncertain")
        for item in observations[:MAX_FRAMES]:
            self.record(item["relationship"], item.get("host"))
        if any(item.action == "blocked" for item in self.notices):
            raise FrameBlocked

    @staticmethod
    def guard_observation(script):
        return f"""(input, track) => ({{
            ...({script})(input, track),
            embeddings: ({EMBEDDINGS})(null, {MAX_FRAMES})
        }})"""

    @staticmethod
    def guard(script):
        # Wake the readiness wait on a refusal, even if the results area is missing.
        return f"""config => {{
            const frames = ({EMBEDDINGS})(config.area, {MAX_FRAMES});
            if (frames.some(f => !['hidden', 'peripheral'].includes(f.relationship)))
                return config.readyOnly ? true : {{frames}};
            const result = ({script})(config);
            return config.readyOnly ? result : {{...result, frames}};
        }}"""
