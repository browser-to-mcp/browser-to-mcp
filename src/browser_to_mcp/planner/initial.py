"""Check the already permitted response. Only Chromium can return actual rows."""

import hashlib
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from browser_to_mcp.models import MAX_LISTING_ROWS
from browser_to_mcp.planner.detail_links import HEADINGS, DetailLinks

MAX_HTML = 2_097_152
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
SKIP = {"nav", "aside", "header", "footer", "form", "template", "noscript", "style"}
# Other executable scripts require stronger evidence from the detail links.
DETACHED_WORKER = re.compile(r"""new\s+Worker\s*\(\s*(['"])[^'"\\\r\n]+\1\s*\)\s*;?""")

# A browser can expose a stylesheet object even after CSP or integrity checks
# blocked it. Observe actual load events without inspecting cross-origin rules.
WATCH_STYLES = """(() => {
    const loaded = new WeakSet();
    let failedImport = false;
    document.addEventListener('load', event => {
        if (event.isTrusted && event.target instanceof HTMLLinkElement)
            loaded.add(event.target);
    }, true);
    document.addEventListener('error', event => {
        if (event.isTrusted && event.target instanceof HTMLStyleElement)
            failedImport = true;
    }, true);
    Object.defineProperty(window, '__btmStylesReady', {value: () => {
        if (failedImport) return false;
        for (const link of document.querySelectorAll('link[rel~="stylesheet" i]')) {
            if (link.disabled || (link.media && !matchMedia(link.media).matches)) continue;
            if (!link.sheet || !loaded.has(link)) return false;
        }
        return true;
    }});
})()"""


def fingerprint(titles):
    return hashlib.sha256(json.dumps(titles, ensure_ascii=True).encode()).hexdigest()


class _Document(HTMLParser):
    """Conservative hints only. A parse failure cannot grant access or supply an answer."""

    def __init__(self, url):
        super().__init__()
        self.details = DetailLinks(url)
        self.application = False
        self.stack = []
        self.skip = 0
        self.headings = []
        self.links = []
        self.metadata = None
        self.tags = 0
        self.cards = 0

    def handle_starttag(self, tag, attributes):
        self.tags += 1
        attrs = dict(attributes)
        if (
            self.tags > 12000
            or len(self.stack) > 128
            or (
                tag in {"iframe", "embed", "object"}
                and not any(parent == "noscript" for parent, _, _, _ in self.stack)
            )
            or (attrs.get("aria-busy") or "").lower() == "true"
            or attrs.get("role") == "feed"
            or (attrs.get("type") or "").lower() == "password"
            or (attrs.get("http-equiv") or "").lower() == "refresh"
            or {"shadowrootmode", "aria-setsize", "data-sitekey"} & attrs.keys()
        ):
            raise ValueError
        if tag == "script" and "src" in attrs:
            self.application = True
            self.details.note_script(self.stack, "")
        for key, value in attrs.items():
            if key.startswith("on"):
                self.application = True
                self.details.note_script(self.stack, value or "")
        if tag in VOID:
            return
        if (
            self.stack
            and self.stack[-1][0] == "p"
            and tag in {"div", "ul", "ol", "section", "footer", "p", "article", "form"}
        ):
            self.handle_endtag("p")
        if not self.skip and (
            tag in SKIP or "hidden" in attrs or attrs.get("aria-hidden") == "true"
        ):
            self.skip = len(self.stack) + 1
        if not self.skip and tag in {"li", "article"}:
            self.cards += 1
        if not self.skip:
            self.details.start(self.stack, tag, attrs, self.tags)
        self.stack.append((tag, attrs, [], self.tags))

    def handle_data(self, data):
        if self.stack and (not self.skip or self.stack[-1][0] == "script"):
            self.stack[-1][2].append(data)
            if not self.skip and data.strip():
                self.details.note_text(self.stack)

    def handle_endtag(self, tag):
        if (
            self.stack
            and self.stack[-1][0] == "p"
            and tag in {"div", "section", "body", "li", "main", "article", "footer"}
        ):
            self.handle_endtag("p")
        # Unclosed formatting inside a skipped menu must not swallow the listing.
        if self.skip and self.stack[self.skip - 1][0] == tag:
            if not any(node[0] == tag for node in self.stack[self.skip :]):
                del self.stack[self.skip :]
        if not self.stack or self.stack[-1][0] != tag:
            return
        _, attrs, parts, _ = self.stack.pop()
        if self.skip:
            if tag == "script":
                self.application = True
                self.details.note_script(self.stack, "".join(parts))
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
            elif (
                attrs.get("type") != "application/json"
                and raw.strip()
                and not DETACHED_WORKER.fullmatch(raw.strip())
            ):
                self.application = True
                self.details.note_script(self.stack, raw)
            return
        if not self.stack:
            return
        parent, _, content, _ = self.stack[-1]
        title = " ".join(raw.split())
        if tag == "a":
            self.details.add(self.stack, attrs, title)
        if tag in HEADINGS and parent in {"article", "li"}:
            self.headings.append(title)
        if tag == "a" and attrs.get("href") and parent in HEADINGS:
            self.links.append(title)
        if tag in HEADINGS and parent == "a" and self.stack[-1][1].get("href"):
            self.links.append(title)
        if tag in {"a", "span", "strong", "em", "b"}:
            content.append(raw)


