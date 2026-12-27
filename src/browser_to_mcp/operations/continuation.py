"""Authenticated, short-lived positions. No page URL, row or cursor database."""

from __future__ import annotations

import base64
import hmac
import os
import re
import secrets
import struct
import time
from dataclasses import asdict, dataclass, field

from browser_to_mcp.loader import Publication, manifest_digest
from browser_to_mcp.models import Workflow
from browser_to_mcp.operations.collection import fingerprint

# One fresh process key by default. Operators can opt into cross-process CLI reuse.
_PROCESS_KEY = secrets.token_bytes(32)
_POSITION = struct.Struct(">QHI32s")  # expiry, batch, unique offset, prior observations
_TTL_SECONDS = 900


def _key() -> bytes:
    configured = os.getenv("BROWSER_TO_MCP_CURSOR_KEY")
    if configured is None:
        return _PROCESS_KEY
    if not re.fullmatch(r"[0-9a-fA-F]{64}", configured):
        raise ValueError("BROWSER_TO_MCP_CURSOR_KEY must be a 32-byte hex key.")
    return bytes.fromhex(configured)


@dataclass
class Continuation:
    """Replay the prefix under the original limits before returning any rows."""

    key: bytes = field(repr=False)
    batch: int = 0
    offset: int = 0
    expected: bytes = b""
    observed: bytes = b""

    @classmethod
    def start(cls, workflow: Workflow, inputs: dict[str, object], publication: Publication | None):
        scope = fingerprint(
            [
                "listing-v1",
                manifest_digest(workflow),
                asdict(publication) if publication else None,
                {k: v for k, v in inputs.items() if k != "cursor"},
            ]
        )
        state = cls(hmac.digest(_key(), scope, "sha256"))
        if "cursor" not in inputs:
            return state
        token = inputs["cursor"]
        if isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{104}", token):
            raw = base64.urlsafe_b64decode(token)
            data, signature = raw[:-32], raw[-32:]
            if hmac.compare_digest(signature, hmac.digest(state.key, data, "sha256")):
                expires, state.batch, state.offset, state.expected = _POSITION.unpack(data)
                if time.time() < expires:
                    return state
        raise ValueError("Invalid, expired or out-of-scope cursor. Start a fresh read.")

    def observe(self, number: int, rows: list, navigation: dict) -> bool:
        # Include unreturned and filtered rows, plus end and position evidence.
        self.observed = hmac.digest(
            self.key, self.observed + fingerprint([rows, navigation]), "sha256"
        )
        if number < self.batch:
            return not navigation["end"]
        return number != self.batch or hmac.compare_digest(self.expected, self.observed)

    def issue(self, number: int, returned: int) -> str:
        data = _POSITION.pack(
            int(time.time()) + _TTL_SECONDS, number, self.offset + returned, self.observed
        )
        return base64.urlsafe_b64encode(data + hmac.digest(self.key, data, "sha256")).decode(
            "ascii"
        )
