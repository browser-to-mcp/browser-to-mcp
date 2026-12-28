"""One local browser boundary for recording, preview, and workflow execution."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from importlib.resources import files
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from playwright.async_api import Browser, BrowserContext, Frame, Page, Response
from playwright.async_api import Error as PlaywrightError

from browser_to_mcp.access.detection import RESTRICTED, Event, Navigation, safe_host
from browser_to_mcp.access.diagnostics import Diagnostic
from browser_to_mcp.access.transport import fetch_public
from browser_to_mcp.listing_reads.native import NativeListing, eligible
from browser_to_mcp.observation.frames import MAX_FRAMES, ListingFrames
from browser_to_mcp.planner.initial import WATCH_STYLES, InitialList
from browser_to_mcp.resources import (
    BlockedResource,
    ResourceHost,
    listing_resource,
    note_block,
    public_name,
)

SECRET_NAME = re.compile(
    r"password|passwd|token|secret|credential|authorization|session|api.?key|^code$|^key$",
    re.IGNORECASE,
)
SECRET_VALUE = re.compile(r"(?:eyJ[\w-]{8,}\.[\w-]+\.[\w-]+|\bBearer\s+\S+)", re.IGNORECASE)
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MESSAGES = {
    "http_error": (
        "The page returned an unsuccessful response. Results are unverified. "
        "Check the public URL and access."
    ),
    "listing_operation": "An unreviewed listing operation was blocked. Results are unverified.",
    "listing_response": "The script or data changed. Listing completeness is unverified.",
    "page_check_timeout": "The page access check timed out. No results were released.",
    "page_check_failed": "The page access check could not finish. No results were released.",
    "restricted_page": "The page showed a restriction or refresh. No results were released.",
    "listing_styles": "A stylesheet could not load. Listing visibility is unverified.",
    "blocked_navigation": "Navigation outside the declared HTTP(S) hosts was blocked.",
    "blocked_request": "A request outside the declared HTTP(S) hosts was blocked.",
    "unsafe_url": "A URL with credentials or sensitive parameters was refused.",
    "write_request": "The request method is not allowed by the read-only browser policy.",
    "redirect": "HTTP redirects are unsupported. Review and use the final URL directly.",
    "duplicate_tab": "An additional tab was blocked. Only the original tab is supported.",
    "frame": (
        "Embedded content was blocked. Results and ordering are unverified. "
        "Use a public page that lists the records in its main document."
    ),
    "file_transfer": "An undeclared download or file chooser was blocked.",
    "permission_request": "A browser capability was refused. No permission was granted.",
    "dialog": "A browser dialog was dismissed; dialog interactions are unsupported.",
    "websocket": "A WebSocket connection was blocked.",
    "service_worker": "Service workers are blocked.",
    "worker": "Background workers are unsupported and were blocked.",
    "socket": "Direct browser transports are unsupported and were blocked.",
    "network_error": "A browser request could not complete. Raw network details were omitted.",
    "request_limit": "The browser request limit was reached.",
}


def is_allowed_url(url: str, domains: list[str]) -> bool:
    """HTTP(S) host matching; preserve the contract's explicit subdomain semantics."""
    try:
        parsed = urlsplit(url)
        parsed.port
        host = (parsed.hostname or "").lower().rstrip(".")
        return (
            parsed.scheme in {"http", "https"}
            and bool(host)
            and any(host == domain or host.endswith(f".{domain}") for domain in domains)
        )
    except ValueError:
        return False


def safe_url(url: str) -> bool:
    """Heuristic secret rejection without returning or logging the URL."""
    try:
        parsed = urlsplit(url)
        parsed.port
        return (
            parsed.scheme in {"http", "https"}
            and parsed.hostname is not None
            and parsed.username is None
            and parsed.password is None
            and not any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url)
            and "\\" not in url
            and "{{" not in url
            and not SECRET_VALUE.search(url)
            and not any(SECRET_NAME.search(key) for key, _ in parse_qsl(parsed.query))
            and not SECRET_NAME.search(parsed.fragment)
        )
    except ValueError:
        return False


