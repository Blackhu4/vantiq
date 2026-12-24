"""
Vantiq - képletöltés Discord / Meowcord csatolmányhoz
=====================================================
A Meowcord (Spacebar) a külső embed kép URL-ekhez nem készít ``proxy_url``-t, ezért a
kliens nem jeleníti meg őket. Az ``attachment://`` hivatkozást viszont üzenet
létrehozáskor feloldja a saját CDN-jére. Ezért a bot maga tölti le a képet, és
csatolmányként küldi el.

A letöltés biztonsága (a bot most már ténylegesen kapcsolódik a külső hostokhoz):
- minden URL (a redirect célpontok is) átmegy az ``is_safe_public_url`` SSRF szűrőn
- a DNS feloldás csak publikus IP-kre enged kapcsolódni (DNS rebinding /
  ``127.0.0.1.nip.io`` jellegű trükkök ellen), redirecteket kézzel követünk
- csak image/jpeg|png|webp|gif, max. 8 MB, 10 mp timeout, a tartalom bájtjai is ellenőrizve
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult

from bot.services.image_search import PinterestImage, is_safe_public_url

logger = logging.getLogger("bot.image_search")

DOWNLOAD_TIMEOUT = 10.0
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 3
_CHUNK = 64 * 1024
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; VantiqBot/2.0; +https://discord.com)",
    "Accept": "image/webp,image/png,image/jpeg,image/gif;q=0.9,*/*;q=0.1",
}

# Content-Type -> fájlkiterjesztés (SVG, AVIF, BMP ... nem kerül át)
_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/pjpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}


class ImageDownloadError(Exception):
    """A kép nem tölthető le / nem megfelelő (csak logolásra)."""


def safe_image_source_label(url: str) -> str:
    """Return only the scheme and hostname; never expose signed paths or query tokens."""
    try:
        parts = urlsplit(url)
        if parts.scheme and parts.hostname:
            return f"{parts.scheme.lower()}://{parts.hostname.lower()}"
    except ValueError:
        pass
    return "<invalid-url>"


@dataclass(frozen=True, slots=True)
class DownloadedImage:
    data: bytes
    content_type: str

    @property
    def extension(self) -> str:
        return _EXTENSIONS[self.content_type]

    @property
    def filename(self) -> str:
        return f"pinterest.{self.extension}"


def sniff_image_type(data: bytes) -> str | None:
    """A fájl valódi típusa a bájtok alapján (a szerver Content-Type-ja hazudhat)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class PublicOnlyResolver(AbstractResolver):
    """DNS resolver, amely csak publikus (globális) IP-címeket ad vissza."""

    def __init__(self, inner: AbstractResolver | None = None) -> None:
        self._inner = inner or aiohttp.ThreadedResolver()

    async def resolve(self, host: str, port: int = 0,
                      family: socket.AddressFamily = socket.AF_INET) -> list[ResolveResult]:
        results = await self._inner.resolve(host, port, family)
        public = []
        for result in results:
            try:
                ip = ipaddress.ip_address(result["host"])
            except ValueError:
                continue
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            if ip.is_global and not ip.is_multicast:
                public.append(result)
        if not public:
            raise OSError(f"{host} nem publikus IP-címre oldódik fel")
        return public

    async def close(self) -> None:
        await self._inner.close()


