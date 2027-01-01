"""One bounded GET with a single reviewed fallback for recoverable failures."""

import asyncio
import errno
import json
import re
import ssl
from collections.abc import Collection, Iterator
from decimal import Decimal, DecimalException

import httpx

from browser_to_mcp.http_lookup.policy import resolve_address, validate_endpoint

MAX_BYTES = 256 * 1024
_RESTRICTION = re.compile(
    r"\b(?:log ?in(?:required)?|sign ?in(?:required)?|auth(?:entication)? ?required|"
    r"unauthori[sz]ed|forbidden|"
    r"access ?denied|permission ?denied|too ?many ?requests|rate ?limit\w*|slow down|"
    r"retry ?after|try again later|captcha|challenge|verify (?:you are|you're|your identity)|"
    r"are you (?:a )?(?:robot|human)|blocked|password required)\b|"
    r"cf chl |g recaptcha|hcaptcha|turnstile|type\s*=\s*['\"]?password",
    re.IGNORECASE,
)


class LookupError(Exception):
    """A safe diagnostic. Never include response data or transport exception text."""

    def __init__(self, code: str, message: str, *, recoverable: bool = False):
        self.code = code
        self.recoverable = recoverable
        super().__init__(message)


def _restricted() -> LookupError:
    return LookupError("restricted", "The endpoint indicated an access restriction.")


def _reject_constant(_value):
    raise ValueError


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def check_restrictions(text: str) -> None:
    if _RESTRICTION.search(text.replace("_", " ").replace("-", " ")):
        raise _restricted()


def _decode(body: bytearray, mapped_keys: Collection[str] = (), *, root_array=False) -> dict | list:
    text = body.decode("utf-8", errors="replace")
    # Unknown HTML may be a login or challenge page, even under a JSON media type.
    if text.lstrip("\ufeff \t\r\n").startswith("<"):
        raise _restricted()
    try:
        data = json.loads(
            body.decode("utf-8"),
            parse_float=Decimal,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_object,
        )
        # Escaped Unicode can disguise messages or contain unpaired surrogates.
        decoded = json.dumps(data, ensure_ascii=False, default=str)
        decoded.encode("utf-8")
    except (ValueError, RecursionError, DecimalException):
        check_restrictions(text)
        # A stream may end immediately after the status, before the closing brace.
        if re.search(r'"(?:status(?:_?code)?|code)"\s*:\s*"?(401|403|407|429)\b', text, re.I):
            raise _restricted() from None
        raise LookupError("invalid_json", "Invalid JSON.", recoverable=True) from None
    if root_array and isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                _check_envelope(item, ())
        return data
    if not isinstance(data, dict):
        check_restrictions(decoded)
        raise LookupError("invalid_shape", "Expected one JSON object.", recoverable=True)
    _check_envelope(data, mapped_keys)
    return data


def _check_envelope(data: dict, mapped_keys: Collection[str]) -> None:
    """Check status and error fields without scanning ordinary book titles."""
    # A reviewed boolean output such as "ok" may legitimately be false.
    failed = any(data.get(key) is False and key not in mapped_keys for key in ("ok", "success"))
    for key, value in data.items():
        if not value:
            continue
        check_restrictions(key)
        name = key.lower()
        if name in {
            "message",
            "msg",
            "error",
            "errors",
            "detail",
            "reason",
            "redirect",
            "redirect_url",
            "status",
            "code",
            "error_description",
        }:
            check_restrictions(str(value))
        if name in {"status", "statuscode", "status_code", "code"}:
            status = str(value).strip().lower()
            # JSON decimals can carry an integral HTTP status. Bound the value
            # before conversion so a large exponent cannot expand into a huge int.
            if isinstance(value, Decimal) and 300 <= value < 600 and value == int(value):
                status = str(int(value))
            if status in {"401", "403", "407", "429"}:
                raise _restricted()
            if name != "code" and (
                re.fullmatch(r"[345][0-9]{2}", status) or status in {"error", "failed", "failure"}
            ):
                failed = True
    if failed or data.get("error") or data.get("errors"):
        raise LookupError("api_error", "The API reported an error.")


