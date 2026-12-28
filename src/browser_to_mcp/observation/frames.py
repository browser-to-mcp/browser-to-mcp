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
    action: Literal["skipped", "blocked", "read"]
    coverage: Literal["pending", "prefix"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    trigger: (
        Literal[
            "blank",
            "navigation",
            "overlap",
            "changed",
            "order",
            "timeout",
            "budget",
            "denied",
            "rate_limited",
            "sign_in_required",
            "verification_required",
            "payment",
            "redirect",
            "content",
            "network",
            "missing",
            "identity",
            "unapproved",
        ]
        | None
    ) = Field(default=None, exclude_if=lambda v: v is None)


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


def _host(value):
    if isinstance(value, str) and len(value) <= 253 and re.fullmatch(HOST, value):
        return value
    return None


class ListingFrames:
    def __init__(self, stage, deny, rules=(), charge=None, check_access=None, stopped=None):
        self.allow_prefix = False
        self.static_prefix = False
        self.partial = False
        self.reader = None
        if rules:
            from .children import FrameReader

            self.reader = FrameReader(self, rules, charge, check_access, stopped)
        self.stage = stage
        self.deny = deny
        self.notices: list[FrameNotice] = []
        self.attached = 0
        self.active = set()

    def record(self, relationship, host=None, *, trigger=None, read=False):
        optional = relationship in {"hidden", "peripheral", "detached"}
        note_frame(
            self.notices,
            FrameNotice(
                stage=self.stage,
                relationship=relationship,
                host=_host(host),
                trigger=trigger,
                action="read" if read else "skipped" if optional else "blocked",
            ),
        )
        if not optional and not read:
            self.deny("frame")

    def truncated(self, host, trigger):
        self.partial = True
        note_frame(
            self.notices,
            FrameNotice(
                stage=self.stage,
                relationship="listing",
                host=_host(host),
                action="blocked",
                trigger=trigger,
                coverage="pending" if self.stage == "inspection" else "prefix",
            ),
        )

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

    def check(self, observations, *, child=False):
        # Shadow trees and disappearing handles may prevent mapping an attachment
        # to a reviewed parent element. Never infer that such a frame is optional.
        if not child and len(observations) < len(self.active):
            self.record("uncertain")
        pending = False
        for item in observations[:MAX_FRAMES]:
            if (
                (self.allow_prefix or self.static_prefix)
                and not self.reader
                and item["relationship"] == "trailing"
            ):
                self.truncated(item.get("host"), "unapproved")
                pending = True
            elif item["relationship"] != "approved":
                self.record(item["relationship"], item.get("host"), trigger=item.get("trigger"))
        if self.partial and not self.reader and not pending:
            self.record("uncertain", trigger="missing")
        if any(item.action == "blocked" and not item.coverage for item in self.notices):
            raise FrameBlocked

    @staticmethod
    def settling(items):
        return any(item.get("trigger") == "blank" for item in items)

    def guard_observation(self, script):
        return f"""(input, track) => {{
            const view = ({script})(input, track);
            let elements;
            if (view.evidence?.frames || {str(bool(self.active)).lower()}) {{
                try {{ elements = composed.frames(); }}
                catch {{ return {{...view, embeddings:[{{relationship:'limit'}}]}}; }}
            }}
            return {{...view, embeddings: ({EMBEDDINGS})(null, {MAX_FRAMES}, null, [],
                {str(self.allow_prefix).lower()}, elements, {str(self.static_prefix).lower()})}};
        }}"""

    def guard(self, script):
        # Wake the readiness wait on a refusal, even if the results area is missing.
        return f"""config => {{
            let frames, elements;
            const inspect = ({EMBEDDINGS});
            try {{
                if (config.components || {str(bool(self.active)).lower()})
                    elements = composed.frames();
                frames = inspect(config.area, {MAX_FRAMES}, config.rows, [],
                    {str(self.allow_prefix).lower()}, elements, {str(self.static_prefix).lower()});
            }} catch (error) {{
                if (error.message === 'component_limit')
                    return config.readyOnly ? true : {{error:'component_limit', frames:[]}};
                // Classify remaining frames conservatively while the host upgrades.
                frames = inspect(null, {MAX_FRAMES}, null, [], false, elements);
            }}
            if (frames.some(f => !['hidden', 'peripheral', 'trailing'].includes(f.relationship)))
                return config.readyOnly ? true : {{frames}};
            const result = ({script})(config);
            return config.readyOnly ? result : {{...result, frames}};
        }}"""
