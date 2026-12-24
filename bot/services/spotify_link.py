"""Linking a member's own Spotify account (Authorization Code flow) and the few player calls we need.

The refresh token is stored encrypted with DASHBOARD_SECRET. Access tokens are only kept in memory.
Spotify's limits apply: an app in Development Mode works for at most 5 users that the bot owner adds by hand
on developer.spotify.com; anything bigger needs Spotify's Extended Quota Mode.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import time
from typing import Any
from urllib.parse import quote, urlencode

import aiohttp

from config import Config

try:
    from nacl.secret import SecretBox
except ImportError:  # pragma: no cover - PyNaCl is a requirement
    SecretBox = None  # type: ignore[assignment, misc]

logger = logging.getLogger("bot.spotify")
API = "https://api.spotify.com/v1"
TOKEN_URL = "https://accounts.spotify.com/api/token"
SCOPES = "user-read-playback-state user-modify-playback-state user-read-currently-playing user-top-read"
TIMEOUT = aiohttp.ClientTimeout(total=12)
TRACK_RE = re.compile(r"(?:open\.spotify\.com/(?:intl-[a-z]+/)?track/|spotify:track:)([A-Za-z0-9]{22})")


class SpotifyError(Exception):
    """Reason key: unlinked, premium, device, allowlist, rate, search, unavailable"""


def ready() -> bool:
    return bool(Config.SPOTIFY_CLIENT_ID and Config.SPOTIFY_CLIENT_SECRET and Config.DASHBOARD_SECRET and SecretBox)


def redirect_uri() -> str:
    return f"{Config.DASHBOARD_URL}/spotify/callback"


def authorize_url(state: str) -> str:
    return "https://accounts.spotify.com/authorize?" + urlencode({
        "client_id": Config.SPOTIFY_CLIENT_ID, "response_type": "code", "redirect_uri": redirect_uri(),
        "scope": SCOPES, "state": state, "show_dialog": "true"})


def _box() -> Any:
    return SecretBox(hashlib.sha256(Config.DASHBOARD_SECRET.encode() + b"|vantiq-spotify").digest())


def encrypt(token: str) -> str:
    return base64.urlsafe_b64encode(_box().encrypt(token.encode())).decode()


def decrypt(value: str) -> str | None:
    try:
        return _box().decrypt(base64.urlsafe_b64decode(value.encode())).decode()
    except Exception:  # noqa: BLE001 - DASHBOARD_SECRET changed: the account has to be linked again
        return None


def error_key(status: int, body: dict[str, Any]) -> str:
    error = body.get("error") if isinstance(body.get("error"), dict) else {}
    reason = str(error.get("reason") or "")
    if status == 404 or reason == "NO_ACTIVE_DEVICE":
        return "device"
    if reason == "PREMIUM_REQUIRED" or (status == 403 and "premium" in str(error.get("message", "")).lower()):
        return "premium"
    return {401: "unlinked", 403: "allowlist", 429: "rate"}.get(status, "unavailable")


class SpotifyClient:
    def __init__(self, bot: Any) -> None:
        self.bot = bot
        self._access: dict[int, tuple[str, float]] = {}

    async def _token(self, form: dict[str, str]) -> dict[str, Any]:
        basic = base64.b64encode(f"{Config.SPOTIFY_CLIENT_ID}:{Config.SPOTIFY_CLIENT_SECRET}".encode()).decode()
        try:
            async with self.bot.session.post(TOKEN_URL, data=form, headers={"Authorization": f"Basic {basic}"}, timeout=TIMEOUT) as resp:
                body = await resp.json(content_type=None)
                if resp.status != 200 or not isinstance(body, dict) or not body.get("access_token"):
                    raise SpotifyError("unlinked" if resp.status == 400 else "unavailable")
                return body
        except (aiohttp.ClientError, TimeoutError, json.JSONDecodeError) as exc:
            raise SpotifyError("unavailable") from exc

    async def link(self, user_id: int, code: str) -> str:
        """Finish the login; returns the Spotify display name."""
        body = await self._token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri()})
        if not body.get("refresh_token"):
            raise SpotifyError("unavailable")
        self._access[user_id] = (body["access_token"], time.time() + int(body.get("expires_in") or 3600))
        me = await self._request(user_id, "GET", "/me", access=body["access_token"])
        name = str((me or {}).get("display_name") or (me or {}).get("id") or "Spotify")[:80]
        await self.bot.db.execute(
            "INSERT INTO spotify_accounts (user_id, token, name, linked_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET token = excluded.token, name = excluded.name, linked_at = excluded.linked_at",
            (user_id, encrypt(body["refresh_token"]), name, int(time.time())))
        return name

    async def unlink(self, user_id: int) -> bool:
        self._access.pop(user_id, None)
        had = await self.account(user_id) is not None
        await self.bot.db.execute("DELETE FROM spotify_accounts WHERE user_id = ?", (user_id,))
        return had

    async def account(self, user_id: int) -> dict[str, Any] | None:
        return await self.bot.db.fetch_one("SELECT user_id, name, linked_at FROM spotify_accounts WHERE user_id = ?", (user_id,))

    async def access(self, user_id: int) -> str:
        cached = self._access.get(user_id)
        if cached and cached[1] > time.time() + 60:
            return cached[0]
        row = await self.bot.db.fetch_one("SELECT token FROM spotify_accounts WHERE user_id = ?", (user_id,))
        refresh = decrypt(row["token"]) if row else None
        if not refresh:
            raise SpotifyError("unlinked")
        body = await self._token({"grant_type": "refresh_token", "refresh_token": refresh})
        if body.get("refresh_token"):
            await self.bot.db.execute("UPDATE spotify_accounts SET token = ? WHERE user_id = ?", (encrypt(body["refresh_token"]), user_id))
        self._access[user_id] = (body["access_token"], time.time() + int(body.get("expires_in") or 3600))
        return body["access_token"]

    async def _request(self, user_id: int, method: str, path: str, *, access: str | None = None, **kwargs: Any) -> dict[str, Any] | None:
        token = access or await self.access(user_id)
        try:
            async with self.bot.session.request(method, API + path, headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT, **kwargs) as resp:
                raw = await resp.text()
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    body = {}   # some player endpoints answer with a plain id
                body = body if isinstance(body, dict) else {}
                if resp.status >= 400:
                    raise SpotifyError(error_key(resp.status, body))
                return None if resp.status == 204 else body
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise SpotifyError("unavailable") from exc

    # -------------------------------------------------------------- player
    async def now(self, user_id: int) -> dict[str, Any] | None:
        body = await self._request(user_id, "GET", "/me/player")
        return body if body and body.get("item") else None

    async def command(self, user_id: int, action: str, **query: Any) -> None:
        method, path = {"pause": ("PUT", "/me/player/pause"), "resume": ("PUT", "/me/player/play"), "next": ("POST", "/me/player/next"),
                        "previous": ("POST", "/me/player/previous"), "volume": ("PUT", "/me/player/volume"), "seek": ("PUT", "/me/player/seek"),
                        "shuffle": ("PUT", "/me/player/shuffle"), "repeat": ("PUT", "/me/player/repeat"),
                        "queue": ("POST", "/me/player/queue")}[action]
        await self._request(user_id, method, path + ("?" + urlencode(query) if query else ""))

    async def play(self, user_id: int, uri: str) -> None:
        await self._request(user_id, "PUT", "/me/player/play", json={"uris": [uri]})

    async def find(self, user_id: int, text: str) -> dict[str, Any]:
        match = TRACK_RE.search(text)
        if match:
            return await self._request(user_id, "GET", f"/tracks/{match.group(1)}") or {}
        body = await self._request(user_id, "GET", f"/search?type=track&limit=1&q={quote(text[:200])}")
        items = ((body or {}).get("tracks") or {}).get("items") or []
        if not items:
            raise SpotifyError("search")
        return items[0]

    async def top(self, user_id: int, span: str) -> list[dict[str, Any]]:
        body = await self._request(user_id, "GET", f"/me/top/tracks?limit=10&time_range={span}")
        return (body or {}).get("items") or []


def client(bot: Any) -> SpotifyClient:
    """One shared client, so the website and the commands use the same token cache."""
    found = getattr(bot, "_spotify_link", None)
    if not isinstance(found, SpotifyClient):
        found = bot._spotify_link = SpotifyClient(bot)
    return found