def initial_titles(html, count, url="", *, initial=None):
    document = _Document(url)
    try:
        document.feed(html)
        document.close()
    except (ValueError, RecursionError, AssertionError, OverflowError):
        return None
    if document.skip or document.stack:
        return None
    if document.application:
        titles = document.details.titles()
        if not titles or (document.metadata is not None and titles != document.metadata):
            return None
    elif document.metadata is not None:
        if document.headings != document.metadata:
            return None
        titles = document.headings
    else:
        titles = document.links
        if len(titles) < 3 or (document.headings and titles != document.headings):
            return None
    if (
        not 2 <= len(titles) <= MAX_LISTING_ROWS
        or (not document.application and document.cards and len(titles) != document.cards)
        or len(set(titles)) < max(count, 2)
        or any(
            not t or len(t) >= 512 or re.match(r"(loading|placeholder)\b", t, re.I) for t in titles
        )
    ):
        return None
    if initial:
        initial.selection = document.details.selection
    return titles


@dataclass
class InitialList:
    url: str
    count: int
    expected: str | None
    max_items: int
    observed: str | None = None
    selection: tuple[str, str] | None = None
    _titles: list[str] = field(default_factory=list, repr=False)
    _hidden: list[int] | None = None

    @staticmethod
    def eligible(job, task):
        request = job.get("retrieval")
        return not (
            not request
            or not job.get("temporary")
            or request["static_only"]
            or task.read_profile
            or any(rule.resource_type != "stylesheet" for rule in task.resource_hosts)
            or task.frame_reads
            or task.shape != "array"
            or task.inputs
            or task.inventory
            or task.max_pages != 1
            or task.paging_mode
            or task.allow_empty
            or set(task.fields) != {"title"}
            or task.fields["title"].type != "string"
            or task.fields["title"].link_path_prefix
        )

    @classmethod
    def for_job(cls, job, task):
        if not cls.eligible(job, task):
            return None
        if job["phase"] != "generate" and not job.get("initial_list"):
            return None
        request = job["retrieval"]
        return cls(task.start_url, request["count"] or 0, job.get("initial_list"), task.max_items)

    async def inspect(self, response):
        if (
            response.url != self.url
            or response.status != 200
            or "stylesheet" in response.headers.get("link", "").lower()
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
        titles = initial_titles(html, self.count, self.url, initial=self)
        if titles and len(titles) <= self.max_items:
            self.observed = fingerprint(titles)
            self._titles = titles

    async def styles_ready(self, page):
        await page.wait_for_load_state("load")
        return await page.evaluate("() => window.__btmStylesReady()")

    async def visible_group(self, page):
        """An unrelated empty list can signal pending on a populated page."""
        if not self.observed or not self.selection:
            return False
        titles = await page.evaluate(
            """([rows, cell, size]) => {
                const items = document.querySelectorAll(rows);
                if (items.length !== size) return [];
                const result = [];
                for (const row of items) {
                    const links = row.querySelectorAll(cell);
                    if (links.length !== 1 || !links[0].checkVisibility(
                        {opacityProperty: true, visibilityProperty: true})) return [];
                    result.push(links[0].innerText.slice(0, 1024));
                }
                return result;
            }""",
            [*self.selection, len(self._titles)],
        )
        return [" ".join(title.split()) for title in titles] == self._titles

    def matches(self, rows, hidden):
        # Only the engine's exact selector can account for hidden positions.
        # The same rows must be visible at preview and at execution.
        if self._hidden is not None and hidden != self._hidden:
            return False
        self._hidden = hidden
        excluded = set(hidden)
        expected = [title for i, title in enumerate(self._titles) if i not in excluded]
        return (
            bool(rows)
            and all(isinstance(row.get("title"), str) for row in rows)
            and (expected == [" ".join(row["title"].split()) for row in rows])
        )
