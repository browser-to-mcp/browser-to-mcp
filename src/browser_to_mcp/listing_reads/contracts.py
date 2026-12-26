"""Immutable, shipped request contracts. Neither pages nor workflows define these."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Literal
from urllib.parse import urlsplit

from browser_to_mcp.models import MAX_LISTING_BATCHES, MAX_LISTING_ROWS


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate fields")
    return obj


def _finite(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def parse_json(data: bytes):
    return json.loads(
        data.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite
    )


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class Read:
    url: str
    resource: Literal["xhr", "fetch"]
    body: str | None = None

    @property
    def method(self):
        return "GET" if self.body is None else "POST"

    def matches(self, request):
        if (
            request.url != self.url
            or request.resource_type != self.resource
            or request.method != self.method
        ):
            return False
        data = request.post_data_buffer
        if self.body is None:
            return data is None
        mime = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if not data or len(data) > 16384 or mime != "application/json":
            return False
        try:
            return canonical(parse_json(data)) == self.body
        except (ValueError, RecursionError, OverflowError):
            return False


def graphql_read(url: str, operation: str, query: str, variables: dict) -> Read:
    """One reviewed query document and one exact set of typed variables per page."""
    if (
        not re.fullmatch(r"[_A-Za-z][_A-Za-z0-9]*", operation)
        or not re.match(rf"^query\s+{operation}\b", query)
        or re.search(r"\b(mutation|subscription)\b", query)
        or len(re.findall(r"\bquery\b", query)) != 1
    ):
        raise ValueError("Expected one named query")
    return Read(
        url,
        "fetch",
        canonical({"operationName": operation, "query": query, "variables": variables}),
    )


@dataclass(frozen=True)
class Profile:
    name: str
    page: str
    requests: tuple[Read, ...]
    records: tuple[str, ...]
    title: str
    batch_size: int
    title_selector: str
    scripts: tuple[tuple[str, str], ...] = ()
    total: str | None = None

    def __post_init__(self):
        if (
            not 1 <= len(self.requests) <= MAX_LISTING_BATCHES
            or not 1 <= self.batch_size <= MAX_LISTING_ROWS
        ):
            raise ValueError("Unbounded public listing")
        for url in (self.page, *(r.url for r in self.requests), *(s[0] for s in self.scripts)):
            parts = urlsplit(url)
            if (
                parts.fragment
                or parts.username is not None
                or not parts.hostname
                or not (
                    parts.scheme == "https"
                    or parts.scheme == "http"
                    and parts.hostname in {"127.0.0.1", "localhost"}
                )
            ):
                raise ValueError("Invalid public listing URL")

    @property
    def key(self) -> str:
        digest = sha256(canonical(asdict(self)).encode()).hexdigest()
        return f"{self.name}@{digest}"

    def summary(self) -> dict[str, str | list[str]]:
        resources = [f"GET script {urlsplit(url).hostname}" for url, _ in self.scripts]
        resources.extend(
            f"{r.method} {r.resource} {urlsplit(r.url).hostname}" for r in self.requests
        )
        return {"key": self.key, "resources": list(dict.fromkeys(resources))}

    def titles(self, data: bytes, offset: int) -> list[str]:
        result = parse_json(data)
        if not isinstance(result, dict) or result.get("errors") or result.get("error"):
            raise ValueError("Invalid search result")
        rows = result
        for key in self.records:
            rows = rows[key]
        if not isinstance(rows, list) or len(rows) > self.batch_size:
            raise ValueError("Invalid batch size")
        if self.total:
            total = result[self.total]
            if (
                type(total) is not int
                or total < offset
                or len(rows) != min(total - offset, self.batch_size)
            ):
                raise ValueError("Partial search result")
        titles = [row[self.title] for row in rows]
        if not all(isinstance(t, str) and t.strip() for t in titles):
            raise ValueError("Invalid listing title")
        return [" ".join(t.split()) for t in titles]