def denied_listing_request(
    url: str,
    kind: str,
    method: str,
    *,
    host: str,
    headers: Mapping[str, str],
    has_body: bool = False,
    static: bool = False,
) -> (
    Literal[
        "optional",
        "blocked_dependency",
        "blocked_method",
        "blocked_preflight",
        "blocked_authorization_preflight",
    ]
    | None
):
    """Classify an already denied request. Never grant access or inspect a POST body.

    None means the caller's normal refusal applies. Only independently validated rows
    may survive a missing dependency or a locally refused background POST.
    """
    fields = {key.lower(): value for key, value in headers.items()}
    if fields.keys() & {"authorization", "cookie", "proxy-authorization"}:
        return None
    kind = kind.lower()
    get = method == "GET" and not has_body
    if get and (
        kind in {"image", "font", "media"}
        or (static and kind in {"script", "stylesheet", "other", "manifest"})
    ):
        return "optional"
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if get and kind == "other" and parsed.path == "/favicon.ico":
        return "optional"
    if (
        static
        or parsed.scheme != "https"
        or parsed.netloc == host
        or not public_name(parsed.netloc)
    ):
        return None
    if get and kind == "stylesheet":
        # A font definition is not a general row-visibility stylesheet.
        if parsed.netloc == "fonts.googleapis.com" and parsed.path in {"/css", "/css2"}:
            return "optional"
    if get and kind == "script":
        if parsed.netloc == "static.cloudflareinsights.com" and re.fullmatch(
            r"/beacon\.min\.js(?:/v[a-zA-Z0-9]+)?", parsed.path
        ):
            return "optional"
        if parsed.netloc == "www.google-analytics.com" and parsed.path == "/analytics.js":
            return "optional"
    if get and kind in {"script", "fetch", "xhr"} and safe_url(url):
        return "blocked_dependency"
    if kind in {"fetch", "xhr"} and safe_url(url):
        if method == "POST":
            return "blocked_method"
        if (
            method == "OPTIONS"
            and not has_body
            and fields.get("origin") == f"https://{host}"
            and fields.get("access-control-request-method") in {"GET", "POST"}
        ):
            # A requested header name is neither a credential nor proof of a login wall.
            names = fields.get("access-control-request-headers", "").lower().split(",")
            if fields["access-control-request-method"] == "GET" and any(
                name.strip() == "authorization" for name in names
            ):
                return "blocked_authorization_preflight"
            return "blocked_preflight"
    return None


@dataclass(frozen=True, slots=True)
class BrowserViolation:
    code: str

    @property
    def message(self) -> str:
        return f"{self.code}: {MESSAGES[self.code]}"


def request_violation(
    url: str, method: str, domains: list[str], *, navigation: bool = False
) -> BrowserViolation | None:
    """Pure decision used before a request is sent. Never retain request data."""
    if not is_allowed_url(url, domains):
        return BrowserViolation("blocked_navigation" if navigation else "blocked_request")
    if not safe_url(url):
        return BrowserViolation("unsafe_url")
    if method not in READ_METHODS:
        return BrowserViolation("write_request")
    return None


