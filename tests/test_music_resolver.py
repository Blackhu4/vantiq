"""
Integration and Resolver Test Suite for Vantiq Music Engine.
Validates SourceResolver with YouTube search, Spotify tracks/albums/playlists, and autoplay.
"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.music.exceptions import NoMirrorFoundError, TrackNotFoundError
from bot.music.models import MusicTrack, TrackSource
from bot.music.player import GuildMusicPlayer
from bot.music.resolver import SourceResolver
from bot.music.spotify import SpotifyClient
from bot.music.youtube import YouTubeService


class TestSourceResolverIntegration(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.yt = YouTubeService()
        self.sp = SpotifyClient("fake_id", "fake_secret")
        self.resolver = SourceResolver(self.yt, self.sp)

    async def test_resolve_text_search(self) -> None:
        mock_track = MusicTrack(
            title="3korty",
            author="Azahriah",
            webpage_url="https://www.youtube.com/watch?v=mock1",
            playback_url="https://www.youtube.com/watch?v=mock1",
            artwork="https://art.jpg",
            duration_ms=180000,
            requester_id=123,
            source=TrackSource.SEARCH,
        )

        with patch.object(self.yt, "resolve_query", new_callable=AsyncMock) as mock_resolve:
            mock_resolve.return_value = [mock_track]

            tracks, collection = await self.resolver.resolve("Azahriah 3korty", requester_id=123)
            self.assertEqual(len(tracks), 1)
            self.assertEqual(tracks[0].display_title, "Azahriah - 3korty")
            self.assertIsNone(collection)

    async def test_resolve_direct_youtube_url(self) -> None:
        mock_track = MusicTrack(
            title="Azahriah - 3korty (Official Video)",
            author="Azahriah",
            webpage_url="https://www.youtube.com/watch?v=OuMq5pSVVwU",
            playback_url="https://www.youtube.com/watch?v=OuMq5pSVVwU",
            artwork=None,
            duration_ms=185000,
            requester_id=123,
            source=TrackSource.YOUTUBE,
        )

        with patch.object(self.yt, "resolve_query", new_callable=AsyncMock) as mock_resolve:
            mock_resolve.return_value = [mock_track]

            tracks, collection = await self.resolver.resolve(
                "https://www.youtube.com/watch?v=OuMq5pSVVwU", requester_id=123
            )
            self.assertEqual(len(tracks), 1)
            self.assertEqual(tracks[0].webpage_url, "https://www.youtube.com/watch?v=OuMq5pSVVwU")

    async def test_resolve_spotify_track_with_mirror(self) -> None:
        spotify_raw = MusicTrack(
            title="3korty",
            author="Azahriah",
            webpage_url=None,
            playback_url=None,
            artwork="https://spotify.com/3korty.jpg",
            duration_ms=180000,
            requester_id=456,
            source=TrackSource.SPOTIFY,
            spotify_url="https://open.spotify.com/track/abc",
        )

        mirrored = MusicTrack(
            title="3korty",
            author="Azahriah",
            webpage_url="https://youtube.com/watch?v=mirror123",
            playback_url="https://youtube.com/watch?v=mirror123",
            artwork="https://spotify.com/3korty.jpg",  # Preserves Spotify artwork!
            duration_ms=180000,
            requester_id=456,
            source=TrackSource.SPOTIFY,
            spotify_url="https://open.spotify.com/track/abc",
        )

        with patch.object(self.sp, "get_track", new_callable=AsyncMock) as mock_get_track, patch.object(
            self.yt, "find_spotify_mirror", new_callable=AsyncMock
        ) as mock_find_mirror:

            mock_get_track.return_value = spotify_raw
            mock_find_mirror.return_value = mirrored

            tracks, collection = await self.resolver.resolve("https://open.spotify.com/track/abc", requester_id=456)
            self.assertEqual(len(tracks), 1)
            self.assertEqual(tracks[0].source, TrackSource.SPOTIFY)
            self.assertEqual(tracks[0].playback_url, "https://youtube.com/watch?v=mirror123")
            self.assertEqual(tracks[0].artwork, "https://spotify.com/3korty.jpg")

    async def test_resolve_spotify_album(self) -> None:
        album_tracks = [
            MusicTrack(f"Track {i}", "Artist", None, None, "art.jpg", 120000, 1, TrackSource.SPOTIFY)
            for i in range(5)
        ]

        mirrored_first = MusicTrack(
            "Track 0", "Artist", "http://yt0", "http://yt0", "art.jpg", 120000, 1, TrackSource.SPOTIFY
        )

        with patch.object(self.sp, "get_album_tracks", new_callable=AsyncMock) as mock_album, patch.object(
            self.yt, "find_spotify_mirror", new_callable=AsyncMock
        ) as mock_mirror:

            mock_album.return_value = album_tracks
            mock_mirror.return_value = mirrored_first

            tracks, collection = await self.resolver.resolve("https://open.spotify.com/album/xyz", requester_id=1)
            self.assertEqual(len(tracks), 5)
            self.assertIn("Spotify Album", collection)
            # First track pre-mirrored
            self.assertEqual(tracks[0].playback_url, "http://yt0")

    async def test_resolve_spotify_playlist(self) -> None:
        playlist_tracks = [
            MusicTrack(f"Playlist Song {i}", "Artist", None, None, "art.jpg", 150000, 1, TrackSource.SPOTIFY)
            for i in range(10)
        ]

        with patch.object(self.sp, "get_playlist_tracks", new_callable=AsyncMock) as mock_pl, patch.object(
            self.yt, "find_spotify_mirror", new_callable=AsyncMock
        ) as mock_mirror:

            mock_pl.return_value = playlist_tracks
            mock_mirror.side_effect = lambda t: t

            tracks, collection = await self.resolver.resolve("https://open.spotify.com/playlist/pl123", requester_id=1)
            self.assertEqual(len(tracks), 10)
            self.assertIn("Spotify Lejátszási Lista", collection)


class TestPlayerAutoplay(unittest.IsolatedAsyncioTestCase):
    async def test_find_autoplay_track(self) -> None:
        bot = MagicMock()
        yt = YouTubeService()
        sp = SpotifyClient("", "")
        player = GuildMusicPlayer(bot, 100, yt, sp)

        curr = MusicTrack("Blinding Lights", "The Weeknd", "http://yt1", "http://yt1", None, 200000, 1, TrackSource.YOUTUBE)
        player.current_track = curr

        candidate1 = MusicTrack("Blinding Lights", "The Weeknd", "http://yt1", "http://yt1", None, 200000, 1, TrackSource.YOUTUBE)
        candidate2 = MusicTrack("Save Your Tears", "The Weeknd", "http://yt2", "http://yt2", None, 215000, 1, TrackSource.YOUTUBE)

        with patch.object(yt, "resolve_query", new_callable=AsyncMock) as mock_res:
            mock_res.return_value = [candidate1, candidate2]

            selected = await player._find_autoplay_track()
            # Must not pick candidate1 because it is the current track
            self.assertIsNotNone(selected)
            self.assertEqual(selected.title, "Save Your Tears")


if __name__ == "__main__":
    unittest.main()
