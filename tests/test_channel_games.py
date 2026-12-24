"""Counting and Hungarian word chain: rules, resets, 'where we are', deleted numbers, dashboard. Offline."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.cogs import channel_games as cg  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.dashboard import server  # noqa: E402
from config import Config  # noqa: E402

GID, COUNT_CH, CHAIN_CH, ADMIN = 1019691417678921748, 700000000000000601, 700000000000000602, 222


class FakeChannel:
    def __init__(self, cid):
        self.id, self.name, self.sent = cid, f"c{cid}", []

    async def send(self, text=None, **kw):
        self.sent.append(text)


class Pure(unittest.TestCase):
    def test_letters(self):
        self.assertEqual([cg.last_letter(w) for w in ("kosz", "kutya", "rúzs", "bridzs", "tyúk", "gally", "ház")],
                         ["sz", "a", "zs", "dzs", "k", "ly", "z"])
        self.assertEqual([cg.first_letter(w) for w in ("szék", "zsiráf", "dzsungel", "gyerek", "alma")],
                         ["sz", "zs", "dzs", "gy", "a"])
        self.assertTrue(cg.same_letter("á", "a", True))
        self.assertFalse(cg.same_letter("á", "a", False))
        self.assertTrue(cg.same_letter("ő", "ö", True))
        self.assertEqual(cg.normalize_word("  Alma! "), "alma")
        self.assertIsNone(cg.normalize_word("két szó"))
        self.assertIsNone(cg.normalize_word("alma123"))

    def test_dictionary(self):
        words = cg.hungarian_words()
        self.assertGreater(len(words), 60000)
        for w in ("alma", "asztal", "kutya", "zsiráf", "szék", "gyerek", "számítógép", "dzsungel"):
            self.assertIn(w, words)
        for w in ("almák", "kutyát", "budapest", "xqzv"):
            self.assertNotIn(w, words)
        self.assertTrue(cg.is_known_word("szkibidi", {"custom_words": json.dumps(["szkibidi"])}))
        names = cg.hungarian_names()
        for w in ("nílus", "románia", "budapest", "balaton", "bence"):
            self.assertIn(w, names)
            self.assertTrue(cg.is_known_word(w, {}))            # proper nouns allowed by default
            self.assertFalse(cg.is_known_word(w, {"allow_names": 0}))


def message(author_id, content, channel, mid=1):
    msg = MagicMock()
    msg.id, msg.content, msg.channel, msg.webhook_id = mid, content, channel, None
    msg.type = discord.MessageType.default
    msg.author = SimpleNamespace(id=author_id, bot=False, mention=f"<@{author_id}>")
    msg.guild = SimpleNamespace(id=GID)
    msg.add_reaction, msg.delete = AsyncMock(), AsyncMock()
    return msg


class Games(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "g.db")
        await self.db.connect()
        await self.db.update_guild_settings(GID, language="hu")
        await self.db.update_counting_settings(GID, enabled=1, channel_id=COUNT_CH)
        await self.db.update_wordchain_settings(GID, enabled=1, channel_id=CHAIN_CH)
        self.count_ch, self.chain_ch = FakeChannel(COUNT_CH), FakeChannel(CHAIN_CH)
        guild = SimpleNamespace(id=GID, get_channel=lambda i: {COUNT_CH: self.count_ch, CHAIN_CH: self.chain_ch}.get(i))
        bot = MagicMock()
        bot.db = self.db
        bot.get_guild = lambda i: guild if i == GID else None
        self.guild = guild
        self.cog = cg.ChannelGamesCog(bot)

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def count(self, user, text, mid=1):
        msg = message(user, text, self.count_ch, mid)
        await self.cog.on_message(msg)
        return msg

    async def word(self, user, text, mid=1):
        msg = message(user, text, self.chain_ch, mid)
        await self.cog.on_message(msg)
        return msg

    async def test_counting(self):
        ok = await self.count(1, "1")
        ok.add_reaction.assert_awaited_with("✅")
        await self.count(2, "2 hajrá")  # a number followed by text is fine
        twice = await self.count(2, "3")  # same member twice
        twice.add_reaction.assert_awaited_with("❌")
        self.assertIn("kétszer egymás után", self.count_ch.sent[-1])
        cfg = await self.db.get_counting_settings(GID)
        self.assertEqual((cfg["current"], cfg["high_score"], cfg["fails"]), (0, 2, 1))
        chat = await self.count(1, "szia")
        chat.delete.assert_awaited_once()  # numbers only
        await self.db.update_counting_settings(GID, reset_on_fail=0)
        self.cog.invalidate(GID)
        await self.count(1, "1")
        wrong = await self.count(2, "5")
        wrong.delete.assert_awaited_once()
        self.assertIn("**2**", self.count_ch.sent[-1])
        self.assertEqual((await self.db.get_counting_settings(GID))["current"], 1)

    async def test_deleted_number_and_admin_set(self):
        await self.count(1, "1", mid=11)
        await self.cog.on_raw_message_delete(SimpleNamespace(guild_id=GID, channel_id=COUNT_CH, message_id=11))
        self.assertIn("következő szám: **2**", self.count_ch.sent[-1])
        old = await self.db.get_counting_settings(GID)
        await self.db.update_counting_settings(GID, current=1500)
        await self.cog.after_save(self.guild, "count", old)
        self.assertIn("**1501**", self.count_ch.sent[-1])
        cfg = await self.db.get_counting_settings(GID)
        self.assertEqual((cfg["last_user_id"], cfg["high_score"]), (None, 1500))
        (await self.count(1, "1501")).add_reaction.assert_awaited_with("🏆")  # anyone may go on - and it's a record

    async def test_word_chain(self):
        (await self.word(1, "alma")).add_reaction.assert_awaited_with("✅")
        (await self.word(2, "asztal")).add_reaction.assert_awaited_with("✅")
        bad_letter = await self.word(1, "kutya")
        bad_letter.delete.assert_awaited_once()
        self.assertIn("**L**", self.chain_ch.sent[-1])
        digraph = await self.word(1, "lyuk")  # “ly” is its own letter, not “l”
        digraph.delete.assert_awaited_once()
        (await self.word(1, "lakat")).add_reaction.assert_awaited_with("✅")
        not_word = await self.word(2, "kxqz")
        self.assertIn("**T**", self.chain_ch.sent[-1])
        not_word.delete.assert_awaited_once()
        await self.word(2, "takxq")
        self.assertIn("nincs a magyar szótárban", self.chain_ch.sent[-1])
        (await self.word(2, "tök")).add_reaction.assert_awaited_with("✅")
        (await self.word(1, "kosz")).add_reaction.assert_awaited_with("✅")
        (await self.word(2, "szék")).add_reaction.assert_awaited_with("✅")  # “sz” after “kosz”
        await self.word(1, "kosz")
        self.assertIn("már volt", self.chain_ch.sent[-1])
        twice = await self.word(2, "kalap")
        self.assertIn("kétszer", self.chain_ch.sent[-1])
        twice.delete.assert_awaited_once()
        cfg = await self.db.get_wordchain_settings(GID)
        self.assertEqual((cfg["last_word"], cfg["chain_length"]), ("szék", 6))

    async def test_proper_nouns(self):
        (await self.word(1, "Nílus")).add_reaction.assert_awaited_with("✅")
        szeged = await self.word(2, "Szeged")            # “Nílus” ends in “s”, and “sz” is a different letter
        szeged.delete.assert_awaited_once()
        (await self.word(2, "Sopron")).add_reaction.assert_awaited_with("✅")
        await self.db.update_wordchain_settings(GID, allow_names=0)
        self.cog.invalidate(GID)
        rejected = await self.word(1, "Nándor")
        rejected.delete.assert_awaited_once()
        self.assertIn("tulajdonnév", self.chain_ch.sent[-1])
        (await self.word(1, "nap")).add_reaction.assert_awaited_with("✅")

    async def test_accents_reset_and_admin_word(self):
        await self.word(1, "kutya")
        (await self.word(2, "ágy")).add_reaction.assert_awaited_with("✅")  # a = á by default
        await self.db.update_wordchain_settings(GID, merge_accents=0, reset_on_fail=1)
        self.cog.invalidate(GID)
        await self.word(1, "gyerek")
        broken = await self.word(2, "alma")  # must start with k
        broken.add_reaction.assert_awaited_with("❌")
        cfg = await self.db.get_wordchain_settings(GID)
        self.assertEqual((cfg["last_word"], cfg["chain_length"], cfg["record"]), (None, 0, 3))
        self.assertFalse(await self.db.wordchain_word_used(GID, "kutya"))
        old = await self.db.get_wordchain_settings(GID)
        await self.db.update_wordchain_settings(GID, last_word="rúzs")
        await self.cog.after_save(self.guild, "chain", old)
        self.assertIn("**ZS**", self.chain_ch.sent[-1])
        (await self.word(1, "zsiráf")).add_reaction.assert_awaited_with("✅")


class Dashboard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "d.db")
        await self.db.connect()
        chans = {COUNT_CH: FakeChannel(COUNT_CH), CHAIN_CH: FakeChannel(CHAIN_CH)}
        guild = MagicMock(spec=discord.Guild)
        guild.id, guild.name, guild.owner_id, guild.icon = GID, "Blackhu Birodalma", 0, None
        guild.get_channel = lambda i: chans.get(i)
        guild.channels, guild.roles, guild.text_channels, guild.members = list(chans.values()), [], list(chans.values()), []
        guild.me = SimpleNamespace(nick=None, top_role=None, guild_permissions=SimpleNamespace(
            manage_guild=True, kick_members=True, ban_members=True))
        admin = SimpleNamespace(id=ADMIN, guild_permissions=SimpleNamespace(manage_guild=True), display_name="Bence")
        guild.get_member = lambda i: admin if i == ADMIN else None
        guild.member_count, guild.premium_subscription_count, guild.premium_tier = 151, 0, 0
        guild.created_at = datetime(2022, 9, 14, tzinfo=timezone.utc)
        guild.default_role, guild.description, guild.afk_timeout, guild.afk_channel = object(), None, 300, None
        guild.system_channel, guild.verification_level = None, discord.VerificationLevel.none
        guild.emojis, guild.categories, guild.voice_channels, guild.stage_channels = [], [], [], []
        self.chans, self.guild = chans, guild
        bot = MagicMock()
        bot.db, bot.guilds, bot.latency, bot.user = self.db, [guild], 0.05, SimpleNamespace(id=999)
        bot.start_time = datetime.now(timezone.utc)
        bot.get_guild = lambda i: guild if i == GID else None
        bot.get_user, bot.fetch_user = (lambda i: None), AsyncMock(return_value=None)
        bot.tree.get_commands.return_value = []
        self.cog = cg.ChannelGamesCog(bot)
        bot.get_cog = lambda name: self.cog if name == "Csatorna játékok" else None
        self.patches = [patch.object(Config, "OWNER_ID", 111), patch.object(Config, "DASHBOARD_PORT", 18772),
                        patch.object(Config, "DASHBOARD_HOST", "127.0.0.1"), patch.object(discord, "TextChannel", FakeChannel)]
        for x in self.patches:
            x.start()
        self.dash = server.Dashboard(bot)
        await self.dash.start()
        self.base = f"http://127.0.0.1:18772/api/guild/{GID}"

    async def asyncTearDown(self):
        await self.dash.stop()
        for x in self.patches:
            x.stop()
        await self.db.close()
        self.tmp.cleanup()

    async def test_sections(self):
        async with aiohttp.ClientSession(cookies={server.COOKIE: server.sign(ADMIN, 60, "session")},
                                         headers={"X-Vantiq": "1"}) as s:
            count = {"enabled": True, "channel_id": str(COUNT_CH), "current": 1500, "no_double": True,
                     "reset_on_fail": True, "numbers_only": True}
            async with s.post(f"{self.base}/counting", json=count) as r:
                self.assertTrue((await r.json())["ok"])
            self.assertIn("**1501**", self.chans[COUNT_CH].sent[-1])
            async with s.post(f"{self.base}/counting", json=count) as r:  # same value again: no new notice
                self.assertTrue((await r.json())["ok"])
            self.assertEqual(len(self.chans[COUNT_CH].sent), 1)
            chain = {"enabled": True, "channel_id": str(COUNT_CH), "last_word": "", "no_double": True, "no_repeat": True,
                     "merge_accents": True, "reset_on_fail": False, "custom_words": []}
            async with s.post(f"{self.base}/wordchain", json=chain) as r:
                self.assertIn("channel_id", (await r.json())["errors"])  # the counting channel
            chain["channel_id"] = str(CHAIN_CH)
            async with s.post(f"{self.base}/wordchain", json={**chain, "last_word": "almák"}) as r:
                self.assertIn("last_word", (await r.json())["errors"])
            async with s.post(f"{self.base}/wordchain", json={**chain, "custom_words": ["két szó"]}) as r:
                self.assertIn("custom_words", (await r.json())["errors"])
            async with s.post(f"{self.base}/wordchain", json={**chain, "last_word": "Szkibidi",
                                                              "custom_words": ["Szkibidi"]}) as r:
                self.assertTrue((await r.json())["ok"])
            row = await self.db.get_wordchain_settings(GID)
            self.assertEqual((row["last_word"], json.loads(row["custom_words"])), ("szkibidi", ["szkibidi"]))
            self.assertIn("**I**", self.chans[CHAIN_CH].sent[-1])
            async with s.get(self.base) as r:
                values = (await r.json())["values"]
                self.assertEqual(values["counting"]["current"], 1500)
                self.assertNotIn("_info", values["counting"])


if __name__ == "__main__":
    unittest.main()
