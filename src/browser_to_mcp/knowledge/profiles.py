"""Compile reviewed data into the existing immutable, content-addressed read contract."""

import re
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field

from browser_to_mcp.models import MAX_LISTING_BATCHES, MAX_LISTING_ROWS
from browser_to_mcp.observation.permissions import SENSITIVE

Key = Annotated[str, Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_-]{0,63}$")]
Url = Annotated[str, Field(max_length=4096)]


class Rule(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Script(Rule):
    url: Url
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Operation(Rule):
    kind: Literal["public_get", "documented_search", "graphql_query"]
    method: Literal["GET", "POST"]
    resource: Literal["fetch", "xhr"]
    url: Url
    pages: int = Field(default=1, ge=1, le=MAX_LISTING_BATCHES)
    body: dict | None = None

    def expand(self):
        from browser_to_mcp.listing_reads.contracts import Read, canonical, graphql_read

        if self.pages > 1 and (
            self.url.count("{page}") != 1
            or not re.search(r"(?:^|&)[\w-]+=\{page\}(?:&|$)", urlsplit(self.url).query)
        ):
            raise ValueError("Only a whole numeric page parameter can vary.")
        for index in range(1, self.pages + 1):
            url = self.url.replace("{page}", str(index)) if self.pages > 1 else self.url
            public_url(url)
            if self.kind == "public_get":
                if self.method != "GET" or self.body is not None:
                    raise ValueError("GET cannot send data.")
                yield Read(url, self.resource)
                continue
            if self.method != "POST" or not self.body or len(canonical(self.body)) > 16384:
                raise ValueError("Expected an exact documented JSON request.")
            check_values(self.body)
            if self.kind == "graphql_query":
                if (
                    self.resource != "fetch"
                    or set(self.body) != {"operationName", "query", "variables"}
                    or not isinstance(self.body["variables"], dict)
                ):
                    raise ValueError("Expected a single named query.")
                yield graphql_read(
                    url, self.body["operationName"], self.body["query"], self.body["variables"]
                )
            else:
                if (
                    self.body.keys() - {"action", "filters", "page", "limit"}
                    or not isinstance(self.body.get("filters", {}), dict)
                    or any(
                        type(self.body[k]) is not int or self.body[k] < 1
                        for k in ("page", "limit")
                        if k in self.body
                    )
                    or not isinstance(self.body.get("action"), str)
                    or not re.fullmatch(r"(?:get|list|search)(?:_[a-z0-9]+)*", self.body["action"])
                ):
                    raise ValueError("Unsupported search shape.")
                yield Read(url, self.resource, canonical(self.body))


class Mapping(Rule):
    records: list[Key] = Field(min_length=1, max_length=8)
    title: Key
    total: Key | None = None
    batch_size: int = Field(ge=1, le=MAX_LISTING_ROWS)
    title_selector: str = Field(pattern=r"^(?::scope|[.#]?[a-zA-Z_][\w-]{0,63})$")


class Definition(Rule):
    version: Literal[1]
    name: Key
    page: Url
    scripts: list[Script] = Field(max_length=8)
    requests: list[Operation] = Field(min_length=1, max_length=MAX_LISTING_BATCHES)
    response: Mapping

    def compile(self):
        from browser_to_mcp.listing_reads.contracts import Profile

        public_url(self.page)
        for script in self.scripts:
            public_url(script.url)
        if (
            len({s.url for s in self.scripts}) != len(self.scripts)
            or sum(r.pages for r in self.requests) > MAX_LISTING_BATCHES
        ):
            raise ValueError("Duplicate scripts or excessive pages.")
        return Profile(
            name=self.name,
            page=self.page,
            scripts=tuple((s.url, s.sha256) for s in self.scripts),
            requests=tuple(read for op in self.requests for read in op.expand()),
            records=tuple(self.response.records),
            **self.response.model_dump(exclude={"records"}),
        )


def public_url(url):
    from browser_to_mcp.http_lookup.policy import validate_endpoint

    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", host)
        or not parsed.path
        or not url.isascii()
        or any(c in url for c in "{}")
        or SENSITIVE.search(unquote(url))
    ):
        raise ValueError("Expected an exact public HTTPS URL.")
    validate_endpoint(url, [host])


def check_values(value):
    from browser_to_mcp.browser_policy import SECRET_NAME, SECRET_VALUE

    if isinstance(value, dict):
        for key, item in value.items():
            if SECRET_NAME.search(key) or key.lower() in {"cookie", "headers", "mutation"}:
                raise ValueError("Unsupported request field.")
            check_values(item)
    elif isinstance(value, list):
        for item in value:
            check_values(item)
    elif isinstance(value, str) and (SECRET_VALUE.search(value) or "{{" in value):
        raise ValueError("Expected fixed public values.")


def decode(data):
    from browser_to_mcp.listing_reads.contracts import parse_json

    raw = parse_json(data)
    if not isinstance(raw, dict) or type(raw.get("version")) is not int:
        raise ValueError("Missing profile version.")
    return Definition.model_validate(raw).compile()
