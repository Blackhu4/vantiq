"""
Spotify Metadata Service for Vantiq Discord Bot.
Fetches tracks, albums, and playlists via Spotify Web API with oEmbed fallback.
Does NOT manage playback or Spotify Connect.
"""

from __future__ import annotations

import base64
import html
import json
import logging
import re
import time
from typing import Any

import aiohttp

from bot.music.exceptions import SpotifyError
from bot.music.models import MusicTrack, TrackSource

logger = logging.getLogger("bot.music.spotify")

SPOTIFY_URL_RE = re.compile(
    r"(?:https?://open\.spotify\.com/(?:intl-[a-zA-Z0-9_-]+/)?(track|album|playlist)/|spotify:(track|album|playlist):)([a-zA-Z0-9]+)"
)

# Safety limit for albums/playlists to prevent queue abuse
MAX_SPOTIFY_COLLECTION_TRACKS = 100


class SpotifyClient:
    """Async Spotify metadata resolver using Client Credentials flow with oEmbed/HTML fallback."""

    def __init__(self, client_id: str, client_secret: str) -> None:
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()

        self._session: aiohttp.ClientSession | None = None
        self._token: str | None = None
        self._token_expires_at: float = 0.0

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            ssl_ctx = None
            try:
                import certifi
                import ssl
                ssl_ctx = ssl.create_default_context(cafile=certifi.where())
            except Exception:
                pass

            connector = aiohttp.TCPConnector(ssl=ssl_ctx) if ssl_ctx else None
            self._session = aiohttp.ClientSession(
                connector=connector,
                headers={"User-Agent": "VantiqMusicBot/2.0 (Compatible; DiscordBot)"}
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _ensure_token(self) -> bool:
        """Fetch or refresh Client Credentials access token."""
        if not self.is_configured:
            return False

        if self._token and time.time() < self._token_expires_at:
            return True

        session = await self._get_session()
        auth_bytes = f"{self.client_id}:{self.client_secret}".encode("utf-8")
        auth_header = base64.b64encode(auth_bytes).decode("ascii")

        headers = {
            "Authorization": f"Basic {auth_header}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        data = {"grant_type": "client_credentials"}

        try:
            async with session.post(
                "https://accounts.spotify.com/api/token",
                headers=headers,
                data=data,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    logger.warning("Spotify token hiba: HTTP %d (%s)", resp.status, text)
                    return False
                body = await resp.json()
                self._token = body.get("access_token")
                expires_in = body.get("expires_in", 3600)
                self._token_expires_at = time.time() + expires_in - 60
                logger.info("Spotify Client Credentials token sikeresen frissítve.")
                return True
        except Exception as exc:
            logger.warning("Spotify token lekérés kivétel: %s", exc)
            return False

    @staticmethod
    def parse_url(query: str) -> tuple[str, str] | None:
        """
        Parse Spotify query. Returns (item_type, item_id) where item_type
        is 'track', 'album', or 'playlist', or None if not a Spotify URL.
        """
        match = SPOTIFY_URL_RE.search(query.strip())
        if not match:
            return None
        item_type = match.group(1) or match.group(2)
        item_id = match.group(3)
        return item_type, item_id

    # -------------------------------------------------------------------------
    # Track Metadata
    # -------------------------------------------------------------------------

    async def get_track(self, track_id: str, requester_id: int | None = None) -> MusicTrack:
        """Retrieve metadata for a single Spotify track."""
        if await self._ensure_token():
            try:
                return await self._get_track_api(track_id, requester_id)
            except Exception as exc:
                logger.warning("Spotify Web API get_track(%s) sikertelen: %s. Fallback megkísérlése...", track_id, exc)

        # Fallback to public metadata
        return await self._get_track_fallback(track_id, requester_id)

    async def _get_track_api(self, track_id: str, requester_id: int | None = None) -> MusicTrack:
        session = await self._get_session()
        headers = {"Authorization": f"Bearer {self._token}"}
        url = f"https://api.spotify.com/v1/tracks/{track_id}"

        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as resp:
            if resp.status != 200:
                raise SpotifyError(f"Spotify Web API HTTP {resp.status}")

            data = await resp.json()
            title = data.get("name", "Ismeretlen szám")
            artists = [a.get("name", "") for a in data.get("artists", []) if a.get("name")]
            author = ", ".join(artists) if artists else "Ismeretlen előadó"
            duration_ms = data.get("duration_ms", 0)
            isrc = data.get("external_ids", {}).get("isrc")
            spotify_url = data.get("external_urls", {}).get("spotify", f"https://open.spotify.com/track/{track_id}")

            artwork = None
            album_images = data.get("album", {}).get("images", [])
            if album_images:
                artwork = album_images[0].get("url")

            return MusicTrack(
                title=title,
                author=author,
                webpage_url=None,  # to be resolved to YouTube mirror
                playback_url=None,
                artwork=artwork,
                duration_ms=duration_ms,
                requester_id=requester_id,
                source=TrackSource.SPOTIFY,
                spotify_url=spotify_url,
                isrc=isrc,
            )

    async def _get_track_fallback(self, track_id: str, requester_id: int | None = None) -> MusicTrack:
        """
        Public metadata fallback via Next.js state JSON, oEmbed, and embed HTML.
        Validates title, artist, and duration; does NOT guess values.
        """
        session = await self._get_session()
        spotify_url = f"https://open.spotify.com/track/{track_id}"
        artwork = None
        title = None
        author = None
        duration_ms = 0

        # 1. Try oEmbed for quick thumbnail & title
        oembed_url = f"https://open.spotify.com/oembed?url={spotify_url}"
        try:
            async with session.get(oembed_url, timeout=aiohttp.ClientTimeout(total=6)) as resp:
                if resp.status == 200:
                    oe = await resp.json()
                    title = oe.get("title")
                    artwork = oe.get("thumbnail_url")
        except Exception as exc:
            logger.debug("Spotify oEmbed hiba: %s", exc)

        # 2. Try Embed Page HTML to extract Next.js state JSON or schema.org data
        embed_url = f"https://open.spotify.com/embed/track/{track_id}"
        try:
            async with session.get(embed_url, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                if resp.status == 200:
                    html_content = await resp.text()

                    # 2a. Next.js state JSON
                    json_match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html_content)
                    if not json_match:
                        json_match = re.search(r'<script[^>]*>(\{"props":.*?\})</script>', html_content)

                    if json_match:
                        try:
                            state_data = json.loads(json_match.group(1))
                            entity = (
                                state_data.get("props", {})
                                .get("pageProps", {})
                                .get("state", {})
                                .get("data", {})
                                .get("entity", {})
                            )
                            if entity:
                                ent_name = entity.get("name") or entity.get("title")
                                if ent_name:
                                    title = ent_name
                                artist_objs = entity.get("artists", [])
                                if artist_objs:
                                    author = ", ".join(
                                        a.get("name", "") for a in artist_objs if a.get("name")
                                    )
                                elif entity.get("subtitle"):
                                    author = entity.get("subtitle")

                                dur = entity.get("duration") or entity.get("duration_ms") or entity.get("durationMs")
                                if dur and isinstance(dur, (int, float)):
                                    duration_ms = int(dur)

                                if not artwork:
                                    vis_images = entity.get("visualIdentity", {}).get("image", [])
                                    if vis_images and isinstance(vis_images, list):
                                        artwork = vis_images[0].get("url")
                        except Exception as json_err:
                            logger.debug("Spotify Next.js JSON parse hiba: %s", json_err)

                    # 2b. Schema.org ISO duration fallback
                    if duration_ms <= 0:
                        iso_match = re.search(r'"duration"\s*:\s*"PT(?:(\d+)M)?(?:(\d+)S)?"', html_content)
                        if iso_match:
                            mins = int(iso_match.group(1) or 0)
                            secs = int(iso_match.group(2) or 0)
                            duration_ms = (mins * 60 + secs) * 1000

                    # 2c. Meta tags fallback
                    if not title:
                        title_match = re.search(r'<meta property="og:title" content="([^"]+)"', html_content)
                        if title_match:
                            title = html.unescape(title_match.group(1))

                    if not author:
                        desc_match = re.search(r'<meta property="og:description" content="([^"]+)"', html_content)
                        if desc_match:
                            desc_text = html.unescape(desc_match.group(1))
                            parts = desc_text.split("·")
                            if len(parts) >= 2:
                                author = parts[0].strip()
        except Exception as exc:
            logger.debug("Spotify embed HTML scraping hiba: %s", exc)

        # Check requirement 7: if not enough reliable metadata for matching, reject!
        if not title or not author or duration_ms <= 0:
            raise SpotifyError(
                "Nem sikerült elegendő megbízható metaadatot lekérni a Spotify számhoz (cím, előadó vagy hossz hiányzik)."
            )

        return MusicTrack(
            title=title,
            author=author,
            webpage_url=None,
            playback_url=None,
            artwork=artwork,
            duration_ms=duration_ms,
            requester_id=requester_id,
            source=TrackSource.SPOTIFY,
            spotify_url=spotify_url,
            isrc=None,
        )

    # -------------------------------------------------------------------------
    # Album Metadata
    # -------------------------------------------------------------------------

    async def get_album_tracks(self, album_id: str, requester_id: int | None = None) -> list[MusicTrack]:
        """Fetch all tracks in a Spotify album."""
        if await self._ensure_token():
            try:
                return await self._get_album_tracks_api(album_id, requester_id)
            except Exception as exc:
                logger.warning("Spotify Web API get_album_tracks(%s) hiba: %s. Fallback megkísérlése...", album_id, exc)

        return await self._get_collection_fallback("album", album_id, requester_id)

    async def _get_album_tracks_api(self, album_id: str, requester_id: int | None = None) -> list[MusicTrack]:
        session = await self._get_session()
        headers = {"Authorization": f"Bearer {self._token}"}
        url = f"https://api.spotify.com/v1/albums/{album_id}"

        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status != 200:
                raise SpotifyError(f"Spotify Album lekérés hiba: HTTP {resp.status}")

            data = await resp.json()
            album_images = data.get("images", [])
            artwork = album_images[0].get("url") if album_images else None

            tracks_data = data.get("tracks", {})
            items = list(tracks_data.get("items", []))
            next_url = tracks_data.get("next")

            # Pagination up to MAX_SPOTIFY_COLLECTION_TRACKS
            while next_url and len(items) < MAX_SPOTIFY_COLLECTION_TRACKS:
                async with session.get(next_url, headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as next_resp:
                    if next_resp.status != 200:
                        break
                    next_data = await next_resp.json()
                    items.extend(next_data.get("items", []))
                    next_url = next_data.get("next")

            items = items[:MAX_SPOTIFY_COLLECTION_TRACKS]
            tracks: list[MusicTrack] = []

            for item in items:
                t_id = item.get("id")
                t_name = item.get("name", "Ismeretlen szám")
                artists = [a.get("name", "") for a in item.get("artists", []) if a.get("name")]
                t_author = ", ".join(artists) if artists else "Ismeretlen előadó"
                dur = item.get("duration_ms", 0)
                s_url = item.get("external_urls", {}).get("spotify", f"https://open.spotify.com/track/{t_id}")

                tracks.append(
                    MusicTrack(
                        title=t_name,
                        author=t_author,
                        webpage_url=None,
                        playback_url=None,
                        artwork=artwork,
                        duration_ms=dur,
                        requester_id=requester_id,
                        source=TrackSource.SPOTIFY,
                        spotify_url=s_url,
                        isrc=None,
                    )
                )

            return tracks

    # -------------------------------------------------------------------------
    # Playlist Metadata
    # -------------------------------------------------------------------------

    async def get_playlist_tracks(self, playlist_id: str, requester_id: int | None = None) -> list[MusicTrack]:
        """Fetch tracks in a Spotify playlist with pagination."""
        if await self._ensure_token():
            try:
                return await self._get_playlist_tracks_api(playlist_id, requester_id)
            except Exception as exc:
                logger.warning("Spotify Web API get_playlist_tracks(%s) hiba: %s. Fallback megkísérlése...", playlist_id, exc)

        return await self._get_collection_fallback("playlist", playlist_id, requester_id)

    async def _get_playlist_tracks_api(self, playlist_id: str, requester_id: int | None = None) -> list[MusicTrack]:
        session = await self._get_session()
        headers = {"Authorization": f"Bearer {self._token}"}
        url = f"https://api.spotify.com/v1/playlists/{playlist_id}"

        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status != 200:
                raise SpotifyError(f"Spotify Playlist lekérés hiba: HTTP {resp.status}")

            data = await resp.json()
            playlist_tracks = data.get("tracks", {})
            items = list(playlist_tracks.get("items", []))
            next_url = playlist_tracks.get("next")

            # Pagination up to MAX_SPOTIFY_COLLECTION_TRACKS
            while next_url and len(items) < MAX_SPOTIFY_COLLECTION_TRACKS:
                async with session.get(next_url, headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as next_resp:
                    if next_resp.status != 200:
                        break
                    next_data = await next_resp.json()
                    items.extend(next_data.get("items", []))
                    next_url = next_data.get("next")

            items = items[:MAX_SPOTIFY_COLLECTION_TRACKS]
            tracks: list[MusicTrack] = []

            for item in items:
                track_obj = item.get("track")
                if not track_obj or track_obj.get("is_local"):
                    continue

                t_id = track_obj.get("id")
                t_name = track_obj.get("name", "Ismeretlen szám")
                artists = [a.get("name", "") for a in track_obj.get("artists", []) if a.get("name")]
                t_author = ", ".join(artists) if artists else "Ismeretlen előadó"
                dur = track_obj.get("duration_ms", 0)
                isrc = track_obj.get("external_ids", {}).get("isrc")
                s_url = track_obj.get("external_urls", {}).get("spotify", f"https://open.spotify.com/track/{t_id}")

                artwork = None
                album_imgs = track_obj.get("album", {}).get("images", [])
                if album_imgs:
                    artwork = album_imgs[0].get("url")

                tracks.append(
                    MusicTrack(
                        title=t_name,
                        author=t_author,
                        webpage_url=None,
                        playback_url=None,
                        artwork=artwork,
                        duration_ms=dur,
                        requester_id=requester_id,
                        source=TrackSource.SPOTIFY,
                        spotify_url=s_url,
                        isrc=isrc,
                    )
                )

            return tracks

    async def _get_collection_fallback(
        self, item_type: str, item_id: str, requester_id: int | None = None
    ) -> list[MusicTrack]:
        """Fallback metadata scraping for Spotify album or playlist."""
        session = await self._get_session()
        embed_url = f"https://open.spotify.com/embed/{item_type}/{item_id}"

        async with session.get(embed_url, timeout=aiohttp.ClientTimeout(total=8)) as resp:
            if resp.status != 200:
                raise SpotifyError(f"Spotify {item_type.capitalize()} lekérési hiba: HTTP {resp.status}")

            html_content = await resp.text()
            json_match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html_content)
            if not json_match:
                json_match = re.search(r'<script[^>]*>(\{"props":.*?\})</script>', html_content)

            if not json_match:
                raise SpotifyError(f"Nem sikerült beolvasni a Spotify {item_type} adatait.")

            try:
                state_data = json.loads(json_match.group(1))
                entity = (
                    state_data.get("props", {})
                    .get("pageProps", {})
                    .get("state", {})
                    .get("data", {})
                    .get("entity", {})
                )
            except Exception as e:
                raise SpotifyError(f"Hiba a Spotify {item_type} feldolgozásakor: {e}")

            default_artist = entity.get("subtitle") or entity.get("name") or "Ismeretlen előadó"
            artwork = None
            vis_images = entity.get("visualIdentity", {}).get("image", [])
            if vis_images and isinstance(vis_images, list):
                artwork = vis_images[0].get("url")

            raw_tracks = entity.get("trackList", [])[:MAX_SPOTIFY_COLLECTION_TRACKS]
            if not raw_tracks:
                raise SpotifyError(f"A Spotify {item_type} üres vagy nem tartalmaz elérhető zeneszámot.")

            tracks: list[MusicTrack] = []
            for item in raw_tracks:
                title = item.get("title") or item.get("name")
                if not title:
                    continue

                artists = item.get("artists", [])
                if artists:
                    author = ", ".join(a.get("name", "") for a in artists if a.get("name"))
                else:
                    author = item.get("subtitle") or default_artist

                dur = item.get("duration") or item.get("duration_ms") or 0
                uri = item.get("uri", "")
                t_id = uri.split(":")[-1] if uri else ""
                s_url = f"https://open.spotify.com/track/{t_id}" if t_id else f"https://open.spotify.com/{item_type}/{item_id}"

                tracks.append(
                    MusicTrack(
                        title=title,
                        author=author,
                        webpage_url=None,
                        playback_url=None,
                        artwork=artwork,
                        duration_ms=int(dur),
                        requester_id=requester_id,
                        source=TrackSource.SPOTIFY,
                        spotify_url=s_url,
                        isrc=None,
                    )
                )

            return tracks
