"""
Unified Source Resolver for Vantiq Discord Bot.
Dispatches user queries across Spotify metadata and YouTube search / direct links.
"""

from __future__ import annotations

import logging

from bot.music.exceptions import TrackNotFoundError
from bot.music.models import MusicTrack, TrackSource
from bot.music.spotify import SpotifyClient
from bot.music.youtube import YouTubeService

logger = logging.getLogger("bot.music.resolver")


class SourceResolver:
    """Dispatches queries to appropriate services and returns standardized MusicTrack models."""

    def __init__(self, youtube_service: YouTubeService, spotify_client: SpotifyClient) -> None:
        self.youtube = youtube_service
        self.spotify = spotify_client

    async def resolve(
        self,
        query: str,
        requester_id: int | None = None,
    ) -> tuple[list[MusicTrack], str | None]:
        """
        Resolve user input into a list of MusicTracks.
        Returns (tracks, collection_title_if_any).
        """
        query = query.strip()
        if not query:
            raise TrackNotFoundError("Üres keresési kifejezés.")

        # 1. Check for Spotify URL
        spotify_info = self.spotify.parse_url(query)
        if spotify_info:
            item_type, item_id = spotify_info
            logger.info("Spotify URL felismerve: típus=%s, id=%s", item_type, item_id)

            if item_type == "track":
                spotify_track = await self.spotify.get_track(item_id, requester_id)
                # Resolve mirror immediately for single track
                mirrored_track = await self.youtube.find_spotify_mirror(spotify_track)
                return [mirrored_track], None

            elif item_type == "album":
                album_tracks = await self.spotify.get_album_tracks(item_id, requester_id)
                if not album_tracks:
                    raise TrackNotFoundError("Nem találhatók zeneszámok ebben a Spotify albumban.")
                # Pre-resolve mirror for the first track so playback starts immediately
                try:
                    album_tracks[0] = await self.youtube.find_spotify_mirror(album_tracks[0])
                except Exception as exc:
                    logger.warning("Első album szám YouTube mirror hiba: %s", exc)
                return album_tracks, f"Spotify Album ({len(album_tracks)} szám)"

            elif item_type == "playlist":
                playlist_tracks = await self.spotify.get_playlist_tracks(item_id, requester_id)
                if not playlist_tracks:
                    raise TrackNotFoundError("Nem találhatók zeneszámok ebben a Spotify lejátszási listában.")
                # Pre-resolve mirror for the first track so playback starts immediately
                try:
                    playlist_tracks[0] = await self.youtube.find_spotify_mirror(playlist_tracks[0])
                except Exception as exc:
                    logger.warning("Első playlist szám YouTube mirror hiba: %s", exc)
                return playlist_tracks, f"Spotify Lejátszási Lista ({len(playlist_tracks)} szám)"

        # 2. YouTube direct URL or text search
        tracks = await self.youtube.resolve_query(query, requester_id)
        if not tracks:
            raise TrackNotFoundError(f"Nem található találat: '{query}'")

        collection_name = None
        if len(tracks) > 1:
            if tracks[0].collection_name:
                collection_name = f"{tracks[0].collection_name} ({len(tracks)} videó)"
            else:
                collection_name = f"YouTube Lejátszási Lista ({len(tracks)} videó)"

        return tracks, collection_name
