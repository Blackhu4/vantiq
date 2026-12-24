"""Requests of the /lookup, /fun, /minecraft, /website and /tts commands.

* ``get_json`` talks to addresses that are written in our own code and keeps answers for a while.
* ``fetch`` is for addresses a member typed. It only reaches public servers (no localhost, no home network), checks every
  redirect again and stops at a size limit.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp

from bot.services.image_fetch import PublicOnlyResolver
from config import Config

logger = logging.getLogger("bot.webdata")
AGENT = f"VantiqBot/{Config.BOT_VERSION} (+{Config.REPOSITORY})"
TIMEOUT = 12


class WebError(Exception):
    """kind: missing (404), limit (too many requests), key (refused), down (anything else), address, big."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


_cache: OrderedDict[tuple, tuple[float, Any]] = OrderedDict()


def _kind(status: int) -> str:
    return {404: "missing", 204: "missing", 429: "limit", 401: "key", 403: "key"}.get(status, "down")


async def get_json(session: aiohttp.ClientSession, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
                   keep: float = 120, body: bool = True) -> Any:
    """``keep``: seconds an answer is reused. ``body=False`` gives the raw bytes."""
    key = (url, tuple(sorted((params or {}).items())), body)
    known = _cache.get(key)
    if known and known[0] > time.monotonic():
        return known[1]
    try:
        async with session.get(url, params=params, headers={"User-Agent": AGENT, **(headers or {})}, timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as resp:
            if resp.status != 200:
                raise WebError(_kind(resp.status))
            data = await resp.json(content_type=None) if body else await resp.read()
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        logger.info("Lekérés sikertelen (%s): %s", urlsplit(url).hostname, type(exc).__name__)
        raise WebError("down") from exc
    if keep:
        _cache[key] = (time.monotonic() + keep, data)
        while len(_cache) > 200:
            _cache.popitem(last=False)
    return data


# ------------------------------------------------------------------------------------------- addresses from members
def address(text: str) -> str:
    """A complete http(s) address, or WebError("address")."""
    text = text.strip().strip("<>")
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise WebError("address") from None
    if parts.scheme not in ("http", "https") or parts.username or parts.password or port not in (None, 80, 443) or len(text) > 1000 or "." not in host and ":" not in host:
        raise WebError("address")
    return text


def public(ip: str) -> bool:
    try:
        found = ipaddress.ip_address(ip)
    except ValueError:
        return False
    found = getattr(found, "ipv4_mapped", None) or found
    return found.is_global and not found.is_multicast


async def resolve(host: str) -> str:
    """One public IP address of a host (or of an IP address itself)."""
    try:
        rows = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM), 6)
    except (OSError, UnicodeError, asyncio.TimeoutError):
        raise WebError("missing") from None
    good = sorted((r for r in rows if public(r[4][0])), key=lambda r: r[0] != socket.AF_INET)
    if not good:
        raise WebError("address")
    return good[0][4][0]


def session() -> aiohttp.ClientSession:
    """Close it after use (``async with``). Never sends cookies from one site to another."""
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=PublicOnlyResolver(), limit=6), cookie_jar=aiohttp.DummyCookieJar())


async def fetch(client: aiohttp.ClientSession, url: str, limit: int, timeout: float = 15) -> tuple[str, str, bytes]:
    """(final address, content type, content)."""
    try:
        async with asyncio.timeout(timeout):
            for _ in range(5):
                url = address(url)
                host = urlsplit(url).hostname or ""
                if host.replace(".", "").isdigit() or ":" in host:   # an IP address is not resolved, so the resolver can't check it
                    if not public(host):
                        raise WebError("address")
                async with client.get(url, headers={"User-Agent": AGENT}, allow_redirects=False) as resp:
                    if resp.status in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                        url = urljoin(url, resp.headers["Location"])
                        continue
                    if resp.status != 200:
                        raise WebError(_kind(resp.status))
                    data = bytearray()
                    async for chunk in resp.content.iter_chunked(65536):
                        data += chunk
                        if len(data) > limit:
                            raise WebError("big")
                    return url, resp.headers.get("Content-Type", ""), bytes(data)
    except (aiohttp.ClientError, OSError, TimeoutError, ValueError) as exc:
        raise WebError("down") from exc
    raise WebError("down")


async def adult(client: aiohttp.ClientSession, host: str) -> bool:
    """Cloudflare's family filter answers 0.0.0.0 for adult and malware sites."""
    try:
        data = await get_json(client, "https://family.cloudflare-dns.com/dns-query", params={"name": host, "type": "A"}, headers={"Accept": "application/dns-json"}, keep=3600)
    except WebError:
        return True   # can't check: better not to show it
    return any(a.get("data") in ("0.0.0.0", "::") for a in data.get("Answer") or [])
