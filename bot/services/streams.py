"""
Stream / upload watchers for Twitch, YouTube and TikTok.

Everything that talks to the outside world lives here; everything that parses is a pure function
so it can be unit tested offline.

* Twitch  - official Helix API (needs a Client ID + Client Secret, free at dev.twitch.tv).
* YouTube - the channel's public RSS feed (no key needed) for new videos / streams. With an optional
            YouTube Data API key each new feed entry is also classified as "live", "upcoming" or a normal video.
* Bluesky - the public AppView API; Reddit, GitHub releases and any other site - their Atom / RSS feed.
* TikTok  - no official API exists. LIVE status comes from the same JSON endpoint the tiktok.com web
            player uses; it works on most hosts but TikTok can block it at any time. New TikTok videos are
            only available through an RSS bridge URL (e.g. a self-hosted RSSHub).

The keys are in .env.
The keys in the bot owner's .env are only a fallback for servers that did not set their own.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, urlparse

import aiohttp

from bot.services import webdata
from config import Config

logger = logging.getLogger("bot.streams")

FEED_PLATFORMS = ("bluesky", "reddit", "github", "rss")   # posts only, no live status, no key needed
PLATFORMS = ("twitch", "youtube", "tiktok", *FEED_PLATFORMS)
PLATFORM_NAMES = {"twitch": "Twitch", "youtube": "YouTube", "tiktok": "TikTok", "bluesky": "Bluesky", "reddit": "Reddit",
                  "github": "GitHub", "rss": "RSS"}
PLATFORM_COLORS = {"twitch": 0x9146FF, "youtube": 0xFF0000, "tiktok": 0x25F4EE, "bluesky": 0x1185FE, "reddit": 0xFF4500,
                   "github": 0x8B949E, "rss": 0xF59E0B}

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
# YouTube redirects EU visitors to a cookie consent page unless consent is already given.
YT_COOKIES = {"SOCS": "CAI", "CONSENT": "YES+1"}
TIMEOUT = aiohttp.ClientTimeout(total=15)
MAX_BODY = 3 * 1024 * 1024

_TWITCH_LOGIN = re.compile(r"^[a-z0-9_]{3,25}$")
_YT_CHANNEL = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_YT_HANDLE = re.compile(r"^@[A-Za-z0-9_.\-]{3,30}$")
_TIKTOK_USER = re.compile(r"^[a-z0-9_.]{2,24}$")
_BSKY = re.compile(r"^(?=.{4,253}$)[a-z0-9-]+(\.[a-z0-9-]+)+$")
_REDDIT = re.compile(r"^[A-Za-z0-9_]{2,21}$")
_GITHUB = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
TIKTOK_HEADERS = {"Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9",
                  "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-origin"}
TIKTOK_BLOCKED = ("A TikTok elutasítja a bot szerverének kéréseit (403), ezért az élő adás most nem látszik. "
                  "30 perc múlva újra próbálom. Az új videókhoz adj meg TikTok RSS címet a Saját kulcsoknál.")


class StreamError(Exception):
    """User-facing problem (bad account, missing credentials, platform unreachable)."""


# =============================================================================
# Data
# =============================================================================

@dataclass(frozen=True)
class LiveInfo:
    platform: str
    account: str
    live_id: str                 # changes every broadcast; used to post each stream once
    title: str
    url: str
    streamer: str
    game: str = ""
    viewers: int | None = None
    thumbnail: str | None = None
    avatar: str | None = None
    started_at: datetime | None = None


@dataclass(frozen=True)
class FeedItem:
    item_id: str
    title: str
    url: str
    author: str = ""
    thumbnail: str | None = None
    published: datetime | None = None
    kind: str = "video"          # video | live | upcoming (YouTube with an API key)


@dataclass
class Account:
    platform: str
    account: str                 # stored key: twitch login, YouTube channel id, tiktok username
    display_name: str
    avatar: str | None = None
    warning: str | None = None   # e.g. "TikTok could not be reached, saved anyway"
    extra: dict[str, Any] = field(default_factory=dict)


# =============================================================================
# Input normalisation (pure)
# =============================================================================

def _path_parts(raw: str, host_word: str) -> list[str] | None:
    value = raw.strip()
    if host_word not in value.lower():
        return None
    if not value.lower().startswith(("http://", "https://")):
        value = "https://" + value
    parsed = urlparse(value)
    if host_word not in (parsed.hostname or ""):
        return None
    return [p for p in parsed.path.split("/") if p]


def normalize_account(platform: str, raw: str) -> str:
    """Turn what a person types (name, @name, link) into the form we look up. Raises StreamError."""
    platform = (platform or "").lower().strip()
    value = (raw or "").strip()
    if platform not in PLATFORMS:
        raise StreamError("Ismeretlen platform.")
    if not value or len(value) > 200:
        raise StreamError("Adj meg egy csatornanevet vagy linket.")

    if platform == "twitch":
        parts = _path_parts(value, "twitch.tv")
        if parts is not None:
            value = parts[0] if parts else ""
        login = value.lstrip("@").lower()
        if not _TWITCH_LOGIN.match(login):
            raise StreamError("Érvénytelen Twitch név. Példa: `blackhu` vagy `https://twitch.tv/blackhu`")
        return login

    if platform == "youtube":
        parts = _path_parts(value, "youtube.com")
        if parts is not None:
            if len(parts) >= 2 and parts[0] == "channel":
                value = parts[1]
            elif parts and parts[0].startswith("@"):
                value = parts[0]
            else:
                raise StreamError("Ezt a YouTube linket nem ismerem fel. Használd a csatorna @nevét vagy a "
                                  "`youtube.com/channel/UC…` linket.")
        if _YT_CHANNEL.match(value):
            return value
        handle = value if value.startswith("@") else "@" + value
        if _YT_HANDLE.match(handle):
            return handle.lower()
        raise StreamError("Érvénytelen YouTube csatorna. Példa: `@blackhu` vagy `UC…` csatorna ID.")

    if platform == "bluesky":
        parts = _path_parts(value, "bsky.app")
        if parts is not None:
            value = parts[1] if len(parts) >= 2 and parts[0] == "profile" else ""
        handle = value.lstrip("@").lower()
        if handle and "." not in handle:
            handle += ".bsky.social"
        if not _BSKY.match(handle):
            raise StreamError("Érvénytelen Bluesky név. Példa: `nev.bsky.social`")
        return handle

    if platform == "reddit":
        parts = _path_parts(value, "reddit.com")
        name = (parts[1] if len(parts) >= 2 and parts[0] == "r" else "") if parts is not None else re.sub(r"^/?r/", "", value)
        if not _REDDIT.match(name):
            raise StreamError("Érvénytelen subreddit. Példa: `r/hungary`")
        return name.lower()

    if platform == "github":
        parts = _path_parts(value, "github.com")
        repo = "/".join(parts[:2]) if parts is not None else value
        if not _GITHUB.match(repo):
            raise StreamError("Érvénytelen GitHub tároló. Példa: `tulajdonos/projekt`")
        return repo

    if platform == "rss":
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or re.search(r"[\s<>\"']", value):
            raise StreamError("Az RSS címnek https:// linknek kell lennie.")
        return value

    parts = _path_parts(value, "tiktok.com")
    if parts is not None:
        value = parts[0] if parts else ""
    user = value.lstrip("@").lower()
    if not _TIKTOK_USER.match(user):
        raise StreamError("Érvénytelen TikTok név. Példa: `@blackhu` vagy `https://www.tiktok.com/@blackhu`")
    return user


def channel_url(platform: str, account: str) -> str:
    if platform == "twitch":
        return f"https://www.twitch.tv/{account}"
    if platform == "youtube":
        return f"https://www.youtube.com/channel/{account}" if account.startswith("UC") \
            else f"https://www.youtube.com/{account}"
    if platform == "bluesky":
        return f"https://bsky.app/profile/{account}"
    if platform == "reddit":
        return f"https://www.reddit.com/r/{account}/"
    if platform == "github":
        return f"https://github.com/{account}/releases"
    if platform == "rss":
        return account
    return f"https://www.tiktok.com/@{account}"


# =============================================================================
# Parsers (pure)
# =============================================================================

_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _safe_url(value: str | None) -> str | None:
    value = (value or "").strip()
    return value if value.startswith("https://") and len(value) <= 2000 else None


def parse_feed(xml_text: str) -> tuple[str, list[FeedItem]]:
    """Parse an Atom (YouTube) or RSS 2.0 (RSSHub etc.) feed -> (feed title, items newest first)."""
    if "<!DOCTYPE" in xml_text[:2000].upper() or "<!ENTITY" in xml_text[:5000].upper():
        raise StreamError("A hírcsatorna formátuma nem elfogadható.")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise StreamError("A hírcsatorna nem olvasható (hibás XML).") from exc

    items: list[FeedItem] = []
    if root.tag == f"{{{_NS['atom']}}}feed":
        title = (root.findtext("atom:title", "", _NS) or "").strip()
        for entry in root.findall("atom:entry", _NS):
            vid = (entry.findtext("yt:videoId", "", _NS) or entry.findtext("atom:id", "", _NS) or "").strip()
            link = next((l.get("href") for l in entry.findall("atom:link", _NS)
                         if l.get("rel", "alternate") == "alternate"), None)
            thumb = entry.find("media:group/media:thumbnail", _NS)
            if not vid or not _safe_url(link):
                continue
            items.append(FeedItem(
                item_id=vid,
                title=(entry.findtext("atom:title", "", _NS) or "").strip(),
                url=link,
                author=(entry.findtext("atom:author/atom:name", "", _NS) or title).strip(),
                thumbnail=_safe_url(thumb.get("url") if thumb is not None else None),
                published=_dt(entry.findtext("atom:published", None, _NS)),
            ))
        return title, items

    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise StreamError("Ismeretlen hírcsatorna formátum (Atom vagy RSS kell).")
    title = (channel.findtext("title") or "").strip()
    for item in channel.findall("item"):
        link = _safe_url(item.findtext("link"))
        guid = (item.findtext("guid") or link or "").strip()
        if not guid or not link:
            continue
        thumb = item.find("media:thumbnail", _NS)
        if thumb is None:
            thumb = item.find("media:content", _NS)
        enclosure = item.find("enclosure")
        image = thumb.get("url") if thumb is not None else (
            enclosure.get("url") if enclosure is not None and (enclosure.get("type") or "").startswith("image") else None)
        items.append(FeedItem(
            item_id=guid,
            title=re.sub(r"\s+", " ", item.findtext("title") or "").strip(),
            url=link,
            author=(item.findtext("author") or title).strip(),
            thumbnail=_safe_url(image),
            published=_dt(item.findtext("pubDate")),
        ))
    return title, items


def parse_twitch_streams(payload: dict[str, Any]) -> dict[str, LiveInfo]:
    """Helix /streams response -> {login: LiveInfo} for channels that are live right now."""
    out: dict[str, LiveInfo] = {}
    for s in payload.get("data") or []:
        if s.get("type") != "live" or not s.get("user_login") or not s.get("id"):
            continue
        login = str(s["user_login"]).lower()
        thumb = s.get("thumbnail_url") or ""
        if thumb:
            # cache-buster so Discord does not keep showing the first frame it ever fetched
            thumb = thumb.replace("{width}", "1280").replace("{height}", "720") + f"?t={int(time.time()) // 300}"
        out[login] = LiveInfo(
            platform="twitch", account=login, live_id=str(s["id"]),
            title=(s.get("title") or "").strip() or "Élő adás",
            url=f"https://www.twitch.tv/{login}",
            streamer=s.get("user_name") or login,
            game=s.get("game_name") or "",
            viewers=s.get("viewer_count"),
            thumbnail=_safe_url(thumb),
            started_at=_dt(s.get("started_at")),
        )
    return out


def parse_tiktok_room(username: str, payload: dict[str, Any]) -> LiveInfo | None:
    """tiktok.com api-live/user/room response -> LiveInfo when the user is live (status 2)."""
    if payload.get("statusCode") not in (0, None):
        if payload.get("statusCode") in (19881007, 10202):  # user does not exist
            raise StreamError("Nincs ilyen TikTok felhasználó.")
        raise StreamError(f"A TikTok hibát adott ({payload.get('statusCode')}).")
    data = payload.get("data") or {}
    user = data.get("user") or {}
    room = data.get("liveRoom") or {}
    if user.get("status") != 2 or not (user.get("roomId") or room.get("streamId")):
        return None
    started = room.get("startTime")
    stats = room.get("liveRoomStats") or {}
    return LiveInfo(
        platform="tiktok", account=username,
        live_id=str(user.get("roomId") or room.get("streamId")),
        title=(room.get("title") or "").strip() or "TikTok LIVE",
        url=f"https://www.tiktok.com/@{username}/live",
        streamer=user.get("nickname") or username,
        viewers=stats.get("userCount") if isinstance(stats.get("userCount"), int) else None,
        thumbnail=_safe_url(room.get("coverUrl")),
        avatar=_safe_url(user.get("avatarThumb")),
        started_at=datetime.fromtimestamp(started, tz=timezone.utc) if isinstance(started, int) and started > 0 else None,
    )


_TT_STATE = re.compile(r'<script[^>]+id="(SIGI_STATE|__UNIVERSAL_DATA_FOR_REHYDRATION__)"[^>]*>(.*?)</script>', re.S)


def parse_tiktok_page(username: str, page: str) -> LiveInfo | None:
    """tiktok.com/@user/live page -> LiveInfo. Raises StreamError when the page carries no user data."""
    for _name, raw in _TT_STATE.findall(page):
        try:
            state = json.loads(raw)
        except json.JSONDecodeError:
            continue
        info = ((state.get("LiveRoom") or {}).get("liveRoomUserInfo")
                or ((state.get("__DEFAULT_SCOPE__") or {}).get("webapp.live-detail") or {}).get("liveRoomUserInfo"))
        if isinstance(info, dict) and isinstance(info.get("user"), dict) and info["user"].get("uniqueId"):
            return parse_tiktok_room(username, {"statusCode": 0, "data": info})
    raise StreamError(TIKTOK_BLOCKED)


def parse_bluesky(payload: dict[str, Any], handle: str) -> tuple[str, list[FeedItem]]:
    """app.bsky.feed.getAuthorFeed -> (display name, own posts newest first). Reposts and replies are skipped."""
    items, name = [], handle
    for entry in payload.get("feed") or []:
        post = entry.get("post") or {}
        author, record = post.get("author") or {}, post.get("record") or {}
        uri = str(post.get("uri") or "")
        if entry.get("reason") or str(author.get("handle") or "").lower() != handle or not uri.startswith("at://") or record.get("reply"):
            continue
        name = author.get("displayName") or handle
        embed = post.get("embed") or {}
        images = (embed.get("images") or (embed.get("media") or {}).get("images") or [])
        items.append(FeedItem(
            item_id=uri, title=re.sub(r"\s+", " ", str(record.get("text") or "")).strip()[:250],
            url=f"https://bsky.app/profile/{handle}/post/{uri.rsplit('/', 1)[-1]}", author=name,
            thumbnail=_safe_url(images[0].get("fullsize")) if images else None, published=_dt(record.get("createdAt")), kind="post"))
    return name, items


def parse_youtube_kinds(payload: dict[str, Any]) -> dict[str, str]:
    """YouTube Data API videos.list -> {video_id: live|upcoming|video}."""
    kinds: dict[str, str] = {}
    for item in payload.get("items") or []:
        content = (item.get("snippet") or {}).get("liveBroadcastContent")
        kinds[str(item.get("id"))] = content if content in ("live", "upcoming") else "video"
    return kinds


def extract_youtube_channel_id(page: str) -> str | None:
    for pattern in (r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[A-Za-z0-9_-]{22})"',
                    r'"externalId":"(UC[A-Za-z0-9_-]{22})"',
                    r'"channelId":"(UC[A-Za-z0-9_-]{22})"'):
        match = re.search(pattern, page)
        if match:
            return match.group(1)
    return None


# =============================================================================
# Network
# =============================================================================

async def _read(resp: aiohttp.ClientResponse) -> bytes:
    data = await resp.content.read(MAX_BODY + 1)
    if len(data) > MAX_BODY:
        raise StreamError("Túl nagy válasz a platformtól.")
    return data


@dataclass(frozen=True)
class Creds:
    """API keys one server uses (its own, or the bot owner's .env fallback)."""
    twitch_id: str = ""
    twitch_secret: str = ""
    youtube_key: str = ""
    tiktok_rss: str = ""
    sources: tuple[tuple[str, str], ...] = ()   # (("twitch", "own"|"global"), …)

    @property
    def twitch_ready(self) -> bool:
        return bool(self.twitch_id and self.twitch_secret)

    @property
    def youtube_api(self) -> bool:
        return bool(self.youtube_key)

    @property
    def tiktok_videos(self) -> bool:
        return bool(self.tiktok_rss)

    def source(self, service: str) -> str | None:
        return dict(self.sources).get(service)


def global_creds() -> Creds:
    sources = []
    if Config.TWITCH_CLIENT_ID and Config.TWITCH_CLIENT_SECRET:
        sources.append(("twitch", "global"))
    if Config.YOUTUBE_API_KEY:
        sources.append(("youtube", "global"))
    if Config.TIKTOK_RSS_URL:
        sources.append(("tiktok", "global"))
    return Creds(Config.TWITCH_CLIENT_ID, Config.TWITCH_CLIENT_SECRET, Config.YOUTUBE_API_KEY,
                 Config.TIKTOK_RSS_URL, tuple(sources))


def merge_creds(row: dict[str, Any] | None) -> Creds:
    """A server's own keys win; anything it did not set falls back to the bot owner's .env."""
    g = global_creds()
    row = row or {}
    sources = dict(g.sources)
    tid, tsec = g.twitch_id, g.twitch_secret
    if row.get("twitch_client_id") and row.get("twitch_client_secret"):
        tid, tsec = row["twitch_client_id"], row["twitch_client_secret"]
        sources["twitch"] = "own"
    yt = g.youtube_key
    if row.get("youtube_api_key"):
        yt, sources["youtube"] = row["youtube_api_key"], "own"
    rss = g.tiktok_rss
    if row.get("tiktok_rss_url"):
        rss, sources["tiktok"] = row["tiktok_rss_url"], "own"
    return Creds(tid, tsec, yt, rss, tuple(sorted(sources.items())))


_TIKTOK_RSS = re.compile(r"^https://[A-Za-z0-9.-]+(?::\d{2,5})?/[^\s<>\"']*\{username\}[^\s<>\"']*$")


def check_rss_template(url: str) -> str:
    """Shape check of a server-provided RSS bridge URL (the host is checked again before every fetch)."""
    url = (url or "").strip()
    if len(url) > 300 or not _TIKTOK_RSS.match(url):
        raise StreamError("Az RSS címnek https://-sel kell kezdődnie és tartalmaznia kell a {username} részt.")
    return url


async def _public_host(url: str) -> None:
    """SSRF guard: a server-provided URL must never make the bot call an internal address."""
    host = urlparse(url).hostname or ""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, 443)
    except OSError as exc:
        raise StreamError("Az RSS cím domainje nem található.") from exc
    if not infos or any(not ipaddress.ip_address(i[4][0]).is_global for i in infos):
        raise StreamError("Az RSS cím belső hálózatra mutat, ez nem engedélyezett.")


