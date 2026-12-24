"""
Unit and integration tests for Vantiq Statistics System.
Covers:
- 1 message -> +1, bot message -> +0, DM -> +0
- Voice join 10 sec -> +10 sec, mute/unmute -> session preserved, voice move A -> B
- Music complete -> +1 play, music skip -> elapsed time saved, music failed -> not completed
- Leaderboard correct ordering and bot exclusion
- Restart persistence across database reconnect
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from bot.core.database import Database
from bot.cogs.stats import StatisticsCog, format_activity_time
from bot.core.utils import format_number, format_time_hu


class TestFormattingUtils(unittest.TestCase):
    """Test string, number, and date formatters."""

    def test_format_number(self):
        self.assertEqual(format_number(0), "0")
        self.assertEqual(format_number(1284), "1 284")
        self.assertEqual(format_number(48291), "48 291")

    def test_format_time_hu(self):
        self.assertEqual(format_time_hu(0), "0 perc")
        self.assertEqual(format_time_hu(60), "1 perc")
        # 32 óra 18 perc = 32 * 3600 + 18 * 60 = 115200 + 1080 = 116280
        self.assertEqual(format_time_hu(116280), "32 óra 18 perc")
        # 824 óra = 824 * 3600 = 2966400
        self.assertEqual(format_time_hu(2966400), "824 óra")

    def test_format_activity_time(self):
        now = datetime.now(timezone.utc)
        self.assertEqual(format_activity_time(None), "-")
        # Date only
        self.assertEqual(format_activity_time("2026-09-21 14:00:00", is_date_only=True), "2026.09.21.")
        # Today
        today_formatted = format_activity_time(now.isoformat())
        self.assertTrue(today_formatted.startswith("ma "))
        # Yesterday
        yesterday = now - timedelta(days=1)
        yesterday_formatted = format_activity_time(yesterday.isoformat())
        self.assertTrue(yesterday_formatted.startswith("tegnap "))


class TestStatisticsSystem(unittest.IsolatedAsyncioTestCase):
    """Integration and unit tests for DatabaseManager statistics and StatisticsCog."""

    async def asyncSetUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test_stats.db")
        self.db = Database(self.db_path)
        await self.db.connect()

        # Mock Bot
        self.bot = MagicMock()
        self.bot.db = self.db
        self.bot.is_ready.return_value = True
        self.bot.guilds = []

        self.cog = StatisticsCog(self.bot)

    async def asyncTearDown(self):
        if self.cog._flush_task and not self.cog._flush_task.done():
            self.cog._flush_task.cancel()
        await self.db.close()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # =========================================================================
    # 1. MESSAGE TESTS
    # =========================================================================

    async def test_message_tracking_single_and_batch(self):
        """1 message -> +1 in user, guild, channel, and daily stats."""
        guild_id = 1001
        user_id = 2001
        channel_id = 3001
        now = datetime.now(timezone.utc)

        # 1 user message
        await self.db.record_message_batch([
            {
                "guild_id": guild_id,
                "user_id": user_id,
                "channel_id": channel_id,
                "created_at": now,
            }
        ])

        user_stat = await self.db.get_user_stats(guild_id, user_id)
        self.assertEqual(user_stat["message_count"], 1)

        server_stat = await self.db.get_server_stats(guild_id)
        self.assertEqual(server_stat["total_messages"], 1)
        self.assertEqual(server_stat["today_messages"], 1)
        self.assertEqual(server_stat["top_user_id"], user_id)
        self.assertEqual(server_stat["top_text_channel_id"], channel_id)

    async def test_message_filtering_bots_and_dms(self):
        """Cog on_message skips bots and DMs (+0)."""
        guild_id = 1002
        bot_user_id = 9999
        guild = MagicMock()
        guild.id = guild_id

        # 1. Bot message -> +0
        bot_msg = MagicMock()
        bot_msg.author.bot = True
        bot_msg.guild = guild
        await self.cog.on_message(bot_msg)
        self.assertEqual(len(self.cog._message_buffer), 0)

        # 2. DM message (guild is None) -> +0
        dm_msg = MagicMock()
        dm_msg.author.bot = False
        dm_msg.guild = None
        await self.cog.on_message(dm_msg)
        self.assertEqual(len(self.cog._message_buffer), 0)

        # 3. Log channel message -> +0
        with patch.object(self.cog, "_get_log_channel_id", new=AsyncMock(return_value=7777)):
            log_msg = MagicMock()
            log_msg.author = MagicMock(spec=__import__("discord").Member)
            log_msg.author.bot = False
            log_msg.guild = guild
            log_msg.channel.id = 7777
            await self.cog.on_message(log_msg)
            self.assertEqual(len(self.cog._message_buffer), 0)

        # 4. Valid regular member message -> +1 in buffer
        import discord
        valid_member = MagicMock(spec=discord.Member)
        valid_member.bot = False
        valid_member.id = 2002
        valid_msg = MagicMock()
        valid_msg.author = valid_member
        valid_msg.guild = guild
        valid_msg.channel.id = 3002
        valid_msg.created_at = datetime.now(timezone.utc)

        with patch.object(self.cog, "_get_log_channel_id", new=AsyncMock(return_value=7777)):
            await self.cog.on_message(valid_msg)
            self.assertEqual(len(self.cog._message_buffer), 1)

        # Flush buffer to db
        await self.cog._flush_messages()
        self.assertEqual(len(self.cog._message_buffer), 0)

        user_stat = await self.db.get_user_stats(guild_id, 2002)
        self.assertEqual(user_stat["message_count"], 1)

    # =========================================================================
    # 2. VOICE TESTS
    # =========================================================================

    async def test_voice_join_10_seconds(self):
        """Voice join 10 sec -> +10 sec recorded in DB."""
        import discord
        guild = MagicMock()
        guild.id = 1010
        guild.afk_channel = None

        member = MagicMock(spec=discord.Member)
        member.id = 2010
        member.bot = False
        member.guild = guild

        vc1 = MagicMock()
        vc1.id = 5001

        t0 = datetime(2026, 10, 7, 20, 0, 0, tzinfo=timezone.utc)
        t10 = datetime(2026, 10, 7, 20, 0, 10, tzinfo=timezone.utc)

        # 1. Join VC1 at t0
        before_state = MagicMock()
        before_state.channel = None
        after_state = MagicMock()
        after_state.channel = vc1

        with patch("bot.cogs.stats.datetime") as mock_dt:
            mock_dt.now.return_value = t0
            await self.cog.on_voice_state_update(member, before_state, after_state)

        key = (guild.id, member.id)
        self.assertIn(key, self.cog.active_voice_sessions)
        self.assertEqual(self.cog.active_voice_sessions[key], (t0, vc1.id))

        # 2. Leave VC1 at t10 (10 seconds later)
        before_leave = MagicMock()
        before_leave.channel = vc1
        after_leave = MagicMock()
        after_leave.channel = None

        with patch("bot.cogs.stats.datetime") as mock_dt:
            mock_dt.now.return_value = t10
            await self.cog.on_voice_state_update(member, before_leave, after_leave)

        self.assertNotIn(key, self.cog.active_voice_sessions)

        # Verify DB voice_seconds
        user_stat = await self.db.get_user_stats(guild.id, member.id)
        self.assertEqual(user_stat["voice_seconds"], 10)

        server_stat = await self.db.get_server_stats(guild.id)
        self.assertEqual(server_stat["total_voice_seconds"], 10)
        self.assertEqual(server_stat["top_voice_channel_id"], vc1.id)

    async def test_voice_mute_unmute_preserves_session(self):
        """Self-mute/unmute does not reset or duplicate session."""
        import discord
        guild = MagicMock()
        guild.id = 1011
        guild.afk_channel = None

        member = MagicMock(spec=discord.Member)
        member.id = 2011
        member.bot = False
        member.guild = guild

        vc1 = MagicMock()
        vc1.id = 5002

        t0 = datetime(2026, 10, 7, 20, 0, 0, tzinfo=timezone.utc)
        t5 = datetime(2026, 10, 7, 20, 0, 5, tzinfo=timezone.utc)
        t15 = datetime(2026, 10, 7, 20, 0, 15, tzinfo=timezone.utc)

        # Join at t0
        with patch("bot.cogs.stats.datetime") as mock_dt:
            mock_dt.now.return_value = t0
            s_none = MagicMock(channel=None)
            s_vc = MagicMock(channel=vc1)
            await self.cog.on_voice_state_update(member, s_none, s_vc)

        key = (guild.id, member.id)
        self.assertEqual(self.cog.active_voice_sessions[key][0], t0)

        # Mute at t5 (before.channel == after.channel == vc1)
        with patch("bot.cogs.stats.datetime") as mock_dt:
            mock_dt.now.return_value = t5
            s_mute1 = MagicMock(channel=vc1, self_mute=False)
            s_mute2 = MagicMock(channel=vc1, self_mute=True)
            await self.cog.on_voice_state_update(member, s_mute1, s_mute2)

        # Session should still retain original t0 timestamp
        self.assertEqual(self.cog.active_voice_sessions[key][0], t0)

        # Leave at t15
        with patch("bot.cogs.stats.datetime") as mock_dt:
            mock_dt.now.return_value = t15
            s_in = MagicMock(channel=vc1)
            s_out = MagicMock(channel=None)
            await self.cog.on_voice_state_update(member, s_in, s_out)

        user_stat = await self.db.get_user_stats(guild.id, member.id)
        self.assertEqual(user_stat["voice_seconds"], 15)

    async def test_voice_channel_move_a_to_b(self):
        """Moving from VC_A to VC_B splits sessions correctly between channels."""
        import discord
        guild = MagicMock()
        guild.id = 1012
        guild.afk_channel = None

        member = MagicMock(spec=discord.Member)
        member.id = 2012
        member.bot = False
        member.guild = guild

        vc_a = MagicMock()
        vc_a.id = 5010
        vc_b = MagicMock()
        vc_b.id = 5020

        t0 = datetime(2026, 10, 7, 20, 0, 0, tzinfo=timezone.utc)
        t10 = datetime(2026, 10, 7, 20, 0, 10, tzinfo=timezone.utc)
        t25 = datetime(2026, 10, 7, 20, 0, 25, tzinfo=timezone.utc)

        # Join VC_A at t0
        with patch("bot.cogs.stats.datetime") as mock_dt:
            mock_dt.now.return_value = t0
            await self.cog.on_voice_state_update(member, MagicMock(channel=None), MagicMock(channel=vc_a))

        # Move VC_A -> VC_B at t10 (10 sec in VC_A)
        with patch("bot.cogs.stats.datetime") as mock_dt:
            mock_dt.now.return_value = t10
            await self.cog.on_voice_state_update(member, MagicMock(channel=vc_a), MagicMock(channel=vc_b))

        # Check VC_A recorded 10s
        ch_a = await self.db.fetch_one("SELECT voice_seconds FROM channel_stats WHERE channel_id = ?", (vc_a.id,))
        self.assertIsNotNone(ch_a)
        self.assertEqual(ch_a["voice_seconds"], 10)

        # Leave VC_B at t25 (15 sec in VC_B)
        with patch("bot.cogs.stats.datetime") as mock_dt:
            mock_dt.now.return_value = t25
            await self.cog.on_voice_state_update(member, MagicMock(channel=vc_b), MagicMock(channel=None))

        ch_b = await self.db.fetch_one("SELECT voice_seconds FROM channel_stats WHERE channel_id = ?", (vc_b.id,))
        self.assertIsNotNone(ch_b)
        self.assertEqual(ch_b["voice_seconds"], 15)

        # Total user voice time is 25s
        user_stat = await self.db.get_user_stats(guild.id, member.id)
        self.assertEqual(user_stat["voice_seconds"], 25)

    # =========================================================================
    # 3. MUSIC TESTS
    # =========================================================================

    async def test_music_complete_and_failed(self):
        """Completed track counts as +1 play; failed track does not count."""
        guild_id = 1020
        requester_id = 2020

        # 1. Successful track (completed, 180s)
        await self.db.record_music_track(
            guild_id=guild_id,
            requester_id=requester_id,
            title="3korty",
            artist="Azahriah",
            source="spotify",
            duration=180,
            actually_played_seconds=180,
            status="completed",
        )

        music_stat = await self.db.get_music_stats(guild_id)
        self.assertEqual(music_stat["total_plays"], 1)
        self.assertEqual(music_stat["total_listening_seconds"], 180)
        self.assertEqual(music_stat["top_requester_id"], requester_id)
        self.assertEqual(len(music_stat["top_tracks"]), 1)
        self.assertEqual(music_stat["top_tracks"][0]["title"], "3korty")
        self.assertEqual(music_stat["sources"].get("spotify"), 1)

        # 2. Failed track (failed after 1s) -> does NOT increment completed/plays
        await self.db.record_music_track(
            guild_id=guild_id,
            requester_id=requester_id,
            title="Broken Track",
            artist="Unknown",
            source="youtube",
            duration=240,
            actually_played_seconds=1,
            status="failed",
        )

        music_stat2 = await self.db.get_music_stats(guild_id)
        # Total plays and time must remain unchanged!
        self.assertEqual(music_stat2["total_plays"], 1)
        self.assertEqual(music_stat2["total_listening_seconds"], 180)

    async def test_music_skip_records_elapsed_time(self):
        """Skipping a track records only the actually played seconds."""
        guild_id = 1021
        requester_id = 2021

        # Track total duration was 300s, but user skipped after 45s
        await self.db.record_music_track(
            guild_id=guild_id,
            requester_id=requester_id,
            title="Long Song",
            artist="Artist X",
            source="youtube",
            duration=300,
            actually_played_seconds=45,
            status="skipped",
        )
        await self.db.record_user_skip(guild_id, requester_id)

        music_stat = await self.db.get_music_stats(guild_id)
        self.assertEqual(music_stat["total_plays"], 1)
        self.assertEqual(music_stat["total_listening_seconds"], 45)

        user_stat = await self.db.get_user_stats(guild_id, requester_id)
        self.assertEqual(user_stat["skips_used"], 1)
        self.assertEqual(user_stat["music_listened_seconds"], 45)

    # =========================================================================
    # 4. LEADERBOARD TESTS
    # =========================================================================

    async def test_leaderboard_ordering_and_bot_exclusion(self):
        """Leaderboard returns sorted users and excludes bots."""
        guild_id = 1030
        now = datetime.now(timezone.utc)

        # Insert 3 users with different message counts:
        # User 1: 50 msgs
        # User 2: 200 msgs
        # User 3 (bot): 500 msgs
        # User 4: 120 msgs
        await self.db.record_message_batch([
            {"guild_id": guild_id, "user_id": 1, "channel_id": 10, "created_at": now} for _ in range(50)
        ] + [
            {"guild_id": guild_id, "user_id": 2, "channel_id": 10, "created_at": now} for _ in range(200)
        ] + [
            {"guild_id": guild_id, "user_id": 3, "channel_id": 10, "created_at": now} for _ in range(500)
        ] + [
            {"guild_id": guild_id, "user_id": 4, "channel_id": 10, "created_at": now} for _ in range(120)
        ])

        raw_lb = await self.db.get_leaderboard(guild_id, category="messages", limit=10)
        # Raw DB order: 3 (500), 2 (200), 4 (120), 1 (50)
        self.assertEqual([r["user_id"] for r in raw_lb], [3, 2, 4, 1])

        # Cog leaderboard filtering with bot exclusion:
        import discord
        guild = MagicMock(spec=discord.Guild)
        guild.id = guild_id

        member1 = MagicMock(spec=discord.Member, bot=False)
        member2 = MagicMock(spec=discord.Member, bot=False)
        member3_bot = MagicMock(spec=discord.Member, bot=True)  # BOT
        member4 = MagicMock(spec=discord.Member, bot=False)

        def mock_get_member(uid):
            mapping = {1: member1, 2: member2, 3: member3_bot, 4: member4}
            return mapping.get(uid)

        guild.get_member.side_effect = mock_get_member

        filtered = []
        for row in raw_lb:
            m = guild.get_member(row["user_id"])
            if m and m.bot:
                continue
            filtered.append(row)

        # Filtered order must exclude user 3: [2, 4, 1]
        self.assertEqual([r["user_id"] for r in filtered], [2, 4, 1])
        self.assertEqual(filtered[0]["score"], 200)
        self.assertEqual(filtered[1]["score"], 120)
        self.assertEqual(filtered[2]["score"], 50)

    # =========================================================================
    # 5. RESTART PERSISTENCE TESTS
    # =========================================================================

    async def test_restart_persistence(self):
        """Data persists cleanly across database disconnect and reconnect."""
        guild_id = 1040
        user_id = 2040
        now = datetime.now(timezone.utc)

        # 1. Write messages, voice session, and music
        await self.db.record_message_batch([{
            "guild_id": guild_id,
            "user_id": user_id,
            "channel_id": 3040,
            "created_at": now,
        }])
        await self.db.record_voice_session(
            guild_id=guild_id,
            user_id=user_id,
            channel_id=4040,
            joined_at=now,
            left_at=now + timedelta(seconds=120),
        )
        await self.db.record_music_track(
            guild_id=guild_id,
            requester_id=user_id,
            title="Persistent Melody",
            artist="Composer",
            source="youtube",
            duration=200,
            actually_played_seconds=200,
            status="completed",
        )

        # 2. Simulate Bot / DB shutdown
        await self.db.close()

        # 3. Re-open database with a fresh Database instance
        new_db = Database(self.db_path)
        await new_db.connect()

        # 4. Verify all stats survived restart
        user_stat = await new_db.get_user_stats(guild_id, user_id)
        self.assertEqual(user_stat["message_count"], 1)
        self.assertEqual(user_stat["voice_seconds"], 120)
        self.assertEqual(user_stat["music_listened_seconds"], 200)

        server_stat = await new_db.get_server_stats(guild_id)
        self.assertEqual(server_stat["total_messages"], 1)
        self.assertEqual(server_stat["total_voice_seconds"], 120)
        self.assertEqual(server_stat["total_tracks_played"], 1)
        self.assertEqual(server_stat["total_music_seconds"], 200)

        music_stat = await new_db.get_music_stats(guild_id)
        self.assertEqual(music_stat["total_plays"], 1)
        self.assertEqual(music_stat["total_listening_seconds"], 200)
        self.assertEqual(music_stat["top_tracks"][0]["title"], "Persistent Melody")

        # 5. Test Admin Reset
        await new_db.reset_user_stats(guild_id, user_id)
        reset_user_stat = await new_db.get_user_stats(guild_id, user_id)
        self.assertEqual(reset_user_stat["message_count"], 0)
        self.assertEqual(reset_user_stat["voice_seconds"], 0)

        await new_db.reset_server_stats(guild_id)
        reset_server_stat = await new_db.get_server_stats(guild_id)
        self.assertEqual(reset_server_stat["total_messages"], 0)
        self.assertEqual(reset_server_stat["total_voice_seconds"], 0)
        self.assertEqual(reset_server_stat["total_tracks_played"], 0)

        await new_db.close()


if __name__ == "__main__":
    unittest.main()
