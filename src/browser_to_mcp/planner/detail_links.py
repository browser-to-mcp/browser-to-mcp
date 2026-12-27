"""Check linked titles in a single response without opening any detail links."""

import re
from collections import Counter, defaultdict
from urllib.parse import unquote, urlsplit

HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
WRITE = (
    r"\s*\.(?:(?:innerHTML|outerHTML|textContent|innerText)\s*\+?=(?!=)"
    r"|(?:replaceChildren|replaceWith|remove|insertAdjacentHTML|appendChild|append|prepend)\()"
)
REPLACEMENT = re.compile(r"(?:querySelector(?:All)?|getElementById)\(([^;()\n]{1,120})\)" + WRITE)
BODY_REPLACEMENT = re.compile(
    r"document\.body\s*\.(?:(?:innerHTML|outerHTML|textContent|innerText)\s*=(?!=)"
    r"|(?:replaceChildren|replaceWith|remove)\()"
)


class DetailLinks:
    """Corroborate server-rendered titles with the destinations printed beside them.

    Never follow these links. Keep all members of a column, including unmatched
    members, so one missing title cannot silently shorten the result.
    """

    def __init__(self, url):
        self.host = urlsplit(url).netloc
        self.groups = defaultdict(list)
        self.rows = {}
        self.sizes = Counter()
        self.context = set()
        self.scripted = set()
        self.targets = set()
        self.markers = set()
        self.seen = set()
        self.containers = {}
        self.selection = None

    def start(self, stack, tag, attrs, index):
        if tag in {"li", "article"}:
            group = tag, stack[-1][3] if stack else 0
            if tag == "li" and stack and stack[-1][0] in {"ul", "ol"}:
                parent, values, _, _ = stack[-1]
                classes = self._classes(values)
                if classes:
                    self.containers[group] = f"{parent}{classes} > li"
                elif len(stack) > 1:
                    outer = stack[-2][1].get("id") or ""
                    if re.fullmatch(r"[a-zA-Z][\w-]{0,63}", outer, re.ASCII):
                        self.containers[group] = f"#{outer} > {parent} > li"
        elif tag in HEADINGS:
            group = tag, attrs.get("class")
            self.context.add(index)
            if classes := self._classes(attrs):
                self.containers[group] = tag + classes
        else:
            return
        self.rows[index] = group
        self.sizes[group] += 1

    @staticmethod
    def _classes(attrs):
        # Page values are never interpreted as selectors.
        return "".join(
            "." + token
            for token in (attrs.get("class") or "").split()[:3]
            if re.fullmatch(r"[A-Za-z][a-zA-Z0-9_-]{0,63}", token)
        )

    def note_text(self, stack):
        # A menu with nothing but links is not a list of records.
        for tag, _, _, index in reversed(stack):
            if tag in {"a", "script"}:
                break
            if index in self.rows:
                self.context.add(index)
                break

    def note_script(self, stack, script):
        self.scripted.update(index for _, _, _, index in stack if index in self.rows)
        if BODY_REPLACEMENT.search(script):
            raise ValueError
        for match in REPLACEMENT.finditer(script):
            target = match[1].strip()
            attribute = re.fullmatch(r"""(['"])\[([\w-]+)=["'][\w-]+["']\]\1""", target)
            if attribute:
                self.targets.add("[" + attribute[2].casefold() + "]")
                continue
            # An unknown target needs the running page.
            if not re.fullmatch(r"""(['"])[.#\w -]+\1""", target):
                raise ValueError
            self.targets.update(re.findall(r"[\w-]+", target.casefold()))

    def _mark(self, tag, attrs):
        self.markers.add(tag)
        self.markers.update("[" + name + "]" for name in attrs)
        self.markers.add((attrs.get("id") or "").casefold())
        self.markers.update((attrs.get("class") or "").casefold().split())

    def add(self, stack, attrs, title):
        href = attrs.get("href")
        row = next((index for _, _, _, index in reversed(stack) if index in self.rows), None)
        if not row or not href or len(href) > 4096:
            return
        parsed = urlsplit(href)
        if parsed.netloc and parsed.netloc != self.host:
            return
        if parsed.scheme not in {"", "http", "https"} or not parsed.path.startswith("/"):
            return
        parts = parsed.path.strip("/").split("/")
        if parts[-1].isdecimal():
            parts.pop()
        if len(parts) < 2:
            return
        words = set(re.findall(r"[^\W_]{3,}", title.casefold()))
        slug = set(re.findall(r"[^\W_]{3,}", unquote(parts[-1]).casefold()))
        column = self.groups[self.rows[row], parts[-2]]
        matches = len(words & slug)
        column.append((row, parsed.path, title, matches))
        if matches:
            self._mark("a", attrs)
            for tag, values, _, index in reversed(stack):
                if index in self.seen:
                    break
                self.seen.add(index)
                self._mark(tag, values)

    def titles(self):
        if self.markers & self.targets:
            return None
        candidates = []
        for (group, segment), links in self.groups.items():
            rows = {row for row, _, _, _ in links}
            if len(links) < 3 or len(links) != self.sizes[group] or len(rows) != len(links):
                continue
            if (
                rows & self.scripted
                or not rows <= self.context
                or len({path for _, path, _, _ in links}) != len(links)
            ):
                continue
            scores = [matches for _, _, _, matches in links]
            if all(scores) and sum(score >= 2 for score in scores) >= 3:
                candidates.append((group, segment, [title for _, _, title, _ in links]))
        if len(candidates) != 1:
            return None
        group, segment, titles = candidates[0]
        rows = self.containers.get(group)
        if rows and re.fullmatch(r"[A-Za-z][a-zA-Z0-9_-]{0,63}", segment):
            self.selection = rows, f'a[href*="/{segment}/"]'
        return titles