class StreamFetcher:
    """Talks to the three platforms. One instance per bot; caches a Twitch app token per Client ID."""

    def __init__(self, session_getter) -> None:
        self._session_getter = session_getter
        self._own_session: aiohttp.ClientSession | None = None
        self._tokens: dict[str, tuple[str, float]] = {}
        self._token_locks: dict[str, asyncio.Lock] = {}
        self._tiktok_pause = 0.0

    def _session(self) -> aiohttp.ClientSession:
        session = self._session_getter() if self._session_getter else None
        if session is not None and not session.closed:
            return session
        if self._own_session is None or self._own_session.closed:
            self._own_session = aiohttp.ClientSession()
        return self._own_session

    async def close(self) -> None:
        if self._own_session and not self._own_session.closed:
            await self._own_session.close()

    async def _get_text(self, url: str, *, headers: dict[str, str] | None = None,
                        cookies: dict[str, str] | None = None, untrusted: bool = False) -> str:
        if untrusted:
            await _public_host(url)
        own = webdata.session() if untrusted else None   # looks every address up itself and refuses internal ones
        try:
            async with (own or self._session()).get(url, headers={"User-Agent": BROWSER_UA, **(headers or {})},
                                           cookies=cookies, timeout=TIMEOUT,
                                           allow_redirects=not untrusted) as resp:
                if resp.status == 404:
                    raise StreamError("Nem található (404).")
                if resp.status >= 400:
                    raise StreamError(f"A platform hibát adott (HTTP {resp.status}).")
                if untrusted and resp.status >= 300:
                    raise StreamError("Az RSS cím átirányít - add meg a végleges címet.")
                return (await _read(resp)).decode("utf-8", "replace")
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise StreamError("A platform nem érhető el.") from exc
        finally:
            if own is not None:
                await own.close()

    async def _get_json(self, url: str, **kwargs: Any) -> dict[str, Any]:
        text = await self._get_text(url, **kwargs)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise StreamError("A platform nem JSON választ adott (lehet, hogy blokkolja a botot).") from exc
        if not isinstance(data, dict):
            raise StreamError("Váratlan válasz a platformtól.")
        return data

    # ------------------------------------------------------------------ Twitch
    async def _twitch_auth(self, creds: Creds, force: bool = False) -> str:
        if not creds.twitch_ready:
            raise StreamError("Nincs Twitch kulcs beállítva (TWITCH_CLIENT_ID a .env fájlban).")
        lock = self._token_locks.setdefault(creds.twitch_id, asyncio.Lock())
        async with lock:
            cached = self._tokens.get(creds.twitch_id)
            if not force and cached and time.time() < cached[1] - 60:
                return cached[0]
            try:
                async with self._session().post("https://id.twitch.tv/oauth2/token", data={
                    "client_id": creds.twitch_id, "client_secret": creds.twitch_secret,
                    "grant_type": "client_credentials"}, timeout=TIMEOUT) as resp:
                    body = json.loads((await _read(resp)).decode("utf-8", "replace") or "{}")
                    if resp.status != 200 or not body.get("access_token"):
                        raise StreamError("A Twitch elutasította a Client ID / Client Secret párost.")
            except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
                raise StreamError("A Twitch nem érhető el.") from exc
            self._tokens[creds.twitch_id] = (body["access_token"], time.time() + int(body.get("expires_in") or 3600))
            return body["access_token"]

    async def _helix(self, creds: Creds, path: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        for attempt in (0, 1):
            token = await self._twitch_auth(creds, force=attempt == 1)
            try:
                async with self._session().get(f"https://api.twitch.tv/helix/{path}", params=params, timeout=TIMEOUT,
                                               headers={"Client-Id": creds.twitch_id,
                                                        "Authorization": f"Bearer {token}"}) as resp:
                    if resp.status == 401 and attempt == 0:
                        continue  # token expired or revoked: fetch a new one once
                    if resp.status >= 400:
                        raise StreamError(f"Twitch API hiba (HTTP {resp.status}).")
                    return json.loads((await _read(resp)).decode("utf-8", "replace") or "{}")
            except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
                raise StreamError("A Twitch API nem érhető el.") from exc
        raise StreamError("Twitch hitelesítés sikertelen.")

    async def twitch_users(self, creds: Creds, logins: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(logins), 100):
            data = await self._helix(creds, "users", [("login", l) for l in logins[i:i + 100]])
            for u in data.get("data") or []:
                out[str(u.get("login", "")).lower()] = u
        return out

    async def twitch_live(self, creds: Creds, logins: list[str]) -> dict[str, LiveInfo]:
        live: dict[str, LiveInfo] = {}
        for i in range(0, len(logins), 100):
            data = await self._helix(creds, "streams", [("user_login", l) for l in logins[i:i + 100]] + [("first", "100")])
            live.update(parse_twitch_streams(data))
        if live:  # avatars make the post look like the channel, not like the bot
            try:
                users = await self.twitch_users(creds, list(live))
                for login, info in list(live.items()):
                    avatar = _safe_url((users.get(login) or {}).get("profile_image_url"))
                    if avatar:
                        live[login] = LiveInfo(**{**info.__dict__, "avatar": avatar})
            except StreamError:
                pass
        return live

    async def validate_twitch(self, creds: Creds) -> None:
        self._tokens.pop(creds.twitch_id, None)
        await self._twitch_auth(creds, force=True)

    # ------------------------------------------------------------------ YouTube
    async def youtube_feed(self, channel_id: str) -> tuple[str, list[FeedItem]]:
        text = await self._get_text(f"https://www.youtube.com/feeds/videos.xml?channel_id={quote(channel_id)}")
        return parse_feed(text)

    async def youtube_kinds(self, creds: Creds, video_ids: list[str]) -> dict[str, str]:
        if not creds.youtube_api or not video_ids:
            return {}
        out: dict[str, str] = {}
        for i in range(0, len(video_ids), 50):
            ids = ",".join(quote(v) for v in video_ids[i:i + 50])
            data = await self._get_json("https://www.googleapis.com/youtube/v3/videos?part=snippet"
                                        f"&id={ids}&key={quote(creds.youtube_key)}")
            out.update(parse_youtube_kinds(data))
        return out

    async def validate_youtube(self, key: str) -> None:
        try:
            await self._get_json("https://www.googleapis.com/youtube/v3/videos?part=id&id=dQw4w9WgXcQ"
                                 f"&key={quote(key)}")
        except StreamError as exc:
            if "HTTP 400" in str(exc) or "HTTP 403" in str(exc):
                raise StreamError("A YouTube nem fogadta el a kulcsot (engedélyezd a YouTube Data API v3-at).") from exc
            raise

    async def resolve_youtube(self, creds: Creds, value: str) -> str:
        if value.startswith("UC"):
            return value
        if creds.youtube_api:
            try:
                data = await self._get_json("https://www.googleapis.com/youtube/v3/channels?part=id"
                                            f"&forHandle={quote(value)}&key={quote(creds.youtube_key)}")
                items = data.get("items") or []
                if items and _YT_CHANNEL.match(str(items[0].get("id"))):
                    return items[0]["id"]
            except StreamError:
                pass  # bad / exhausted key: fall back to the public page
        page = await self._get_text(f"https://www.youtube.com/{quote(value)}", cookies=YT_COOKIES,
                                    headers={"Accept-Language": "en-US,en;q=0.8"})
        channel_id = extract_youtube_channel_id(page)
        if not channel_id:
            raise StreamError("Nem találom ezt a YouTube csatornát. Próbáld a `youtube.com/channel/UC…` linkkel.")
        return channel_id

    # ------------------------------------------------------------------ TikTok
    async def tiktok_live(self, username: str) -> LiveInfo | None:
        url = ("https://www.tiktok.com/api-live/user/room/?aid=1988&app_language=en&app_name=tiktok_web"
               f"&browser_language=en-US&device_platform=web_pc&sourceType=54&uniqueId={quote(username)}")
        if time.time() < self._tiktok_pause:
            raise StreamError(TIKTOK_BLOCKED)
        page = f"https://www.tiktok.com/@{quote(username)}/live"
        try:
            return parse_tiktok_room(username, await self._get_json(url, headers={**TIKTOK_HEADERS, "Referer": page}))
        except StreamError as exc:
            if "Nincs ilyen" in str(exc):
                raise
        # The JSON address answers 403 to many servers; the public LIVE page holds the same data.
        try:
            return parse_tiktok_page(username, await self._get_text(page, headers={
                **TIKTOK_HEADERS, "Accept": "text/html,application/xhtml+xml"}))
        except StreamError as exc:
            if "404" in str(exc):
                raise StreamError("Nincs ilyen TikTok felhasználó.") from exc
            self._tiktok_pause = time.time() + 1800   # refused twice: asking every minute only makes it worse
            raise StreamError(TIKTOK_BLOCKED) from exc

    async def tiktok_name(self, username: str) -> str | None:
        """Official oEmbed address: tells whether the account exists even when the LIVE data is refused."""
        try:
            data = await self._get_json("https://www.tiktok.com/oembed?url=" + quote(f"https://www.tiktok.com/@{username}", safe=""))
        except StreamError:
            return None
        return str(data.get("author_name") or data.get("title") or "")[:100] or None

    async def tiktok_feed(self, template: str, username: str) -> list[FeedItem]:
        if not template:
            return []
        url = check_rss_template(template).replace("{username}", quote(username))
        _title, items = parse_feed(await self._get_text(url, untrusted=True))
        return items

    async def validate_tiktok_rss(self, template: str) -> str:
        template = check_rss_template(template)
        await _public_host(template.replace("{username}", "tiktok"))
        return template

    # ------------------------------------------------------------------ add-time validation
    async def feed(self, platform: str, account: str) -> tuple[str, list[FeedItem]]:
        """Posts of a feed platform, newest first."""
        if platform == "bluesky":
            return parse_bluesky(await self._get_json(
                "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
                f"?actor={quote(account)}&filter=posts_no_replies&limit=20"), account)
        if platform == "reddit":
            text = await self._get_text(f"https://www.reddit.com/r/{account}/new/.rss?limit=20")
        elif platform == "github":
            text = await self._get_text(f"https://github.com/{account}/releases.atom")
        else:
            text = await self._get_text(account, untrusted=True)
        title, items = parse_feed(text)
        return title, [FeedItem(**{**i.__dict__, "kind": "post"}) for i in items]

    async def resolve(self, creds: Creds, platform: str, raw: str) -> Account:
        """Validate what the user typed against the platform and return what we store."""
        value = normalize_account(platform, raw)
        if platform == "twitch":
            users = await self.twitch_users(creds, [value])
            user = users.get(value)
            if not user:
                raise StreamError(f"Nincs `{value}` nevű Twitch csatorna.")
            return Account("twitch", value, user.get("display_name") or value,
                           _safe_url(user.get("profile_image_url")))
        if platform == "youtube":
            channel_id = await self.resolve_youtube(creds, value)
            title, _items = await self.youtube_feed(channel_id)
            return Account("youtube", channel_id, title or value)
        if platform in FEED_PLATFORMS:
            title, _items = await self.feed(platform, value)
            shown = {"reddit": f"r/{value}", "github": value}.get(platform) or title or urlparse(value).hostname or value
            return Account(platform, value, shown[:100])
        try:
            info = await self.tiktok_live(value)
            return Account("tiktok", value, info.streamer if info else "@" + value, info.avatar if info else None)
        except StreamError as exc:
            if "Nincs ilyen" in str(exc):
                raise
            name = await self.tiktok_name(value)
            return Account("tiktok", value, name or "@" + value, warning=str(exc) if name else
                           "A TikTok most nem válaszolt, ezért nem tudtam ellenőrizni a nevet; elmentettem.")