async def download_image(
    session: aiohttp.ClientSession,
    url: str,
    *,
    timeout: float = DOWNLOAD_TIMEOUT,
    max_bytes: int = MAX_IMAGE_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    url_validator: Callable[[str], bool] = is_safe_public_url,
) -> DownloadedImage:
    """Kép letöltése SSRF-védelemmel; a redirecteket kézzel, validálva követi."""
    try:
        async with asyncio.timeout(timeout):
            for _ in range(max_redirects + 1):
                if not url_validator(url):
                    raise ImageDownloadError("nem engedélyezett kép URL")
                async with session.get(url, headers=_HEADERS, allow_redirects=False) as resp:
                    if resp.status in _REDIRECT_STATUSES:
                        location = resp.headers.get("Location")
                        if not location:
                            raise ImageDownloadError(f"redirect Location nélkül ({resp.status})")
                        url = urljoin(url, location)
                        continue
                    if resp.status != 200:
                        raise ImageDownloadError(f"HTTP {resp.status}")
                    content_type = resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    if not content_type.startswith("image/"):
                        raise ImageDownloadError(f"nem kép Content-Type: {content_type or '-'}")
                    if content_type not in _EXTENSIONS:
                        raise ImageDownloadError(f"nem támogatott képformátum: {content_type}")
                    if resp.content_length is not None and resp.content_length > max_bytes:
                        raise ImageDownloadError(f"túl nagy kép ({resp.content_length} bájt)")
                    buffer = bytearray()
                    async for chunk in resp.content.iter_chunked(_CHUNK):
                        buffer.extend(chunk)
                        if len(buffer) > max_bytes:
                            raise ImageDownloadError("túl nagy kép (letöltés közben)")
                    data = bytes(buffer)
                    real_type = sniff_image_type(data)
                    if real_type is None:
                        raise ImageDownloadError("a tartalom nem érvényes kép")
                    return DownloadedImage(data=data, content_type=real_type)
            raise ImageDownloadError("túl sok redirect")
    except TimeoutError as exc:
        raise ImageDownloadError("időtúllépés") from exc
    except aiohttp.ClientError as exc:
        # Client exceptions can contain signed attachment URLs; keep diagnostics credential-safe.
        raise ImageDownloadError(f"hálózati hiba ({type(exc).__name__})") from exc
    except OSError as exc:
        raise ImageDownloadError(f"kapcsolódási hiba ({type(exc).__name__})") from exc


class ImageByteCache:
    """Rövid életű, összméretben korlátozott LRU cache a letöltött képekhez."""

    def __init__(self, max_bytes: int = 32 * 1024 * 1024, ttl: float = 600.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.max_bytes = max_bytes
        self.ttl = ttl
        self._clock = clock
        self._data: OrderedDict[str, tuple[float, DownloadedImage]] = OrderedDict()
        self._size = 0

    def get(self, key: str) -> DownloadedImage | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        expires_at, image = entry
        if self._clock() >= expires_at:
            self._drop(key)
            return None
        self._data.move_to_end(key)
        return image

    def set(self, key: str, image: DownloadedImage) -> None:
        if len(image.data) > self.max_bytes:
            return
        if key in self._data:
            self._drop(key)
        self._data[key] = (self._clock() + self.ttl, image)
        self._size += len(image.data)
        while self._size > self.max_bytes:
            self._drop(next(iter(self._data)))

    def _drop(self, key: str) -> None:
        _, image = self._data.pop(key)
        self._size -= len(image.data)

    @property
    def total_bytes(self) -> int:
        return self._size

    def __len__(self) -> int:
        return len(self._data)


class ImageFetcher:
    """Egy találat képének letöltése: eredeti kép -> thumbnail -> None (kép nélküli embed)."""

    def __init__(
        self,
        cache: ImageByteCache | None = None,
        session_factory: Callable[[], aiohttp.ClientSession] | None = None,
        url_validator: Callable[[str], bool] = is_safe_public_url,
        timeout: float = DOWNLOAD_TIMEOUT,
        max_bytes: int = MAX_IMAGE_BYTES,
    ) -> None:
        self.cache = cache or ImageByteCache()
        self._session_factory = session_factory or self._default_session
        self._session: aiohttp.ClientSession | None = None
        self._url_validator = url_validator
        self._timeout = timeout
        self._max_bytes = max_bytes

    @staticmethod
    def _default_session() -> aiohttp.ClientSession:
        connector = aiohttp.TCPConnector(resolver=PublicOnlyResolver(), limit=8, ttl_dns_cache=60)
        return aiohttp.ClientSession(connector=connector, trust_env=False)

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = self._session_factory()
        return self._session

    async def fetch(self, image: PinterestImage) -> DownloadedImage | None:
        candidates = [image.image_url]
        if image.thumbnail_url and image.thumbnail_url != image.image_url:
            candidates.append(image.thumbnail_url)

        for url in candidates:
            cached = self.cache.get(url)
            if cached is not None:
                return cached
            try:
                downloaded = await download_image(
                    self._get_session(), url, timeout=self._timeout,
                    max_bytes=self._max_bytes, url_validator=self._url_validator,
                )
            except ImageDownloadError as exc:
                logger.info("Pinterest kép letöltése sikertelen (%s): %s", safe_image_source_label(url), exc)
                continue
            except Exception:
                logger.exception("Váratlan hiba a Pinterest kép letöltésekor (%s)", safe_image_source_label(url))
                continue
            self.cache.set(url, downloaded)
            return downloaded
        return None

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