async def _read(response: httpx.Response, body: bytearray, *, listing_only: bool = False) -> None:
    headers = response.headers
    status = response.status_code
    if 300 <= status < 400:
        raise LookupError("redirect", "HTTP redirects are not allowed.")
    if status in {401, 403, 407, 429} or any(
        key in headers for key in ("www-authenticate", "retry-after", "cf-mitigated")
    ):
        raise _restricted()
    if status != 200:
        raise LookupError("http_status", f"Unexpected HTTP status {status}.")
    media = headers.get("content-type", "").partition(";")[0].strip().lower()
    if media in {"text/html", "application/xhtml+xml"}:
        raise _restricted()
    if listing_only and media != "application/json":
        raise LookupError("invalid_shape", "Expected an application/json listing.")
    if headers.get("content-encoding", "identity").lower() != "identity":
        raise LookupError("encoded", "Encoded HTTP responses are not supported.")
    if int(headers.get("content-length", "0")) > MAX_BYTES:
        raise LookupError("too_large", "HTTP response exceeds 256 KiB.")
    async for chunk in response.aiter_raw():
        if len(body) + len(chunk) > MAX_BYTES:
            raise LookupError("too_large", "HTTP response exceeds 256 KiB.")
        body.extend(chunk)
        if len(body) == len(chunk) and chunk.lstrip().startswith(b"<"):
            raise _restricted()


async def fetch_json(
    url: str,
    domains: list[str],
    *,
    timeout_seconds: float,
    mapped_keys: Collection[str] = (),
    listing_only: bool = False,
    root_array: bool = False,
) -> dict | list:
    """Keep the bounded body available until the HTTP attempt has finished closing."""
    body = bytearray()
    try:
        async with asyncio.timeout(timeout_seconds):
            await _request(url, domains, body, listing_only)
    except (TimeoutError, httpx.TimeoutException) as timeout:
        # Closing a rejected response can itself hit the transport or asyncio deadline.
        for cause in _causes(timeout):
            if isinstance(cause, LookupError) and not cause.recoverable:
                raise cause from None
        # A stalled stream can already contain an access denial. Inspect it only for
        # terminal errors. Never return partial data, even if it happens to parse.
        if body:
            try:
                _decode(body, mapped_keys, root_array=listing_only and root_array)
            except LookupError as error:
                if not error.recoverable:
                    raise error from None
        raise LookupError("timeout", "The endpoint timed out.", recoverable=True) from None
    data = _decode(body, mapped_keys, root_array=listing_only and root_array)
    if listing_only and isinstance(data, dict):
        for key in mapped_keys:
            if isinstance(rows := data.get(key), list):
                for row in rows:
                    if isinstance(row, dict):
                        _check_envelope(row, row.keys())
    return data


def _causes(error: BaseException | None) -> Iterator[BaseException]:
    """httpx, httpcore and the async backend use both kinds of exception chaining."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__ or error.__context__


def _connection_refused(error: BaseException) -> bool:
    for cause in _causes(error):
        if isinstance(cause, ssl.SSLError):
            return False
        if isinstance(cause, ConnectionRefusedError) or (
            isinstance(cause, OSError) and cause.errno == errno.ECONNREFUSED
        ):
            return True
    return False


async def _request(url: str, domains: list[str], body: bytearray, listing_only: bool) -> None:
    try:
        validate_endpoint(url, domains, listing_only=listing_only)
        endpoint = httpx.URL(url)
        host = endpoint.raw_host.decode("ascii")
        address = await resolve_address(
            host,
            endpoint.port or (443 if endpoint.scheme == "https" else 80),
        )
    except (ValueError, httpx.InvalidURL):
        raise LookupError("blocked_destination", "HTTP destination was refused.") from None
    except OSError:
        raise LookupError("dns", "HTTP name resolution failed.") from None

    # A fresh transport has no cookies, inherited proxies, redirects or client retries.
    # Connect to the checked IP while retaining the reviewed HTTP and TLS identity.
    try:
        request = httpx.Request(
            "GET",
            endpoint.copy_with(host=address),
            headers={
                "Host": endpoint.netloc.decode("ascii"),
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
            extensions={"sni_hostname": host},
        )
        async with httpx.AsyncHTTPTransport(trust_env=False, retries=0) as transport:
            try:
                response = await transport.handle_async_request(request)
            except (httpx.ConnectError, ConnectionRefusedError) as error:
                # Only a refused connection before any response is recoverable.
                # TLS, policy failures and HTTP denials must stay terminal.
                if _connection_refused(error):
                    raise LookupError(
                        "connection_refused", "The API connection was refused.", recoverable=True
                    ) from None
                raise
            try:
                await _read(response, body, listing_only=listing_only)
            finally:
                await response.aclose()
    except (httpx.TimeoutException, TimeoutError):
        raise
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
        raise LookupError("transport", "HTTP request failed.") from None
