"""
Comprehensive Unit and Integration Test Suite for the Vantiq Music System.
Covers models, queue, scoring, resolver, Spotify fallback, player state, and 3-track queue simulation.
"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.music.exceptions import (
    NoMirrorFoundError,
    SpotifyError,
    TrackNotFoundError,
)
from bot.music.models import LoopMode, MusicTrack, TrackSource, format_duration
from bot.music.player import GuildMusicPlayer
from bot.music.queue import MusicQueue
from bot.music.resolver import SourceResolver
from bot.music.spotify import SpotifyClient
from bot.music.youtube import MATCH_THRESHOLD, YouTubeService


class TestMusicModels(unittest.TestCase):
    def test_format_duration(self) -> None:
        self.assertEqual(format_duration(0), "0:00")
        self.assertEqual(format_duration(45), "0:45")
        self.assertEqual(format_duration(125), "2:05")
        self.assertEqual(format_duration(3665), "01:01:05")

    def test_music_track_properties(self) -> None:
        track = MusicTrack(
            title="3korty",
            author="Azahriah",
            webpage_url="https://youtube.com/watch?v=123",
            playback_url="https://youtube.com/watch?v=123",
            artwork="https://example.com/art.jpg",
            duration_ms=185000,
            requester_id=111,
            source=TrackSource.YOUTUBE,
        )
        self.assertEqual(track.duration_seconds, 185)
        self.assertEqual(track.formatted_duration, "3:05")
        self.assertEqual(track.display_title, "Azahriah - 3korty")
        self.assertEqual(track.display_author, "Azahriah")

    def test_display_title_no_redundancy(self) -> None:
        # If author is already prefixed in title, avoid "Azahriah - Azahriah - 3korty"
        track = MusicTrack(
            title="Azahriah - 3korty",
            author="Azahriah",
            webpage_url="https://youtube.com/watch?v=123",
            playback_url=None,
            artwork=None,
            duration_ms=180000,
            requester_id=None,
            source=TrackSource.YOUTUBE,
        )
        self.assertEqual(track.display_title, "Azahriah - 3korty")


class TestMusicQueue(unittest.TestCase):
    def setUp(self) -> None:
        self.queue = MusicQueue()
        self.t1 = MusicTrack("T1", "A1", "url1", "url1", None, 100000, 1, TrackSource.YOUTUBE)
        self.t2 = MusicTrack("T2", "A2", "url2", "url2", None, 120000, 1, TrackSource.YOUTUBE)
        self.t3 = MusicTrack("T3", "A3", "url3", "url3", None, 140000, 1, TrackSource.YOUTUBE)

    def test_queue_lifecycle(self) -> None:
        self.assertTrue(self.queue.is_empty)
        self.queue.add(self.t1)
        self.queue.add_all([self.t2, self.t3])
        self.assertEqual(len(self.queue), 3)
        self.assertEqual(self.queue.total_duration_ms, 360000)

        # 3 track sequence
        p1 = self.queue.pop_next()
        self.assertEqual(p1.title, "T1")
        self.queue.push_history(p1)

        p2 = self.queue.pop_next()
        self.assertEqual(p2.title, "T2")
        self.queue.push_history(p2)

        p3 = self.queue.pop_next()
        self.assertEqual(p3.title, "T3")
        self.queue.push_history(p3)

        self.assertTrue(self.queue.is_empty)

        # Previous
        prev = self.queue.pop_previous()
        self.assertEqual(prev.title, "T3")

    def test_remove_and_clear(self) -> None:
        self.queue.add_all([self.t1, self.t2, self.t3])
        removed = self.queue.remove(2)  # 1-based index: removes T2
        self.assertEqual(removed.title, "T2")
        self.assertEqual(len(self.queue), 2)

        cleared = self.queue.clear()
        self.assertEqual(cleared, 2)
        self.assertTrue(self.queue.is_empty)

    def test_shuffle(self) -> None:
        tracks = [MusicTrack(f"T{i}", "A", f"u{i}", None, None, 1000, 1, TrackSource.YOUTUBE) for i in range(20)]
        self.queue.add_all(tracks)
        self.queue.shuffle()
        self.assertEqual(len(self.queue), 20)


class TestYouTubeScoring(unittest.TestCase):
    def setUp(self) -> None:
        self.yt = YouTubeService()
        self.spotify_track = MusicTrack(
            title="Blinding Lights",
            author="The Weeknd",
            webpage_url=None,
            playback_url=None,
            artwork="https://spotify.com/art.jpg",
            duration_ms=200000,  # 200s
            requester_id=1,
            source=TrackSource.SPOTIFY,
            spotify_url="https://open.spotify.com/track/123",
        )

    def test_perfect_match_score(self) -> None:
        candidate = {
            "title": "The Weeknd - Blinding Lights (Official Audio)",
            "uploader": "The Weeknd - Topic",
            "duration": 200,
        }
        score = self.yt._score_candidate(self.spotify_track, candidate)
        self.assertGreaterEqual(score, MATCH_THRESHOLD)

    def test_penalized_remix_score(self) -> None:
        candidate = {
            "title": "The Weeknd - Blinding Lights (Remix Bass Boosted Slowed)",
            "uploader": "Random Uploader",
            "duration": 200,
        }
        score = self.yt._score_candidate(self.spotify_track, candidate)
        self.assertLess(score, MATCH_THRESHOLD)

    def test_penalized_duration_mismatch(self) -> None:
        candidate = {
            "title": "The Weeknd - Blinding Lights (1 Hour Loop)",
            "uploader": "The Weeknd",
            "duration": 3600,
        }
        score = self.yt._score_candidate(self.spotify_track, candidate)
        self.assertLess(score, MATCH_THRESHOLD)


class TestSpotifyClient(unittest.IsolatedAsyncioTestCase):
    def test_parse_url(self) -> None:
        sc = SpotifyClient("id", "secret")
        res1 = sc.parse_url("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT")
        self.assertEqual(res1, ("track", "4cOdK2wGLETKBW3PvgPWqT"))

        res2 = sc.parse_url("https://open.spotify.com/intl-hu/album/1DFixLWuPkv3KT3TnV35m3")
        self.assertEqual(res2, ("album", "1DFixLWuPkv3KT3TnV35m3"))

        res3 = sc.parse_url("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")
        self.assertEqual(res3, ("playlist", "37i9dQZF1DXcBWIGoYBM5M"))

        self.assertIsNone(sc.parse_url("https://youtube.com/watch?v=123"))

    async def test_fallback_rejection_when_metadata_missing(self) -> None:
        sc = SpotifyClient("", "")
        # Mocking session that returns empty html
        mock_resp = AsyncMock()
        mock_resp.status = 404
        mock_resp.__aenter__.return_value = mock_resp

        mock_session = MagicMock()
        mock_session.get.return_value = mock_resp

        with patch.object(sc, "_get_session", return_value=mock_session):
            with self.assertRaises(SpotifyError):
                await sc.get_track("invalid_id")


class TestGuildPlayerAndPlaybackSimulation(unittest.IsolatedAsyncioTestCase):
    async def test_timing_and_position(self) -> None:
        bot = MagicMock()
        yt = MagicMock()
        sp = MagicMock()
        player = GuildMusicPlayer(bot, 123, yt, sp)

        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = True
        vc.is_paused.return_value = False
        player.voice_client = vc

        track = MusicTrack("Song", "Artist", "http://yt", "http://yt", None, 180000, 1, TrackSource.YOUTUBE)
        player.current_track = track
        player.playback_started_at = 1000.0

        # Simulate 10 seconds into playing at time 1010.0
        with patch("time.time", return_value=1010.0):
            self.assertEqual(player.position_seconds, 10)

            # Pause
            player.paused_at = 1010.0
            vc.is_paused.return_value = True
            vc.is_playing.return_value = False

            # 5 seconds later while paused, position should NOT change
            with patch("time.time", return_value=1015.0):
                self.assertEqual(player.position_seconds, 10)

    async def test_loop_modes(self) -> None:
        bot = MagicMock()
        yt = MagicMock()
        sp = MagicMock()
        player = GuildMusicPlayer(bot, 123, yt, sp)

        self.assertEqual(player.loop_mode, LoopMode.OFF)
        self.assertEqual(player.toggle_loop(), LoopMode.TRACK)
        self.assertEqual(player.toggle_loop(), LoopMode.QUEUE)
        self.assertEqual(player.toggle_loop(), LoopMode.OFF)

    async def test_three_track_sequential_simulation(self) -> None:
        bot = MagicMock()
        bot.loop = asyncio.get_event_loop()
        yt = MagicMock()
        sp = MagicMock()
        player = GuildMusicPlayer(bot, 999, yt, sp)

        # Mock voice client
        vc = MagicMock()
        vc.is_connected.return_value = True
        vc.is_playing.return_value = False
        vc.is_paused.return_value = False
        player.voice_client = vc

        t1 = MusicTrack("Track 1", "Artist", "http://yt1", "http://yt1", None, 60000, 1, TrackSource.YOUTUBE)
        t2 = MusicTrack("Track 2", "Artist", "http://yt2", "http://yt2", None, 60000, 1, TrackSource.YOUTUBE)
        t3 = MusicTrack("Track 3", "Artist", "http://yt3", "http://yt3", None, 60000, 1, TrackSource.YOUTUBE)

        player.queue.add_all([t1, t2, t3])

        with patch.object(player, "_start_audio_stream", new_callable=AsyncMock) as mock_stream:
            # 1. Play first track
            await player.play_next()
            self.assertEqual(player.current_track.title, "Track 1")
            self.assertEqual(len(player.queue), 2)

            # 2. Track 1 completes -> next track starts
            await player.play_next()
            self.assertEqual(player.current_track.title, "Track 2")
            self.assertEqual(len(player.queue), 1)

            # 3. Track 2 completes -> next track starts
            await player.play_next()
            self.assertEqual(player.current_track.title, "Track 3")
            self.assertEqual(len(player.queue), 0)

            # 4. Track 3 completes -> queue empty
            await player.play_next()
            self.assertIsNone(player.current_track)
            self.assertTrue(player.queue.is_empty)


if __name__ == "__main__":
    unittest.main()
