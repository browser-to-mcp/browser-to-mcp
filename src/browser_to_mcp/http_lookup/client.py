"""One bounded GET. Only explicit data errors and the step timeout permit fallback."""

import json
import re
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


def _decode(body: bytearray) -> dict:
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
        raise LookupError("invalid_json", "Invalid JSON.", recoverable=True) from None
    if not isinstance(data, dict):
        check_restrictions(decoded)
        raise LookupError("invalid_shape", "Expected one JSON object.", recoverable=True)
    # Inspect error envelopes, not ordinary data such as a book called The Challenge.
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
        if name in {"code", "status", "statuscode", "status_code"} and str(value) in {
            "401",
            "403",
            "407",
            "429",
        }:
            raise _restricted()
    if data.get("error") or data.get("errors") or data.get("success") is False:
        raise LookupError("api_error", "The API reported an error.")
    return data


async def _read(response: httpx.Response) -> dict:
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
    if headers.get("content-encoding", "identity").lower() != "identity":
        raise LookupError("encoded", "Encoded HTTP responses are not supported.")
    if int(headers.get("content-length", "0")) > MAX_BYTES:
        raise LookupError("too_large", "HTTP response exceeds 256 KiB.")
    body = bytearray()
    async for chunk in response.aiter_raw():
        if len(body) + len(chunk) > MAX_BYTES:
            raise LookupError("too_large", "HTTP response exceeds 256 KiB.")
        body.extend(chunk)
        if len(body) == len(chunk) and chunk.lstrip().startswith(b"<"):
            raise _restricted()
    return _decode(body)


async def fetch_json(url: str, domains: list[str]) -> dict:
    try:
        validate_endpoint(url, domains)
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
            response = await transport.handle_async_request(request)
            try:
                return await _read(response)
            finally:
                await response.aclose()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
        raise LookupError("transport", "HTTP request failed.") from None
