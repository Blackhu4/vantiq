"""
Vantiq - Pinterest képkereső szolgáltatás
=========================================
A hivatalos Pinterest API (v5) nem támogat tetszőleges nyilvános keresést:
a ``/v5/search/pins`` csak a hitelesített fiók saját pinjei között keres, a
``/v5/search/partner/pins`` pedig béta és csak jóváhagyott partnereknek érhető el.

Ezért a modul nem scrapel és nem használ belső Pinterest API-t: egy cserélhető
``ImageSearchProvider`` (alapértelmezés: Serper.dev Google Images API) keres a
Pinterest-domainre szűrve, majd a találatokat
URL-validáció (SSRF védelem), tartalomszűrés és duplikációszűrés után adja vissza.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import time
import unicodedata
from abc import ABC, abstractmethod
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import aiohttp

logger = logging.getLogger("bot.image_search")

DEFAULT_LIMIT = 10
MAX_QUERY_LENGTH = 100


# ============================================================
# MODELL ÉS KIVÉTELEK
# ============================================================

@dataclass(frozen=True, slots=True)
class PinterestImage:
    image_url: str           # maga a megjeleníthető kép
    source_url: str          # az eredeti Pinterest pin / oldal
    title: str | None = None
    thumbnail_url: str | None = None  # tartalék kép, ha az eredeti nem tölthető le


class ImageSearchError(Exception):
    """A képkereső szolgáltatás hibája (a részletek csak a logba kerülnek)."""


class ImageSearchUnavailable(ImageSearchError):
    """Nincs beállítva / nem elérhető a kereső provider."""


class ImageSearchTimeout(ImageSearchError):
    """A külső kereső nem válaszolt időben."""


# ============================================================
# QUERY NORMALIZÁLÁS ÉS TARTALOMSZŰRÉS
# ============================================================

# Felhasználó által beírt keresőoperátorok (site:, inurl:, filetype: ...) eltávolítása
_OPERATOR_RE = re.compile(r"(?<!\S)-?[a-z_]+:\S*", re.IGNORECASE)
_PINTEREST_WORD_RE = re.compile(r"\bpinterest\b", re.IGNORECASE)
_DISALLOWED_CHARS_RE = re.compile(r"[\"'`<>{}\[\]\\|^~*]")
_WHITESPACE_RE = re.compile(r"\s+")

# Egyértelműen explicit kérések (angol + magyar). Szóhatáron illesztve, hogy pl.
# "essex" vagy "dickens" ne akadjon fenn.
_EXPLICIT_TERMS = (
    "nsfw", "nude", "nudes", "nudity", "naked", "porn", "porno", "pornography", "porns",
    "hentai", "ecchi", "xxx", "r34", "rule34", "rule 34", "lewd", "lewds", "explicit",
    "onlyfans", "fansly", "sex", "sexual", "boobs", "boob", "tits", "titties", "nipple",
    "nipples", "pussy", "dick", "cock", "penis", "vagina", "genitals", "topless",
    "bottomless", "fetish", "bdsm", "hardcore", "erotic", "erotica", "18+", "nsfl",
    "gore", "meztelen", "pucér", "pornó", "szex", "szexi", "erotikus", "cici", "punci",
)
_LEET_TABLE = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})
_EXPLICIT_RE = re.compile(
    r"(?<![a-z0-9])(" + "|".join(re.escape(t) for t in _EXPLICIT_TERMS) + r")(?![a-z0-9])"
)


def _clean_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    return _WHITESPACE_RE.sub(" ", text).strip()


def is_explicit_query(text: str) -> bool:
    """True, ha a szöveg egyértelműen NSFW / explicit tartalmat kér."""
    lowered = _clean_text(text).lower()
    candidates = {lowered, lowered.translate(_LEET_TABLE)}
    # "n.s.f.w", "p-o-r-n" jellegű elválasztott írásmód
    candidates |= {re.sub(r"(?<=\w)[._\-](?=\w)", "", c) for c in list(candidates)}
    return any(_EXPLICIT_RE.search(c) for c in candidates)


def normalize_query(style: str, keyword: str = "pfp") -> str:
    """A felhasználói stílusból tiszta keresési kifejezés (``keyword``: "pfp" vagy "banner").

    - vezérlőkarakterek, felesleges szóközök, keresőoperátorok eltávolítása
    - a "pinterest" szót a provider adja hozzá (domain szűrés), itt kivesszük
    - a ``keyword`` csak akkor kerül a végére, ha még nincs benne
    Üres stringet ad vissza, ha nem maradt értelmes keresés.
    """
    text = _clean_text(style)[:MAX_QUERY_LENGTH]
    text = _OPERATOR_RE.sub(" ", text)
    text = _PINTEREST_WORD_RE.sub(" ", text)
    text = _DISALLOWED_CHARS_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip(" -+")
    keyword_re = re.compile(rf"\b{re.escape(keyword)}s?\b", re.IGNORECASE)
    if not text or keyword_re.fullmatch(text):
        return ""
    if not keyword_re.search(text):
        text = f"{text} {keyword}"
    return text


def cache_key(query: str) -> str:
    return _WHITESPACE_RE.sub(" ", query.casefold()).strip()


# ============================================================
# URL VALIDÁCIÓ (SSRF) ÉS SZŰRÉS
# ============================================================

_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".intranet", ".corp")
_PINTEREST_HOST_RE = re.compile(
    r"^(?:[a-z0-9-]+\.)?pinterest\.(?:com|[a-z]{2}|co\.[a-z]{2}|com\.[a-z]{2})$"
)
_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif")
# Kiterjesztés nélküli, de ismerten képet kiszolgáló CDN-ek (Pinterest, Google thumbnail)
_IMAGE_HOST_RE = re.compile(r"^(?:i\.pinimg\.com|encrypted-tbn\d\.gstatic\.com)$")
_TRACKING_PARAMS = re.compile(
    r"^(utm_[a-z]+|fbclid|gclid|dclid|msclkid|mc_[a-z]+|igshid|_ga|ref|ref_src|"
    r"rs|epik|e_t|mweb_unauth_id|invite_code|sender|sfo)$",
    re.IGNORECASE,
)
# Csak követést / redirectet végző hostok és utak (nincs mögöttük megjeleníthető tartalom)
_TRACKING_HOSTS = (
    "ct.pinterest.com", "log.pinterest.com", "trk.pinterest.com", "analytics.pinterest.com",
    "pin.it", "bit.ly", "t.co", "l.facebook.com", "lm.facebook.com", "click.linksynergy.com",
)
_TRACKING_PATH_RE = re.compile(r"(?:^|/)(?:pixel|track|tracking|beacon|click|redirect|1x1)(?:[./_-]|$)", re.IGNORECASE)


def _hostname(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port  # érvénytelen port -> ValueError
    except ValueError:
        return None
    return host.rstrip(".").lower() if host else None


def is_safe_public_url(url: Any) -> bool:
    """Csak http/https, publikus hostra mutató URL (SSRF védelem).

    Tiltja: file://, ftp:// és minden más séma, localhost, privát / loopback /
    link-local / fenntartott IP-k (IPv4 és IPv6, beleértve a decimális/hex IPv4
    írásmódot is), belső hálózati domainek, hitelesítő adatot tartalmazó URL-ek.
    """
    if not isinstance(url, str) or not url or len(url) > 2048 or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    if parts.username or parts.password:
        return False
    host = _hostname(url)
    if not host:
        return False
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return False

    ip = _parse_ip(host)
    if ip is not None:
        return ip.is_global and not ip.is_multicast
    # Pont nélküli hostnév (pl. "intranet") belső névfeloldásra utal
    return "." in host and bool(re.fullmatch(r"[a-z0-9.-]+", host))


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        # Alternatív IPv4 írásmódok: 2130706433, 0x7f000001, 0177.0.0.1
        if re.fullmatch(r"(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+)){0,3}", host):
            try:
                parts = [int(p, 0) if not (p.startswith("0") and p.isdigit() and len(p) > 1) else int(p, 8)
                         for p in host.split(".")]
                if len(parts) == 1:
                    return ipaddress.IPv4Address(parts[0])
                if len(parts) == 4 and all(0 <= p <= 255 for p in parts):
                    return ipaddress.IPv4Address(".".join(map(str, parts)))
            except ValueError:
                pass
            return ipaddress.IPv4Address("0.0.0.0")  # értelmezhetetlen numerikus host -> tiltott
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def is_pinterest_url(url: str) -> bool:
    host = _hostname(url)
    return bool(host) and bool(_PINTEREST_HOST_RE.match(host))  # type: ignore[arg-type]


def is_tracking_url(url: str) -> bool:
    host = _hostname(url) or ""
    if host in _TRACKING_HOSTS:
        return True
    return bool(_TRACKING_PATH_RE.search(urlsplit(url).path))


def is_image_url(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if _IMAGE_HOST_RE.match(host):
        return True
    return parts.path.lower().endswith(_IMAGE_EXTENSIONS)


def strip_tracking(url: str) -> str:
    """Tracking query paraméterek és fragment eltávolítása."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING_PARAMS.match(k)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _dedupe_key(url: str) -> str:
    """Összehasonlító kulcs: séma, www, országkód-aldomain, perjel és tracking nélkül."""
    parts = urlsplit(strip_tracking(url))
    host = (parts.hostname or "").lower()
    if _PINTEREST_HOST_RE.match(host):
        host = "pinterest"  # hu.pinterest.com / www.pinterest.co.uk ugyanaz a pin
    elif host.startswith("www."):
        host = host[4:]
    path = parts.path.rstrip("/").lower()
    # Pinterest képek: az /originals/, /736x/, /474x/ ... változatok ugyanazt a képet jelentik
    if host == "i.pinimg.com":
        path = re.sub(r"^/[^/]+/", "/", path)
    return f"{host}{path}?{parts.query}" if parts.query else f"{host}{path}"


