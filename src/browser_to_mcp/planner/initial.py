"""Check the already permitted response. Only Chromium can return actual rows."""

import hashlib
import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser

MAX_HTML = 2_097_152
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
SKIP = {"nav", "aside", "header", "footer", "form", "template", "noscript", "style"}
DYNAMIC = re.compile(
    r"\b(innerHTML|outerHTML|innerText|textContent|appendChild|insertAdjacentHTML|"
    r"replaceChildren|querySelector\w*|setTimeout|fetch|XMLHttpRequest|customElements)\b"
)


def fingerprint(titles):
    return hashlib.sha256(json.dumps(titles, ensure_ascii=True).encode()).hexdigest()


class _Document(HTMLParser):
    """Conservative hints only. A parse failure cannot grant access or supply an answer."""

    def __init__(self):
        super().__init__()
        self.stack = []
        self.skip = 0
        self.headings = []
        self.links = []
        self.metadata = None
        self.tags = 0

    def handle_starttag(self, tag, attributes):
        self.tags += 1
        attrs = dict(attributes)
        if (
            self.tags > 12000
            or len(self.stack) > 128
            or tag in {"iframe", "embed", "object"}
            or attrs.get("aria-busy") == "true"
            or attrs.get("role") == "feed"
            or attrs.get("type") == "password"
            or (attrs.get("http-equiv") or "").lower() == "refresh"
            or {"shadowrootmode", "aria-setsize", "data-sitekey"} & attrs.keys()
        ):
            raise ValueError
        if tag in VOID:
            return
        if not self.skip and (
            tag in SKIP or "hidden" in attrs or attrs.get("aria-hidden") == "true"
        ):
            self.skip = len(self.stack) + 1
        self.stack.append((tag, attrs, []))

    def handle_data(self, data):
        if self.stack and not self.skip:
            self.stack[-1][2].append(data)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1][0] != tag:
            return
        _, attrs, parts = self.stack.pop()
        if self.skip:
            if self.skip == len(self.stack) + 1:
                self.skip = 0
            return
        raw = "".join(parts)
        if tag == "script":
            if attrs.get("type") == "application/ld+json" and len(raw) <= 32768:
                data = json.loads(raw)
                if isinstance(data, dict) and data.get("@type") == "ItemList":
                    if self.metadata is not None or not isinstance(
                        data.get("itemListElement"), list
                    ):
                        raise ValueError
                    self.metadata = []
                    for i, entry in enumerate(data["itemListElement"], 1):
                        if not isinstance(entry, dict) or entry.get("position", i) != i:
                            raise ValueError
                        item = entry.get("item", entry)
                        if not isinstance(item, dict):
                            raise ValueError
                        self.metadata.append(item.get("title") or item.get("name"))
            elif DYNAMIC.search(raw):
                raise ValueError
            return
        if not self.stack:
            return
        parent, _, content = self.stack[-1]
        title = " ".join(raw.split())
        if tag in HEADINGS and parent in {"article", "li"}:
            self.headings.append(title)
        if tag == "a" and attrs.get("href") and parent in HEADINGS:
            self.links.append(title)
        if tag in {"a", "span", "strong", "em", "b"}:
            content.append(raw)


def initial_titles(html, count):
    document = _Document()
    try:
        document.feed(html)
        document.close()
    except (ValueError, RecursionError, AssertionError, OverflowError):
        return None
    if document.skip or document.stack:
        return None
    if document.metadata is not None:
        if document.headings != document.metadata:
            return None
        titles = document.headings
    else:
        titles = document.links
        if len(titles) < 3 or (document.headings and titles != document.headings):
            return None
    if (
        not 2 <= len(titles) <= 500
        or len(set(titles)) < max(count, 2)
        or any(
            not t or len(t) >= 512 or re.match(r"(loading|placeholder)\b", t, re.I) for t in titles
        )
    ):
        return None
    return titles


@dataclass
class InitialList:
    url: str
    count: int
    expected: str | None
    observed: str | None = None

    @classmethod
    def for_job(cls, job, task):
        request = job.get("retrieval")
        if (
            not request
            or not job.get("temporary")
            or request["static_only"]
            or task.read_profile
            or task.resource_hosts
            or task.frame_reads
            or task.max_pages != 1
            or task.paging_mode
            or task.allow_empty
            or set(task.fields) != {"title"}
            or task.fields["title"].type != "string"
            or task.fields["title"].link_path_prefix
            or (job["phase"] != "generate" and not job.get("initial_list"))
        ):
            return None
        return cls(task.start_url, request["count"] or 0, job.get("initial_list"))

    async def inspect(self, response):
        if (
            response.url != self.url
            or response.status != 200
            or response.headers.get("content-type", "").split(";")[0].strip().lower() != "text/html"
        ):
            return
        size = response.headers.get("content-length", "")
        if size.isdecimal() and (len(size) > 10 or int(size) > MAX_HTML):
            return
        data = await response.body()
        if len(data) > MAX_HTML or b"<script" not in data.lower():
            return
        try:
            html = data.decode("utf-8")
        except UnicodeDecodeError:
            return
        if titles := initial_titles(html, self.count):
            self.observed = fingerprint(titles)

    def matches(self, rows):
        return all(isinstance(row.get("title"), str) for row in rows) and (
            self.observed == fingerprint([" ".join(row["title"].split()) for row in rows])
        )
