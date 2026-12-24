"""
YouTube and yt-dlp Service for Vantiq Discord Bot.
Handles metadata extraction, text searching, and precise Spotify mirror matching.
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import os
import re
import sys
import urllib.parse
from typing import Any

import yt_dlp

from bot.music.exceptions import NoMirrorFoundError, TrackNotFoundError, YouTubeExtractionError
from bot.music.models import MusicTrack, TrackSource
from config import Config

logger = logging.getLogger("bot.music.youtube")

YOUTUBE_URL_RE = re.compile(
    r"^(https?://)?(www\.|m\.|music\.)?(youtube\.com/(watch\?.*v=|shorts/|playlist\?.*list=)|youtu\.be/)"
)

YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
}

MAX_PLAYLIST_TRACKS = 100


def is_youtube_url(url: str) -> bool:
    """
    Check if a string is a direct YouTube or YouTube Music URL (track, playlist, shorts).
    Returns False for plain search terms or non-YouTube URLs.
    """
    raw = url.strip()
    if not raw.startswith(("http://", "https://")):
        first_part = raw.split("/")[0].split("?")[0].lower()
        if first_part in YOUTUBE_HOSTS:
            raw = "https://" + raw
        else:
            return False
    try:
        p = urllib.parse.urlparse(raw)
    except Exception:
        return False
    host = p.netloc.lower()
    if ":" in host:
        host = host.split(":")[0]
    if host not in YOUTUBE_HOSTS:
        return False
    path = p.path.rstrip("/")
    qs = urllib.parse.parse_qs(p.query)
    if host == "youtu.be":
        return bool(p.path.strip("/"))
    if path in ("/watch", "watch"):
        return "v" in qs and bool(qs["v"])
    if path in ("/playlist", "playlist"):
        return "list" in qs and bool(qs["list"])
    if path.startswith("/shorts/"):
        return len(p.path.strip("/").split("/")) >= 2
    return False


def normalize_youtube_url(url: str) -> str:
    """
    Normalize YouTube and YouTube Music URLs into canonical formats using urllib.parse.
    - music.youtube.com/watch?v=ID -> https://www.youtube.com/watch?v=ID
    - music.youtube.com/watch?v=ID&list=PL -> https://www.youtube.com/watch?v=ID&list=PL
    - music.youtube.com/playlist?list=PL -> https://www.youtube.com/playlist?list=PL
    - music.youtube.com/search?q=XYZ -> XYZ (extracted query string for text search)
    - youtu.be/ID -> https://www.youtube.com/watch?v=ID
    - shorts/ID -> https://www.youtube.com/watch?v=ID
    Preserves other URLs or text searches unchanged.
    """
    raw = url.strip()
    if not raw.startswith(("http://", "https://")):
        first_part = raw.split("/")[0].split("?")[0].lower()
        if first_part in YOUTUBE_HOSTS:
            raw = "https://" + raw
        else:
            return url
    try:
        p = urllib.parse.urlparse(raw)
    except Exception:
        return url
    host = p.netloc.lower()
    if ":" in host:
        host = host.split(":")[0]
    if host not in YOUTUBE_HOSTS:
        return url
    qs = urllib.parse.parse_qs(p.query)

    # 1. Search URLs: music.youtube.com/search?q=... or youtube.com/results?search_query=...
    if p.path.rstrip("/") in ("/search", "search") and "q" in qs and qs["q"]:
        return qs["q"][0]
    if p.path.rstrip("/") in ("/results", "results") and "search_query" in qs and qs["search_query"]:
        return qs["search_query"][0]

    # 2. youtu.be/<id>
    if host == "youtu.be":
        vid_id = p.path.strip("/").split("/")[0] if p.path.strip("/") else None
        if vid_id:
            params = {"v": vid_id}
            if "list" in qs and qs["list"]:
                params["list"] = qs["list"][0]
            if "t" in qs and qs["t"]:
                params["t"] = qs["t"][0]
            return "https://www.youtube.com/watch?" + urllib.parse.urlencode(params)
        return url

    # 3. /shorts/<id>
    if p.path.startswith("/shorts/"):
        parts = [seg for seg in p.path.strip("/").split("/") if seg]
        if len(parts) >= 2:
            vid_id = parts[1]
            return f"https://www.youtube.com/watch?v={vid_id}"

    # 4. /playlist?list=...
    if p.path.rstrip("/") in ("/playlist", "playlist"):
        list_id = qs.get("list", [None])[0]
        if list_id:
            return f"https://www.youtube.com/playlist?list={list_id}"
        return "https://www.youtube.com" + p.path + ("?" + p.query if p.query else "")

    # 5. /watch?v=...
    if p.path.rstrip("/") in ("/watch", "watch"):
        vid_id = qs.get("v", [None])[0]
        if vid_id:
            params = {"v": vid_id}
            if "list" in qs and qs["list"]:
                params["list"] = qs["list"][0]
            if "t" in qs and qs["t"]:
                params["t"] = qs["t"][0]
            return "https://www.youtube.com/watch?" + urllib.parse.urlencode(params)
        return "https://www.youtube.com" + p.path + ("?" + p.query if p.query else "")

    # Canonicalize any other path on music.youtube.com or m.youtube.com to www.youtube.com
    new_parts = p._replace(scheme="https", netloc="www.youtube.com")
    return urllib.parse.urlunparse(new_parts)

MATCH_THRESHOLD = 0.80
DURATION_TOLERANCE_SECONDS = 8

PENALTY_KEYWORDS = [
    "remix",
    "slowed",
    "reverb",
    "nightcore",
    "cover",
    "karaoke",
    "live",
    "instrumental",
    "1 hour",
    "10 hour",
    "10 hours",
    "extended",
    "tribute",
    "parody",
]


class YouTubeService:
    """Service wrapping yt-dlp for extraction and mirror scoring."""

    def __init__(self) -> None:
        self.cookie_file = Config.YTDLP_COOKIE_FILE
        self.pot_provider_url = Config.YTDLP_POT_PROVIDER_BASE_URL

    def get_base_ydl_opts(self) -> dict[str, Any]:
        """Construct common yt-dlp Python API configuration dictionary."""
        opts: dict[str, Any] = {
            "format": "bestaudio/best",
            "quiet": True,
            "no_warnings": True,
            "extract_flat": "in_playlist",
            "skip_download": True,
            "default_search": "ytsearch",
            "noplaylist": True,
            "socket_timeout": 10,
            "js_runtimes": {"deno": {}, "node": {}},
        }

        if self.cookie_file and os.path.isfile(self.cookie_file):
            opts["cookiefile"] = self.cookie_file

        if self.pot_provider_url:
            opts.setdefault("extractor_args", {})["youtube"] = {
                "po_token": self.pot_provider_url
            }

        return opts

    def get_cli_args(self, target_url: str) -> list[str]:
        """Generate CLI arguments for yt-dlp playback subprocess."""
        args: list[str] = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--format",
            "bestaudio/best",
            "--no-playlist",
            "--no-warnings",
            "--quiet",
            "-o",
            "-",
            "--js-runtimes",   # YouTube needs one of them: deno comes with requirements.txt, Node.js 22 or newer works as well
            "node",
        ]

        if self.cookie_file and os.path.isfile(self.cookie_file):
            args.extend(["--cookies", self.cookie_file])

        if self.pot_provider_url:
            args.extend(["--extractor-args", f"youtube:po_token={self.pot_provider_url}"])

        args.append(target_url)
        return args

    # -------------------------------------------------------------------------
    # Extraction Methods
    # -------------------------------------------------------------------------

    async def resolve_query(self, query: str, requester_id: int | None = None) -> list[MusicTrack]:
        """Resolve a direct YouTube URL or a text search string."""
        return await asyncio.to_thread(self._sync_resolve_query, query, requester_id)

    def _sync_resolve_query(self, query: str, requester_id: int | None = None) -> list[MusicTrack]:
        query = query.strip()
        normalized_query = normalize_youtube_url(query)
        opts = self.get_base_ydl_opts()

        is_direct_url = is_youtube_url(normalized_query) or bool(YOUTUBE_URL_RE.match(normalized_query))
        if is_direct_url and "list=" in normalized_query and "watch?" not in normalized_query:
            opts["noplaylist"] = False

        search_query = normalized_query if is_direct_url else f"ytsearch1:{normalized_query}"

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(search_query, download=False)
        except Exception as exc:
            err_msg = str(exc)
            logger.error("yt-dlp kivétel a lekéréskor (%s): %s", query, err_msg)
            if "Sign in to confirm" in err_msg or "bot" in err_msg.lower():
                raise YouTubeExtractionError("YouTube bot-hitelesítési hiba. Kérjük próbáld később!")
            if "Video unavailable" in err_msg or "Private video" in err_msg:
                raise TrackNotFoundError("A videó nem érhető el vagy privát.")
            raise YouTubeExtractionError(f"Hiba a videó lekérése közben: {err_msg[:120]}")

        if not info:
            raise TrackNotFoundError(f"Nem található találat: '{query}'")

        entries: list[dict[str, Any]] = []
        playlist_title: str | None = None
        if "entries" in info:
            entries = [e for e in info["entries"] if e]
            playlist_title = info.get("title")
        else:
            entries = [info]

        if not entries:
            raise TrackNotFoundError(f"Nem található találat: '{query}'")

        # Cap playlist entries to prevent runaway queues
        entries = entries[:MAX_PLAYLIST_TRACKS]

        tracks: list[MusicTrack] = []
        for entry in entries:
            url = entry.get("webpage_url") or entry.get("url")
            if not url or not url.startswith("http"):
                vid_id = entry.get("id")
                url = f"https://www.youtube.com/watch?v={vid_id}" if vid_id else None

            duration_s = entry.get("duration") or 0
            duration_ms = int(duration_s * 1000)

            title = entry.get("title", "Ismeretlen videó")
            author = entry.get("uploader") or entry.get("channel") or "YouTube"
            thumbnail = entry.get("thumbnail")

            tracks.append(
                MusicTrack(
                    title=title,
                    author=author,
                    webpage_url=url,
                    playback_url=url,
                    artwork=thumbnail,
                    duration_ms=duration_ms,
                    requester_id=requester_id,
                    source=TrackSource.YOUTUBE if is_direct_url else TrackSource.SEARCH,
                    collection_name=playlist_title if len(entries) > 1 else None,
                )
            )

        return tracks

    # -------------------------------------------------------------------------
    # Spotify Mirror Matching
    # -------------------------------------------------------------------------

    async def find_spotify_mirror(self, spotify_track: MusicTrack) -> MusicTrack:
        """Find a verified YouTube mirror for a Spotify track with candidate scoring."""
        matched = await asyncio.to_thread(self._sync_find_spotify_mirror, spotify_track)
        if not matched:
            raise NoMirrorFoundError(
                f"⚠️ Nincs elérhető megfelelő YouTube-mirror ehhez a Spotify számhoz: {spotify_track.display_title}"
            )
        return matched

    def _sync_find_spotify_mirror(self, spotify_track: MusicTrack) -> MusicTrack | None:
        opts = self.get_base_ydl_opts()
        opts["noplaylist"] = True

        candidates: list[dict[str, Any]] = []

        # 1. Search with ISRC if available
        if spotify_track.isrc:
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(f"ytsearch10:{spotify_track.isrc}", download=False)
                    if info and "entries" in info:
                        candidates.extend([e for e in info["entries"] if e])
            except Exception as exc:
                logger.debug("ISRC keresés sikertelen (%s): %s", spotify_track.isrc, exc)

        # 2. Search with "<artist> <title>"
        search_term = f"{spotify_track.author} {spotify_track.title}".strip()
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch10:{search_term}", download=False)
                if info and "entries" in info:
                    candidates.extend([e for e in info["entries"] if e])
        except Exception as exc:
            logger.warning("YouTube mirror keresési hiba (%s): %s", search_term, exc)

        if not candidates:
            return None

        # Deduplicate candidates by ID
        seen_ids: set[str] = set()
        unique_candidates: list[dict[str, Any]] = []
        for c in candidates:
            cid = c.get("id")
            if cid and cid not in seen_ids:
                seen_ids.add(cid)
                unique_candidates.append(c)

        # Score all candidates
        best_candidate: dict[str, Any] | None = None
        best_score = -1.0

        for candidate in unique_candidates:
            score = self._score_candidate(spotify_track, candidate)
            logger.debug(
                "Mirror jelölt: '%s' (%s) -> pontszám: %.2f",
                candidate.get("title"),
                candidate.get("uploader"),
                score,
            )
            if score > best_score:
                best_score = score
                best_candidate = candidate

        logger.info(
            "Legjobb YouTube mirror '%s' -> '%s' (pont: %.2f, küszöb: %.2f)",
            spotify_track.display_title,
            best_candidate.get("title") if best_candidate else "Nincs",
            best_score,
            MATCH_THRESHOLD,
        )

        if best_score < MATCH_THRESHOLD or not best_candidate:
            return None

        vid_id = best_candidate.get("id")
        yt_url = (
            best_candidate.get("webpage_url")
            or best_candidate.get("url")
            or f"https://www.youtube.com/watch?v={vid_id}"
        )

        # Construct matched track while preserving Spotify artwork and metadata
        return MusicTrack(
            title=spotify_track.title,
            author=spotify_track.author,
            webpage_url=yt_url,
            playback_url=yt_url,
            artwork=spotify_track.artwork or best_candidate.get("thumbnail"),
            duration_ms=spotify_track.duration_ms or int((best_candidate.get("duration") or 0) * 1000),
            requester_id=spotify_track.requester_id,
            source=TrackSource.SPOTIFY,
            spotify_url=spotify_track.spotify_url,
            isrc=spotify_track.isrc,
        )

    def _score_candidate(self, spotify_track: MusicTrack, candidate: dict[str, Any]) -> float:
        """
        Calculate similarity score between 0.0 and 1.0+ for a YouTube video candidate.
        """
        cand_title = (candidate.get("title") or "").lower()
        cand_uploader = (candidate.get("uploader") or candidate.get("channel") or "").lower()
        cand_duration = candidate.get("duration") or 0

        target_title = spotify_track.title.lower()
        target_author = spotify_track.author.lower()
        target_duration = spotify_track.duration_seconds

        score = 0.0

        # 1. Title Similarity (0.0 to 0.45)
        # Strip generic noise like "(Official Audio)" before comparing
        clean_cand_title = re.sub(r"[\(\[\{].*?[\)\]\}]", "", cand_title).strip()
        clean_target_title = re.sub(r"[\(\[\{].*?[\)\]\}]", "", target_title).strip()
        title_ratio = difflib.SequenceMatcher(None, clean_target_title, clean_cand_title).ratio()
        score += title_ratio * 0.45

        # 2. Artist Similarity (0.0 to 0.25)
        if target_author in cand_title or target_author in cand_uploader:
            score += 0.25
        else:
            # Check individual artist names if comma separated
            sub_artists = [a.strip() for a in target_author.split(",") if a.strip()]
            matched_subs = sum(1 for a in sub_artists if a in cand_title or a in cand_uploader)
            if sub_artists:
                score += (matched_subs / len(sub_artists)) * 0.20

        # 3. Duration Match (0.0 to 0.25)
        if target_duration > 0 and cand_duration > 0:
            diff = abs(cand_duration - target_duration)
            if diff <= 3:
                score += 0.25
            elif diff <= DURATION_TOLERANCE_SECONDS:
                score += 0.20
            elif diff <= 15:
                score += 0.05
            else:
                score -= 0.25  # Duration mismatch penalty

        # 4. Official Channel & Audio Bonuses (0.0 to 0.25)
        if cand_uploader.endswith("- topic"):
            score += 0.20  # YouTube Music auto-generated topic channel
        elif "vevo" in cand_uploader or "official" in cand_uploader:
            score += 0.12

        if "official audio" in cand_title:
            score += 0.10
        elif "official music video" in cand_title or "official video" in cand_title:
            score += 0.06

        # 5. Penalties for unwanted versions (-0.35 each)
        for keyword in PENALTY_KEYWORDS:
            if keyword in cand_title and keyword not in target_title:
                score -= 0.35

        return max(0.0, score)