def filter_results(raw: Iterable[PinterestImage], limit: int = DEFAULT_LIMIT) -> list[PinterestImage]:
    """Hibás, nem Pinterest, nem kép, tracking, explicit és duplikált találatok kiszűrése."""
    seen_images: set[str] = set()
    seen_sources: set[str] = set()
    out: list[PinterestImage] = []

    for item in raw:
        if len(out) >= limit:
            break
        image_url = (item.image_url or "").strip()
        source_url = (item.source_url or "").strip()
        if not image_url or not source_url:
            continue
        if not is_safe_public_url(image_url) or not is_safe_public_url(source_url):
            continue
        if not is_pinterest_url(source_url):
            continue
        if is_tracking_url(image_url) or is_tracking_url(source_url):
            continue
        if not is_image_url(image_url):
            continue
        title = _clean_text(item.title)[:200] if item.title else None
        if (title and is_explicit_query(title)) or is_explicit_query(source_url):
            continue

        image_key, source_key = _dedupe_key(image_url), _dedupe_key(source_url)
        if image_key in seen_images or source_key in seen_sources:
            continue
        seen_images.add(image_key)
        seen_sources.add(source_key)
        thumbnail = (item.thumbnail_url or "").strip()
        if thumbnail == image_url or not (is_safe_public_url(thumbnail) and is_image_url(thumbnail)):
            thumbnail = ""
        out.append(PinterestImage(
            image_url=image_url,
            source_url=strip_tracking(source_url),
            title=title or None,
            thumbnail_url=thumbnail or None,
        ))

    return out


