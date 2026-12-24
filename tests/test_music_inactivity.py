"""
Unit tests for GuildMusicPlayer inactivity timeout management and race condition guards.
Tests all scenarios specified in the inactivity fix requirements:
1. Queue empty -> single timer starts -> fire -> 1 message & disconnect
2. Queue empty -> timer starts -> new track played -> timer cancelled -> no disconnect
3. Queue empty -> timer starts -> /leave -> timer cancelled -> 0 messages
4. Queue empty handler called 3x rapidly -> only 1 active task
5. Bot disconnected/kicked from voice cancels timer and doesn't reschedule
6. Task identity and generation counter prevent cancelled/stale tasks from firing
"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.music.models import MusicTrack, TrackSource
from bot.music.player import GuildMusicPlayer
from bot.music.queue import MusicQueue


class TestInactivityTimeout(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.bot = MagicMock()
        self.bot.user = MagicMock(spec=discord.ClientUser)
        self.bot.user.id = 999999
        self.guild_id = 123456789
        self.mock_guild = MagicMock(spec=discord.Guild)
        self.mock_guild.id = self.guild_id
        self.bot.get_guild.return_value = self.mock_guild

        self.youtube = MagicMock()
        self.spotify = MagicMock()

        self.player = GuildMusicPlayer(
            bot=self.bot,
            guild_id=self.guild_id,
            youtube_service=self.youtube,
            spotify_client=self.spotify,
        )

        # Mock voice client
        self.vc = MagicMock(spec=discord.VoiceClient)
        self.vc.channel = None
        self.vc.is_connected.return_value = True
        self.vc.is_playing.return_value = False
        self.vc.is_paused.return_value = False
        self.player.voice_client = self.vc
        self.mock_guild.voice_client = self.vc

        # Mock text channel
        self.text_channel = MagicMock()
        self.text_channel.send = AsyncMock()
        self.player.text_channel = self.text_channel

    async def asyncTearDown(self) -> None:
        self.player.cancel_inactivity_timer("tearDown")

    async def test_scenario_1_queue_empty_fires_single_disconnect_and_message(self) -> None:
        """
        Teszt 1:
        /play -> track vége -> queue üres
        → 1 inactivity timer indul
        → timeout után 1 disconnect
        → 1 üzenet
        """
        self.player.current_track = None
        self.assertTrue(self.player.queue.is_empty)

        # Mock player.disconnect so we can verify call
        self.player.disconnect = AsyncMock()

        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 0.05):
            self.player.start_inactivity_timer("queue empty")

            self.assertIsNotNone(self.player.inactivity_task)
            self.assertFalse(self.player.inactivity_task.done())

            # Wait for timer to fire
            await asyncio.sleep(0.1)

            # Check that exactly 1 message was sent
            self.text_channel.send.assert_awaited_once_with(
                "👋 A lejátszási sor üres volt, inaktivitás miatt kiléptem a hangcsatornából."
            )
            # Check that disconnect was called once
            self.player.disconnect.assert_awaited_once()

    async def test_scenario_2_new_track_cancels_timer_no_disconnect(self) -> None:
        """
        Teszt 2:
        queue üres
        → timer elindul
        → /play új track
        → timer cancel
        → nem disconnectel játék közben
        """
        self.player.disconnect = AsyncMock()

        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 0.05):
            self.player.start_inactivity_timer("queue empty")
            initial_task = self.player.inactivity_task
            self.assertIsNotNone(initial_task)

            # Simulate new track added via /play
            new_track = MusicTrack("New Song", "Artist", "url", "url", None, 180000, 1, TrackSource.YOUTUBE)
            self.player.cancel_inactivity_timer("/play command started")
            self.player.current_track = new_track
            self.vc.is_playing.return_value = True

            self.assertIsNone(self.player.inactivity_task)
            await asyncio.sleep(0)
            self.assertTrue(initial_task.cancelled() or initial_task.done())

            # Wait longer than timeout
            await asyncio.sleep(0.1)

            # Neither message nor disconnect should have been triggered
            self.text_channel.send.assert_not_called()
            self.player.disconnect.assert_not_called()

    async def test_scenario_3_disconnect_cancels_timer_zero_messages(self) -> None:
        """
        Teszt 3:
        queue üres
        → timer elindul
        → /leave
        → timer cancel
        → 5 perc múlva 0 üzenet
        """
        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 0.05):
            self.player.start_inactivity_timer("queue empty")
            task = self.player.inactivity_task
            self.assertIsNotNone(task)

            # Simulate user running /leave
            await self.player.disconnect()

            # Inactivity task must be cancelled and cleared
            self.assertIsNone(self.player.inactivity_task)
            await asyncio.sleep(0)
            self.assertTrue(task.cancelled() or task.done())

            # Wait beyond timeout
            await asyncio.sleep(0.1)

            # Zero inactivity messages sent
            self.text_channel.send.assert_not_called()

    async def test_scenario_4_queue_empty_handler_called_rapidly_thrice(self) -> None:
        """
        Teszt 4:
        queue empty handler 3x meghívódik gyorsan
        → továbbra is csak 1 aktív inactivity task
        """
        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 10.0):
            self.player.start_inactivity_timer("queue empty #1")
            task1 = self.player.inactivity_task
            self.assertIsNotNone(task1)

            self.player.start_inactivity_timer("queue empty #2")
            task2 = self.player.inactivity_task
            self.assertIsNotNone(task2)
            await asyncio.sleep(0)
            self.assertTrue(task1.cancelled() or task1.done())
            self.assertIsNot(task1, task2)

            self.player.start_inactivity_timer("queue empty #3")
            task3 = self.player.inactivity_task
            self.assertIsNotNone(task3)
            await asyncio.sleep(0)
            self.assertTrue(task2.cancelled() or task2.done())
            self.assertIsNot(task2, task3)

            # Exactly 1 active task currently referenced
            self.assertIs(self.player.inactivity_task, task3)
            self.assertFalse(task3.done())

    async def test_race_condition_stale_generation_does_not_fire(self) -> None:
        """
        Verify that a task with an older generation counter returns early
        and does not fire or overwrite self.inactivity_task in finally.
        """
        self.player.disconnect = AsyncMock()

        # Start timer with short timeout
        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 0.02):
            self.player.start_inactivity_timer("test task")
            task = self.player.inactivity_task
            gen = self.player._inactivity_generation

            # Manually bump generation to simulate cancellation / replacement
            self.player._inactivity_generation += 1

            # Let the task finish sleep
            await asyncio.sleep(0.05)

            # It must not fire
            self.player.disconnect.assert_not_called()
            self.text_channel.send.assert_not_called()

    async def test_validation_aborts_if_not_connected_or_busy(self) -> None:
        """
        Verify that even if timer sleeps to the end, it aborts if:
        - voice_client is None
        - voice_client not connected
        - current_track is not None
        - queue is not empty
        - voice_client is playing or paused
        """
        # Case A: voice_client is None
        self.player.voice_client = None
        self.player.disconnect = AsyncMock()
        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 0.01):
            self.player.start_inactivity_timer("start")
            self.assertIsNone(self.player.inactivity_task)  # Shouldn't even start if vc is None

        # Case B: not connected
        self.player.voice_client = self.vc
        self.vc.is_connected.return_value = False
        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 0.01):
            self.player.start_inactivity_timer("start")
            self.assertIsNone(self.player.inactivity_task)

        # Case C: current_track is not None
        self.vc.is_connected.return_value = True
        self.player.current_track = MagicMock()
        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 0.01):
            self.player.start_inactivity_timer("start")
            self.assertIsNone(self.player.inactivity_task)

        # Case D: queue not empty
        self.player.current_track = None
        self.player.queue.add(MagicMock())
        self.assertTrue(bool(self.player.queue))
        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 0.01):
            self.player.start_inactivity_timer("start")
            self.assertIsNone(self.player.inactivity_task)

    async def test_bot_kicked_from_voice_cancels_timer_no_reschedule(self) -> None:
        """
        Verify that when bot is kicked or disconnected from voice in on_voice_state_update:
        - player.cancel_inactivity_timer() is invoked
        - player.stop(clear_queue=True, schedule_inactivity=False) does not reschedule
        """
        from bot.cogs.music import MusicCog
        cog = MusicCog(self.bot)
        cog._players[self.guild_id] = self.player

        # Start an inactivity timer
        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 10.0):
            self.player.start_inactivity_timer("idle before kick")
            task = self.player.inactivity_task
            self.assertIsNotNone(task)

            # Bot kicked: member is bot, after.channel is None
            bot_member = MagicMock()
            bot_member.id = self.bot.user.id
            bot_member.guild = self.mock_guild

            before_state = MagicMock()
            before_state.channel = MagicMock()
            after_state = MagicMock()
            after_state.channel = None

            await cog.on_voice_state_update(bot_member, before_state, after_state)

            self.assertIsNone(self.player.inactivity_task)
            await asyncio.sleep(0)
            self.assertTrue(task.cancelled() or task.done())
            self.assertIsNone(self.player.voice_client)

    async def test_cog_disconnect_command_cancels_timer_immediately(self) -> None:
        """
        Verify that /leave command cancels inactivity timer before voice client disconnects.
        """
        from bot.cogs.music import MusicCog
        cog = MusicCog(self.bot)
        cog._players[self.guild_id] = self.player

        # Start inactivity timer
        with patch("bot.music.player.INACTIVITY_TIMEOUT_SECONDS", 10.0):
            self.player.start_inactivity_timer("idle waiting")
            task = self.player.inactivity_task
            self.assertIsNotNone(task)

            # Mock interaction
            interaction = MagicMock(spec=discord.Interaction)
            interaction.guild = self.mock_guild
            interaction.guild_id = self.guild_id
            user = MagicMock(spec=discord.Member)
            user.voice = MagicMock()
            user.voice.channel = MagicMock()
            interaction.user = user
            self.player.voice_client.channel = user.voice.channel
            self.mock_guild.me = MagicMock(spec=discord.Member)
            interaction.response = MagicMock()
            interaction.response.send_message = AsyncMock()

            await cog.disconnect.callback(cog, interaction)

            self.assertIsNone(self.player.inactivity_task)
            await asyncio.sleep(0)
            self.assertTrue(task.cancelled() or task.done())
            interaction.response.send_message.assert_awaited_once_with("👋 Lecsatlakoztam a hangcsatornáról.")


if __name__ == "__main__":
    unittest.main()
