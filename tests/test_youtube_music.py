"""
Unit tests for YouTube Music URL detection, normalization, and resolution in Vantiq.
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from bot.music.models import MusicTrack, TrackSource
from bot.music.resolver import SourceResolver
from bot.music.youtube import (
    YouTubeService,
    is_youtube_url,
    normalize_youtube_url,
)


class TestYouTubeMusicURLHelpers(unittest.TestCase):
    """Test is_youtube_url and normalize_youtube_url."""

    def test_is_youtube_url_youtube_music(self):
        self.assertTrue(is_youtube_url("https://music.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(is_youtube_url("https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ"))
        self.assertTrue(is_youtube_url("https://music.youtube.com/playlist?list=PLMC9KNkIncKtPzgY"))
        self.assertTrue(is_youtube_url("music.youtube.com/watch?v=dQw4w9WgXcQ"))

    def test_is_youtube_url_standard(self):
        self.assertTrue(is_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(is_youtube_url("https://m.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(is_youtube_url("https://youtu.be/dQw4w9WgXcQ"))
        self.assertTrue(is_youtube_url("https://www.youtube.com/shorts/dQw4w9WgXcQ"))
        self.assertTrue(is_youtube_url("youtu.be/dQw4w9WgXcQ"))

    def test_is_youtube_url_non_youtube(self):
        self.assertFalse(is_youtube_url("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"))
        self.assertFalse(is_youtube_url("never gonna give you up"))
        self.assertFalse(is_youtube_url("https://example.com/watch?v=dQw4w9WgXcQ"))
        self.assertFalse(is_youtube_url("music.is.life"))

    def test_normalize_youtube_music_track(self):
        norm = normalize_youtube_url("https://music.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(norm, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_normalize_youtube_music_track_with_list(self):
        norm = normalize_youtube_url("https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RD123")
        self.assertEqual(norm, "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RD123")

    def test_normalize_youtube_music_playlist(self):
        norm = normalize_youtube_url("https://music.youtube.com/playlist?list=PLMC9KNkIncKtPzgY")
        self.assertEqual(norm, "https://www.youtube.com/playlist?list=PLMC9KNkIncKtPzgY")

    def test_normalize_youtube_music_search(self):
        norm = normalize_youtube_url("https://music.youtube.com/search?q=queen+bohemian+rhapsody")
        self.assertEqual(norm, "queen bohemian rhapsody")

    def test_normalize_youtube_results_search(self):
        norm = normalize_youtube_url("https://www.youtube.com/results?search_query=hello+world")
        self.assertEqual(norm, "hello world")

    def test_normalize_youtu_be(self):
        norm = normalize_youtube_url("https://youtu.be/dQw4w9WgXcQ?t=15s")
        self.assertEqual(norm, "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=15s")

    def test_normalize_shorts(self):
        norm = normalize_youtube_url("https://www.youtube.com/shorts/dQw4w9WgXcQ")
        self.assertEqual(norm, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_normalize_non_youtube_untouched(self):
        spotify = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
        self.assertEqual(normalize_youtube_url(spotify), spotify)
        text = "sweet child o mine"
        self.assertEqual(normalize_youtube_url(text), text)


class TestYouTubeMusicExtraction(unittest.TestCase):
    """Test YouTubeService extraction with YouTube Music URLs."""

    def setUp(self):
        self.yt_service = YouTubeService()

    @patch("yt_dlp.YoutubeDL")
    def test_resolve_youtube_music_track(self, mock_ydl_cls):
        mock_ydl = MagicMock()
        mock_ydl_cls.return_value.__enter__.return_value = mock_ydl

        mock_ydl.extract_info.return_value = {
            "title": "Starboy",
            "uploader": "The Weeknd",
            "webpage_url": "https://www.youtube.com/watch?v=34Na4j8AVgA",
            "thumbnail": "https://img.youtube.com/vi/34Na4j8AVgA/0.jpg",
            "duration": 230,
        }

        url = "https://music.youtube.com/watch?v=34Na4j8AVgA"
        tracks = self.yt_service._sync_resolve_query(url, requester_id=42)

        self.assertEqual(len(tracks), 1)
        track = tracks[0]
        self.assertEqual(track.title, "Starboy")
        self.assertEqual(track.source, TrackSource.YOUTUBE)
        self.assertEqual(track.webpage_url, "https://www.youtube.com/watch?v=34Na4j8AVgA")

        # Verify yt-dlp was called with normalized direct url and noplaylist=True
        call_args, _ = mock_ydl.extract_info.call_args
        self.assertEqual(call_args[0], "https://www.youtube.com/watch?v=34Na4j8AVgA")
        opts = mock_ydl_cls.call_args[0][0]
        self.assertTrue(opts.get("noplaylist"))

    @patch("yt_dlp.YoutubeDL")
    def test_resolve_youtube_music_track_with_list_param(self, mock_ydl_cls):
        mock_ydl = MagicMock()
        mock_ydl_cls.return_value.__enter__.return_value = mock_ydl

        mock_ydl.extract_info.return_value = {
            "title": "Starboy Single",
            "uploader": "The Weeknd",
            "webpage_url": "https://www.youtube.com/watch?v=34Na4j8AVgA",
            "thumbnail": "https://img.youtube.com/vi/34Na4j8AVgA/0.jpg",
            "duration": 230,
        }

        url = "https://music.youtube.com/watch?v=34Na4j8AVgA&list=RD34Na4j8AVgA"
        tracks = self.yt_service._sync_resolve_query(url, requester_id=42)

        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].source, TrackSource.YOUTUBE)
        # Because watch?v is present, noplaylist must be True
        opts = mock_ydl_cls.call_args[0][0]
        self.assertTrue(opts.get("noplaylist"))

    @patch("yt_dlp.YoutubeDL")
    def test_resolve_youtube_music_playlist(self, mock_ydl_cls):
        mock_ydl = MagicMock()
        mock_ydl_cls.return_value.__enter__.return_value = mock_ydl

        mock_ydl.extract_info.return_value = {
            "_type": "playlist",
            "title": "Top Pop Hits",
            "entries": [
                {
                    "title": f"Song {i}",
                    "uploader": "Artist",
                    "webpage_url": f"https://www.youtube.com/watch?v=id{i}",
                    "duration": 200,
                }
                for i in range(5)
            ],
        }

        url = "https://music.youtube.com/playlist?list=PL123456789"
        tracks = self.yt_service._sync_resolve_query(url, requester_id=42)

        self.assertEqual(len(tracks), 5)
        self.assertEqual(tracks[0].title, "Song 0")
        self.assertEqual(tracks[0].source, TrackSource.YOUTUBE)
        self.assertEqual(tracks[0].collection_name, "Top Pop Hits")

        # Because it is a pure playlist URL, noplaylist must be False
        opts = mock_ydl_cls.call_args[0][0]
        self.assertFalse(opts.get("noplaylist"))

    @patch("yt_dlp.YoutubeDL")
    def test_resolve_youtube_music_search_url(self, mock_ydl_cls):
        mock_ydl = MagicMock()
        mock_ydl_cls.return_value.__enter__.return_value = mock_ydl

        mock_ydl.extract_info.return_value = {
            "title": "Searched Song",
            "uploader": "Artist",
            "webpage_url": "https://www.youtube.com/watch?v=searched123",
            "duration": 180,
        }

        url = "https://music.youtube.com/search?q=daft+punk+get+lucky"
        tracks = self.yt_service._sync_resolve_query(url, requester_id=42)

        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].source, TrackSource.SEARCH)

        # Check search was passed to yt-dlp as ytsearch1
        call_args, _ = mock_ydl.extract_info.call_args
        self.assertEqual(call_args[0], "ytsearch1:daft punk get lucky")


class TestSourceResolverYouTubeMusic(unittest.IsolatedAsyncioTestCase):
    """Test SourceResolver integration with YouTube Music."""

    async def test_resolver_with_youtube_music_track(self):
        mock_yt = MagicMock()
        mock_spotify = MagicMock()
        mock_spotify.parse_url.return_value = None

        mock_track = MusicTrack(
            title="Blinding Lights",
            author="The Weeknd",
            webpage_url="https://www.youtube.com/watch?v=4NRXx6U8ABQ",
            playback_url="https://www.youtube.com/watch?v=4NRXx6U8ABQ",
            artwork=None,
            duration_ms=200000,
            requester_id=1,
            source=TrackSource.YOUTUBE,
        )
        mock_yt.resolve_query = AsyncMock(return_value=[mock_track])

        resolver = SourceResolver(mock_yt, mock_spotify)
        tracks, col = await resolver.resolve("https://music.youtube.com/watch?v=4NRXx6U8ABQ", requester_id=1)

        self.assertEqual(len(tracks), 1)
        self.assertIsNone(col)
        mock_spotify.parse_url.assert_called_once_with("https://music.youtube.com/watch?v=4NRXx6U8ABQ")
        mock_yt.resolve_query.assert_called_once_with("https://music.youtube.com/watch?v=4NRXx6U8ABQ", 1)

    async def test_resolver_with_youtube_music_playlist(self):
        mock_yt = MagicMock()
        mock_spotify = MagicMock()
        mock_spotify.parse_url.return_value = None

        t1 = MusicTrack("T1", "A1", "u1", "u1", None, 180000, 1, TrackSource.YOUTUBE, collection_name="Cool Hits")
        t2 = MusicTrack("T2", "A2", "u2", "u2", None, 190000, 1, TrackSource.YOUTUBE, collection_name="Cool Hits")
        mock_yt.resolve_query = AsyncMock(return_value=[t1, t2])

        resolver = SourceResolver(mock_yt, mock_spotify)
        tracks, col = await resolver.resolve("https://music.youtube.com/playlist?list=PL123", requester_id=1)

        self.assertEqual(len(tracks), 2)
        self.assertEqual(col, "Cool Hits (2 videó)")


if __name__ == "__main__":
    unittest.main()