# ============================================================
# CACHE
# ============================================================

class TTLCache:
    """Méretkorlátos, lejáró LRU cache (query -> találatok)."""

    def __init__(self, max_size: int = 256, ttl: float = 900.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.max_size = max_size
        self.ttl = ttl
        self._clock = clock
        self._data: OrderedDict[str, tuple[float, list[PinterestImage]]] = OrderedDict()

    def get(self, key: str) -> list[PinterestImage] | None:
        entry = self._data.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if self._clock() >= expires_at:
            del self._data[key]
            return None
        self._data.move_to_end(key)
        return list(value)

    def set(self, key: str, value: list[PinterestImage]) -> None:
        self._data[key] = (self._clock() + self.ttl, list(value))
        self._data.move_to_end(key)
        while len(self._data) > self.max_size:
            self._data.popitem(last=False)

    def __len__(self) -> int:
        return len(self._data)


# ============================================================
# PROVIDEREK
# ============================================================

SessionGetter = Callable[[], aiohttp.ClientSession | None]


class ImageSearchProvider(ABC):
    """Cserélhető keresési backend. A visszaadott lista nyers (szűretlen) is lehet."""

    name: str = "base"

    @abstractmethod
    async def search_pinterest(self, query: str, limit: int = DEFAULT_LIMIT) -> list[PinterestImage]:
        ...


class SerperImageSearchProvider(ImageSearchProvider):
    """Google Images keresés a Serper.dev API-n keresztül, ``site:pinterest.com`` szűréssel.

    Hivatalos formátum: ``POST https://google.serper.dev/images``, ``X-API-KEY`` header,
    JSON body (``q``, ``num``, ``page``). A válasz ``images`` listájának elemei:
    ``title``, ``imageUrl``, ``thumbnailUrl``, ``link`` (a forrásoldal), ``domain`` ...
    A Serper nem dokumentál Safe Search paramétert, ezért a tartalomszűrést a
    query- és címszűrő (``is_explicit_query``) végzi.
    """

    name = "serper"
    ENDPOINT = "https://google.serper.dev/images"
    PAGE_SIZE = 10
    MAX_PAGES = 3  # legfeljebb 3 kérés (kredit) egy cache-eletlen keresésre

    def __init__(
        self,
        api_key: str,
        session_getter: SessionGetter,
        request_timeout: float = 8.0,
        endpoint: str | None = None,
    ) -> None:
        self._api_key = api_key
        self._session_getter = session_getter
        self._timeout = aiohttp.ClientTimeout(total=request_timeout)
        self._endpoint = endpoint or self.ENDPOINT

    async def search_pinterest(self, query: str, limit: int = DEFAULT_LIMIT) -> list[PinterestImage]:
        collected: list[PinterestImage] = []
        q = f"{query} site:pinterest.com"
        for page in range(1, self.MAX_PAGES + 1):
            data = await self._post({"q": q, "num": self.PAGE_SIZE, "page": page})
            batch = self._parse(data)
            if not batch:
                break
            collected.extend(batch)
            if len(filter_results(collected, limit)) >= limit:
                break
        return collected

    async def _post(self, body: dict[str, Any]) -> Any:
        session = self._session_getter()
        if session is None or session.closed:
            raise ImageSearchUnavailable("HTTP session nem elérhető")
        headers = {"X-API-KEY": self._api_key, "Content-Type": "application/json"}
        try:
            async with session.post(self._endpoint, json=body, headers=headers, timeout=self._timeout,
                                    allow_redirects=False) as resp:
                if resp.status == 429:
                    raise ImageSearchError("serper: rate limit (429)")
                if resp.status in (401, 403):
                    raise ImageSearchUnavailable(f"serper: hitelesítési / kredit hiba ({resp.status})")
                if resp.status != 200:
                    raise ImageSearchError(f"serper: HTTP {resp.status}")
                return await resp.json(content_type=None)
        except asyncio.TimeoutError as exc:
            raise ImageSearchTimeout("serper: időtúllépés") from exc
        except aiohttp.ClientError as exc:
            raise ImageSearchError(f"serper: hálózati hiba: {exc!r}") from exc
        except ValueError as exc:  # hibás JSON
            raise ImageSearchError("serper: érvénytelen válasz") from exc

    @staticmethod
    def _pick_image(item: dict[str, Any]) -> str:
        """Az eredeti kép, ha megjeleníthető; különben a Google thumbnail."""
        for key in ("imageUrl", "thumbnailUrl"):
            url = item.get(key)
            if isinstance(url, str) and is_safe_public_url(url) and is_image_url(url):
                return url
        return ""

    @classmethod
    def _parse(cls, data: Any) -> list[PinterestImage]:
        images = data.get("images") if isinstance(data, dict) else None
        out: list[PinterestImage] = []
        for item in images if isinstance(images, list) else []:
            if not isinstance(item, dict):
                continue
            thumbnail = item.get("thumbnailUrl")
            out.append(PinterestImage(
                image_url=cls._pick_image(item),
                source_url=str(item.get("link") or ""),
                title=str(item["title"]) if item.get("title") else None,
                thumbnail_url=thumbnail if isinstance(thumbnail, str) and thumbnail else None,
            ))
        return out


class DisabledProvider(ImageSearchProvider):
    """Akkor használt, ha nincs beállítva provider / API kulcs."""

    name = "disabled"

    def __init__(self, reason: str) -> None:
        self.reason = reason

    async def search_pinterest(self, query: str, limit: int = DEFAULT_LIMIT) -> list[PinterestImage]:
        raise ImageSearchUnavailable(self.reason)


def build_provider(name: str, api_key: str, session_getter: SessionGetter) -> ImageSearchProvider:
    name = (name or "serper").strip().lower()
    if not api_key:
        return DisabledProvider("IMAGE_SEARCH_API_KEY nincs beállítva")
    if name == "serper":
        return SerperImageSearchProvider(api_key, session_getter)
    return DisabledProvider(f"Ismeretlen IMAGE_SEARCH_PROVIDER: {name!r}")


# ============================================================
# SZOLGÁLTATÁS
# ============================================================

@dataclass(slots=True)
class SearchResult:
    images: list[PinterestImage]
    cached: bool


class ImageSearchService:
    """Provider + szűrés + cache. A Discord réteg csak ezt használja."""

    def __init__(self, provider: ImageSearchProvider, cache: TTLCache | None = None, timeout: float = 15.0) -> None:
        self.provider = provider
        self.cache = cache or TTLCache()
        self.timeout = timeout
        self._inflight: dict[str, asyncio.Future[list[PinterestImage]]] = {}

    async def search(self, query: str, limit: int = DEFAULT_LIMIT) -> SearchResult:
        key = f"{self.provider.name}:{cache_key(query)}"
        cached = self.cache.get(key)
        if cached is not None:
            return SearchResult(cached[:limit], cached=True)

        # Ugyanarra a queryre párhuzamosan érkező kérések egy külső hívást osztanak meg
        pending = self._inflight.get(key)
        if pending is not None:
            return SearchResult((await asyncio.shield(pending))[:limit], cached=True)

        future: asyncio.Future[list[PinterestImage]] = asyncio.get_running_loop().create_future()
        self._inflight[key] = future
        try:
            try:
                raw = await asyncio.wait_for(self.provider.search_pinterest(query, limit), timeout=self.timeout)
            except asyncio.TimeoutError as exc:
                raise ImageSearchTimeout(f"{self.provider.name}: teljes keresési időtúllépés") from exc
            images = filter_results(raw, limit)
            self.cache.set(key, images)
            future.set_result(images)
            return SearchResult(images, cached=False)
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc if isinstance(exc, Exception) else ImageSearchError("megszakítva"))
                future.exception()  # "exception was never retrieved" figyelmeztetés elnyomása
            raise
        finally:
            self._inflight.pop(key, None)