class BrowserBoundary:
    """Own policy hooks for exactly one original page in one fresh local context.

    A violation latches for the lifetime of the context, blocks later traffic,
    and makes the recording incomplete or the workflow fail. No request URLs,
    headers, bodies, dialog text, or page contents enter the diagnostic state.
    """

    def __init__(
        self,
        domains: list[str],
        notify: Callable[[str], None] | None = None,
        *,
        evaluation_page: tuple[str, str] | None = None,
        evaluation_feed: bytes | None = None,
        document_only: bool = False,
        static_prefix: bool = False,
        initial_list: InitialList | None = None,
        listing: bool = False,
        frame_stage: str | None = None,
        access_stage: str | None = None,
        reads=None,
        feed_only: bool = False,
        frame_reads=(),
        charge_frame=None,
        requests_left: int | None = None,
        resource_hosts: tuple[ResourceHost, ...] = (),
    ):
        self.domains = list(domains)
        self.requests_left = requests_left
        self._evaluation_page = evaluation_page
        if evaluation_feed is not None and (
            evaluation_page is None or not feed_only or not reads or document_only
        ):
            raise ValueError("Feed fixtures require an offline feed-only listing.")
        self.evaluation_feed = evaluation_feed
        self._document_only = document_only
        self.initial_list = initial_list
        self.reads = (
            reads
            if not document_only and (evaluation_page is None or evaluation_feed is not None)
            else None
        )
        self.feed_only = feed_only
        self.native_listing = (
            NativeListing(self)
            if feed_only and evaluation_page is None and self.reads and eligible(self.reads.profile)
            else None
        )
        self._listing = listing and not document_only and evaluation_page is None
        static_prefix = static_prefix and document_only and not frame_reads
        self.frames = (
            ListingFrames(
                frame_stage,
                self.deny,
                frame_reads,
                charge_frame,
                self.check_access,
                lambda: self.failure or self.access_stop or self.closing,
            )
            if frame_stage and (not document_only or static_prefix) and evaluation_page is None
            else None
        )
        if self.frames:
            self.frames.static_prefix = static_prefix
        self.access_stage = access_stage or frame_stage
        self.access = Navigation()
        self._document_request_id = None
        self._resource_hosts = frozenset(resource_hosts)
        self.observed_resource_types: set[str] = set()
        self.blocked_resources: list[BlockedResource] = []
        self.incomplete_reason: str | None = None
        self._blocked_frames: set[Frame] = set()
        self.failure: BrowserViolation | None = None
        self.page: Page | None = None
        self.download_active = False
        self._has_document = False
        self._notify = notify or (lambda _: None)
        self.closing = False
        self._pinned_url: str | None = None
        self._pending = False

    @property
    def document_only(self) -> bool:
        """An adaptive first-page read can still load stylesheets."""
        return self._document_only and self.initial_list is None

    @property
    def access_stop(self) -> bool:
        return self.access.verification or self.access.login

    async def check_access(self):
        if self.access_stage and self.page and not self.closing and not self.page.is_closed():
            await self.access.inspect(self.page)

    def diagnostic(self) -> Diagnostic:
        policy = self.failure.code if self.failure else None
        return Diagnostic(self.access, self.access_stage or "execution", policy)

    def expect_document(self, url: str) -> None:
        """Grant exactly one navigation to a reviewed listing or inventory destination."""
        self._pinned_url = url
        self._pending = True

    def enable_static_listing(self, url: str) -> None:
        """Eligible disposable HTML jobs dispatch one native main-frame GET."""
        from browser_to_mcp.knowledge.profiles import public_url

        if (
            not self._document_only
            or not self.frames
            or not self.frames.static_prefix
            or self.initial_list
            or self.reads
            or self._evaluation_page
            or self._resource_hosts
            or self._pinned_url != url
            or self.domains != [urlsplit(url).netloc]
            or request_violation(url, "GET", self.domains, navigation=True)
        ):
            return
        try:
            public_url(url)
        except ValueError:
            return
        self.native_listing = NativeListing(self, document=url)

    def deny(self, code: str) -> None:
        if self.closing or code not in MESSAGES:
            return
        if self.failure is None:
            self.access.events.append(Event("policy_" + code))
            self.failure = BrowserViolation(code)
            self._notify(code)

    async def create_context(
        self, browser: Browser, *, environment: str = "local"
    ) -> BrowserContext:
        # This is not an SSRF boundary for hosted workers. There is no hosted mode.
        if environment != "local":
            raise ValueError("Only local execution is supported; hosted execution is unavailable.")
        options = {}
        if self._evaluation_page is not None:
            options = {"java_script_enabled": False, "offline": True}
        elif self._document_only or self.feed_only:
            options = {"java_script_enabled": False}
        context = await browser.new_context(
            accept_downloads=False,
            service_workers="block",
            permissions=[],
            **options,
        )
        try:
            # A native listing installs its own stricter request + response gate
            # before navigation. Never install two competing Fetch interceptors.
            if self.native_listing is None:
                await context.route("**/*", self._route)
            await context.route_web_socket("**/*", self._socket)
            await context.expose_binding("__btmPolicy", self._capability)
            if self.initial_list:
                await context.add_init_script(script=WATCH_STYLES)
            if self.frames:
                package = files("browser_to_mcp.observation")
                isolate = package.joinpath("isolate.js").read_text("utf-8")
                await context.add_init_script(script=f"({isolate})({MAX_FRAMES})")
            await context.add_init_script(
                script=files("browser_to_mcp").joinpath("browser_policy.js").read_text("utf-8")
            )
            context.on("page", self._new_page)
            return context
        except BaseException:
            await context.close()
            raise

    def _capability(self, source: dict, code: object) -> None:
        if self.frames and code == "frame":
            self.frames.record("unsupported")
        elif (
            code == "worker"
            and self._listing
            and self.frames
            and not self.reads
            and self.access.status == 200
            and self.page
            and source.get("frame") == self.page.main_frame
        ):
            # The constructor threw before creating a worker. CSP also blocks its
            # script. Never apply this exception to a running worker or a service worker.
            self.incomplete_reason = self.incomplete_reason or "blocked_worker"
        elif isinstance(code, str):
            self.deny(code)

    async def _new_page(self, page: Page) -> None:
        if self.page is None:
            self.page = page
            page.on("frameattached", self._frame_attached)
            page.on("framenavigated", self._navigation)
            if self.access_stage:
                page.on("response", self._listing_response)
            if self.frames:
                page.on("framedetached", self.frames.detach)
            page.on("download", self._download)
            page.on("filechooser", lambda _: self.deny("file_transfer"))
            page.on("dialog", self._dialog)
        else:
            self.deny("duplicate_tab")
            # Context request routing also refuses the initial popup request.
            with suppress(PlaywrightError):
                await page.close()

    def close(self) -> None:
        self.closing = True
        self._document_request_id = None
        if self.page and self.access_stage:
            self.page.remove_listener("response", self._listing_response)
        if self.page and self.frames:
            self.page.remove_listener("frameattached", self._frame_attached)
            self.page.remove_listener("framenavigated", self._navigation)
            self.page.remove_listener("framedetached", self.frames.detach)
            self.frames.active.clear()

    def _listing_response(self, response: Response) -> None:
        if self.closing or response.status not in RESTRICTED:
            return
        if (
            self._document_request_id is not None
            and id(response.request) != self._document_request_id
        ):
            return
        if response.request.is_navigation_request() and response.frame == self.page.main_frame:
            self._main_response(self.access, response.status)

    def _main_response(self, navigation: Navigation, status: int):
        if self.closing or navigation is not self.access:
            return
        navigation.document(status)
        if status in RESTRICTED:
            self.deny("http_error")

    def _frame_attached(self, frame: Frame) -> None:
        self.access.events.append(Event("child"))
        if self.frames:
            self.frames.attach(frame)
            return
        # Only document-only reads have both scripts disabled and a response
        # policy that prevents child documents from loading. Routing still
        # rejects every actual frame request, including on an allowed host.
        if (
            self._document_only
            and self._evaluation_page is None
            and self._pinned_url
            and self.page is not None
            and frame.parent_frame == self.page.main_frame
            and len(self._blocked_frames) < 16
        ):
            self._blocked_frames.add(frame)
        else:
            self.deny("frame")

    async def check_blocked_frames(self) -> None:
        """Inspect only the embedding element, never the child document."""
        if not self._blocked_frames or self.failure or self.page is None:
            return
        # The CSP error document commits after DOMContentLoaded.
        await self.page.wait_for_load_state("load")
        for frame in tuple(self._blocked_frames):
            if frame.is_detached() or frame.url != "chrome-error://chromewebdata/":
                self.deny("frame")
                return
            try:
                element = await frame.frame_element()
                try:
                    hidden = await element.evaluate("""el => {
                        if (el.tagName !== 'IFRAME' || el.hasAttribute('srcdoc') ||
                            !el.getAttribute('src') || !/^https?:/i.test(el.src)) return false;
                        const style = getComputedStyle(el);
                        return style.display === 'none' || style.visibility === 'hidden' ||
                            style.opacity === '0' || (!el.clientWidth && !el.clientHeight);
                    }""")
                finally:
                    await element.dispose()
            except PlaywrightError:
                hidden = False
            if not hidden:
                self.deny("frame")
                return

    def _navigation(self, frame) -> None:
        if self.frames and self.page and frame != self.page.main_frame:
            # Inline HTML can commit without a network request. Only the parent
            # snapshot can prove a usable prefix, never the navigation event.
            if (
                self.frames.static_prefix
                and frame.url == "about:srcdoc"
                and frame in self.frames.active
            ):
                self.frames.partial = True
                return
            # Chromium can commit an inert blank before applying frame-src.
            # The embedding is checked again alongside the actual listing.
            if frame.url not in ("", "about:blank", "chrome-error://chromewebdata/"):
                self.frames.record("unsupported", trigger="navigation")
            return
        if self.page is not None and frame == self.page.main_frame:
            # The initial empty document is created before any workflow navigation.
            if frame.url == "about:blank" and not self._has_document:
                return
            self._has_document = True
            if self._pinned_url and frame.url != self._pinned_url:
                self.deny("blocked_navigation")
            violation = request_violation(frame.url, "GET", self.domains, navigation=True)
            if violation:
                self.deny(violation.code)

    def note_block(self, resource: ResourceHost, method: str) -> None:
        known = {"GET", "POST", "PUT", "PATCH", "DELETE"}
        item = BlockedResource(
            **resource.model_dump(), method=method if method in known else "other"
        )
        self.access.blocked(resource.resource_type)
        note_block(self.blocked_resources, item)

    async def _deny_resource(self, request, resource: ResourceHost, initial_style: bool) -> None:
        reason = None
        if resource not in self._resource_hosts and self.access.status == 200 and self.access.host:
            reason = denied_listing_request(
                request.url,
                request.resource_type,
                request.method,
                host=self.access.host,
                headers=await request.all_headers(),
                has_body=request.method != "POST" and request.post_data_buffer is not None,
            )
        if reason == "optional":
            return
        self.note_block(resource, request.method)
        if reason:
            if reason == "blocked_authorization_preflight":
                self.access.authorization_preflight = True
            self.incomplete_reason = self.incomplete_reason or reason
        elif request.method != "GET":
            self.deny("write_request")
        elif initial_style:
            self.deny("listing_styles")

    async def _route(self, route) -> None:
        response = None
        try:
            if self.failure or self.access_stop or self.closing:
                await route.abort()
                return
            if self.requests_left is not None:
                if not self.requests_left:
                    self.deny("request_limit")
                    return await route.abort()
                self.requests_left -= 1
            request = route.request
            # Child traffic never inherits the parent's domains or reviewed reads.
            try:
                frame = request.frame
            except PlaywrightError:
                self.deny("duplicate_tab")
                return await route.abort()
            if self.page is None or frame != self.page.main_frame:
                if self.page is None or frame.page != self.page:
                    self.deny("duplicate_tab")
                elif self.frames:
                    # A blocked child navigation never leaves this context. Only
                    # tracked, direct embeds can be classified by their parent.
                    if (
                        not any(frame is f for f in self.frames.active)
                        or not request.is_navigation_request()
                    ):
                        self.frames.record("unsupported", trigger="navigation")
                else:
                    self.deny("frame")
                return await route.abort()
            violation = request_violation(
                request.url,
                request.method,
                self.domains,
                navigation=request.is_navigation_request(),
            )
            first_listing = (
                self.frames is not None
                and not self._document_only
                and not self._has_document
                and self._document_request_id is None
                and request.is_navigation_request()
                and request.method == "GET"
                and request.post_data_buffer is None
            )
            if self.access_stage and request.is_navigation_request():
                self._document_request_id = id(request)
                self.access = Navigation(None if violation else safe_host(request.url))
            navigation = self.access
            if violation and not self.reads and safe_url(request.url):
                navigation.refused_method(request.method, request.url)
            if self.reads and not request.is_navigation_request():
                if self.feed_only:
                    return await route.abort()
                if not safe_url(request.url):
                    self.deny("unsafe_url")
                    return await route.abort()
                await self.reads.handle(route, self)
                if self.failure and not self.closing:
                    # Stop any pending DOM wait. A rejected batch cannot add rows.
                    await self.check_access()
                    await self.page.close()
                return
            initial_style = (
                self.initial_list is not None
                and self.initial_list.observed is not None
                and request.resource_type == "stylesheet"
            )
            if (
                initial_style
                and not violation
                and urlsplit(request.url)[:2] != urlsplit(self.initial_list.url)[:2]
            ):
                # A navigation grant is not an extra stylesheet grant.
                violation = BrowserViolation("blocked_request")
            if (
                (self._listing or initial_style)
                and violation
                and violation.code == "blocked_request"
                and safe_url(request.url)
            ):
                resource = listing_resource(request.url, request.resource_type, self.page.url)
                if resource is not None:
                    if request.method != "GET" or resource not in self._resource_hosts:
                        await self._deny_resource(request, resource, initial_style)
                        return await route.abort()
                    # Only a matching subresource GET may proceed to the normal
                    # frame, redirect, download and response checks below.
                    violation = None
            if violation:
                self.deny(violation.code)
                await route.abort()
                return
            if self._pinned_url and request.is_navigation_request():
                if not self._pending or request.url != self._pinned_url:
                    self.deny("blocked_navigation")
                    await route.abort()
                    return
                self._pending = False
            if self._evaluation_page is not None:
                url, markup = self._evaluation_page
                if (
                    request.url != url
                    or request.method != "GET"
                    or not request.is_navigation_request()
                ):
                    self.deny("blocked_request")
                    await route.abort()
                else:
                    if self.evaluation_feed is not None:
                        self._main_response(navigation, 200)
                    await route.fulfill(
                        status=200, content_type="text/html; charset=utf-8", body=markup
                    )
                return
            # Explicit HTML-only reads still fetch exactly one document.
            if self._document_only and (
                not self._pinned_url
                or not (request.is_navigation_request() or initial_style)
                or request.method != "GET"
            ):
                self.deny("blocked_request")
                await route.abort()
                return
            # Inventory reads text and links. Avoid downloading every catalog image.
            # Check methods, origins, frames and fixture restrictions before skipping assets.
            if self._pinned_url and request.resource_type in {"image", "media"}:
                await route.abort()
                return

            # continue_ follows redirect chains without rerouting their later hops.
            # Fetch one response only; never release a redirect to the browser.
            async def send(timeout):
                return await route.fetch(max_redirects=0, max_retries=0, timeout=timeout)

            if first_listing and not {
                "authorization",
                "cookie",
                "proxy-authorization",
            }.intersection(await request.all_headers()):
                response = await fetch_public(self, send, timeout_ms=30000)
            else:
                response = await send(30000)
            if navigation is not self.access:
                await route.abort()
                return
            if self.access_stage and request.is_navigation_request():
                # Capture before releasing bytes to Chromium. Even an interrupted
                # goto cannot turn a denied document into a frame failure.
                self._main_response(navigation, response.status)
                if self.feed_only and (
                    response.status != 200
                    or {"refresh", "cf-mitigated", "www-authenticate"} & response.headers.keys()
                    or response.headers.get("content-type", "").split(";")[0].strip().lower()
                    != "text/html"
                ):
                    self.deny("listing_response")
            elif response.status >= 400:
                navigation.events.append(Event("asset", response.status))
                if response.status in RESTRICTED or response.status == 407:
                    navigation.blocked_data |= request.resource_type in {"script", "fetch", "xhr"}
            if request.resource_type in {"document", "script", "fetch", "xhr", "stylesheet"}:
                self.observed_resource_types.add(request.resource_type)
            if 300 <= response.status < 400 and response.headers.get("location"):
                self.deny("redirect")
                await route.abort()
            elif (
                "attachment" in response.headers.get("content-disposition", "").lower()
                and not self.download_active
            ):
                self.deny("file_transfer")
                await route.abort()
            elif self.failure or self.access_stop or self.closing:
                await route.abort()
            elif initial_style:
                mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                if response.status != 200 or mime != "text/css":
                    self.deny("listing_styles")
                    return await route.abort()
                await route.fulfill(response=response)
            elif self._document_only or (self.frames and request.is_navigation_request()):
                if self.initial_list and not self._has_document:
                    initial = self.initial_list
                    await initial.inspect(response)
                    if initial.expected and initial.expected != initial.observed:
                        self.deny("listing_response")
                        return await route.abort()
                    if initial.observed:
                        self._document_only = True
                        self._listing = False
                        self._pinned_url = request.url
                    if self.failure or self.closing or self.access_stop:
                        return await route.abort()
                # Apply before parsing, including for same-origin and inline frames.
                # Appending a policy keeps the site's own restrictions in force.
                headers = dict(response.headers)
                policy = "frame-src 'none'; object-src 'none'"
                if self._listing:
                    policy += "; worker-src 'none'"
                if self._document_only or self.feed_only:
                    headers.pop("link", None)
                    styles = "'unsafe-inline'"
                    if self.initial_list and self.initial_list.observed:
                        # The router enforces the task's host and resource rules.
                        styles += " https: http:"
                    policy = f"default-src 'none'; style-src {styles}; form-action 'none'"
                existing = headers.get("content-security-policy")
                headers["content-security-policy"] = f"{existing}, {policy}" if existing else policy
                await route.fulfill(response=response, headers=headers)
            else:
                await route.fulfill(response=response)
        except PlaywrightError:
            self.deny("network_error")
            with suppress(PlaywrightError):
                await route.abort()
        finally:
            if response is not None:
                with suppress(PlaywrightError):
                    await response.dispose()

    async def _socket(self, socket) -> None:
        self.deny("websocket")
        with suppress(PlaywrightError):
            await socket.close()

    async def _download(self, download) -> None:
        if not self.download_active:
            self.deny("file_transfer")
        # Even declared downloads return a filename only; do not keep file bytes.
        with suppress(PlaywrightError):
            await download.cancel()

    async def _dialog(self, dialog) -> None:
        self.deny("dialog")
        with suppress(PlaywrightError):
            await dialog.dismiss()
