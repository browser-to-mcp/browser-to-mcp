"""Check the reviewed endpoint and pin a public address for the actual connection."""

import asyncio
import socket
from ipaddress import IPv6Address, ip_address
from urllib.parse import unquote

import httpx

from browser_to_mcp.browser_policy import SECRET_VALUE, request_violation
from browser_to_mcp.resources import public_name
from browser_to_mcp.url_templates import TEMPLATE_PATTERN, validate_url_template


def _public(address: str) -> bool:
    ip = ip_address(address)
    if isinstance(ip, IPv6Address):
        # Reject transition mechanisms that can embed a non-public IPv4 destination.
        if ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.is_site_local:
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback)


def validate_endpoint(url: str, domains: list[str], *, listing_only: bool = False) -> None:
    parsed = validate_url_template(url)
    host = parsed.hostname
    if (
        "#" in url
        or not host
        or not host.isascii()
        or "%" in host
        or SECRET_VALUE.search(unquote(url))
        or parsed.port == 0
        or request_violation(TEMPLATE_PATTERN.sub("item", url), "GET", domains)
    ):
        raise ValueError(
            "Use a fixed, permitted HTTP(S) endpoint without credentials or fragments."
        )
    if listing_only:
        # Reject implicit subdomain grants and path normalization by the HTTP client.
        try:
            exact = str(httpx.URL(url)) == url
        except httpx.InvalidURL:
            exact = False
        if not (
            parsed.scheme == "https"
            and parsed.port is None
            and public_name(host)
            and domains == [host]
            and not TEMPLATE_PATTERN.search(url)
            and exact
        ):
            raise ValueError("Review one fixed public HTTPS URL and its exact host.")
    try:
        ip_address(host)
    except ValueError:
        if host.rstrip(".").endswith((".localhost", ".local", ".internal")):
            raise ValueError("Only public HTTP endpoints are allowed.") from None
    else:
        if not _public(host):
            raise ValueError("Only public HTTP endpoints are allowed.")


async def resolve_address(host: str, port: int) -> str:
    addresses = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses or not all(_public(info[4][0]) for info in addresses):
        raise ValueError("HTTP destination did not resolve exclusively to public addresses.")
    return addresses[0][4][0]
