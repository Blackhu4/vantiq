"""Server log routing: per-category channels, per-event switches, diagnostics, dashboard API. Offline."""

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

from bot.cogs import logging as logs  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.dashboard import server  # noqa: E402
from config import Config  # noqa: E402

GID, MAIN, MSGS, OTHER, GONE, ADMIN = 900000000000000001, 801, 802, 803, 804, 222


class Routing(unittest.TestCase):
    def test_parse_and_route(self):
        raw = json.dumps({"channels": {"messages": str(MSGS), "bogus": "1"}, "disabled": ["voice_join", "nope"],
                          "ignored_channels": [str(OTHER)], "ignore_bots": False})
        cfg = logs.parse_config(MAIN, raw)
        self.assertEqual(cfg["channels"], {"messages": MSGS})
        self.assertEqual(cfg["disabled"], ["voice_join"])
        self.assertEqual((cfg["ignored_channels"], cfg["ignore_bots"]), ([OTHER], False))
        self.assertEqual(logs.channel_for_event(cfg, "message_delete"), MSGS)   # category channel
        self.assertEqual(logs.channel_for_event(cfg, "member_join"), MAIN)      # falls back to main
        self.assertIsNone(logs.channel_for_event(cfg, "voice_join"))            # switched off
        self.assertEqual(logs.channel_for_event(cfg, "misc"), MAIN)
        self.assertEqual(logs.parse_config(MAIN, logs.dump_config(cfg)), cfg)  # round trip
        self.assertEqual(logs.parse_config(None, "garbage")["main"], None)
        self.assertIsNone(logs.channel_for_event(logs.parse_config(None, None), "member_join"))

    def test_every_event_has_a_category(self):
        keys = [e[0] for c in logs.LOG_CATEGORIES for e in c[4]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertLessEqual(len(logs.LOG_CATEGORIES), 25)  # slash command choice limit


class FakeChannel:
    def __init__(self, cid: int, *, can_send: bool = True) -> None:
        self.id, self.name, self.sent = cid, f"ch{cid}", []
        self.mention = f"<#{cid}>"
        self._perms = SimpleNamespace(view_channel=True, send_messages=can_send, embed_links=True)

    def permissions_for(self, _member):
        return self._perms

    async def send(self, **kwargs):
        self.sent.append(kwargs)


def make_guild(channels: dict[int, FakeChannel]) -> MagicMock:
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.name, guild.owner_id, guild.icon = GID, "Teszt", 0, None
    guild.member_count, guild.premium_subscription_count = 5, 0
    guild.me = SimpleNamespace(nick=None, guild_permissions=SimpleNamespace(manage_guild=True, view_audit_log=False))
    guild.description, guild.afk_timeout, guild.afk_channel, guild.system_channel = None, 300, None, None
    guild.verification_level = discord.VerificationLevel.none
    text = []
    for cid in (MAIN, MSGS, OTHER):
        c = MagicMock(spec=discord.TextChannel); c.id, c.name = cid, f"ch{cid}"; text.append(c)
    guild.channels, guild.roles = text, []
    guild.get_channel = lambda i: next((c for c in text if c.id == i), None)
    guild.get_channel_or_thread = lambda i: channels.get(i)
    guild.fetch_channel = AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason="nf"), "gone"))
    guild.get_role = lambda i: None
    admin = SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True), display_name="Admin", mention="<@222>")
    guild.get_member = lambda i: admin if i == ADMIN else None
    return guild


class CogBehaviour(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "l.db")
        await self.db.connect()
        self.channels = {MAIN: FakeChannel(MAIN), MSGS: FakeChannel(MSGS), OTHER: FakeChannel(OTHER, can_send=False)}
        self.guild = make_guild(self.channels)
        bot = MagicMock()
        bot.db = self.db
        bot.get_guild = lambda i: self.guild if i == GID else None
        self.cog = logs.ServerLogsCog(bot)

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_routing_switches_and_cache(self):
        self.assertFalse(await self.cog.send_log(self.guild, title="x", event="member_join"))  # nothing configured
        await self.db.update_guild_settings(GID, log_channel_id=MAIN)
        self.assertFalse(await self.cog.send_log(self.guild, title="x", event="member_join"))  # cached for 30 s…
        self.cog.invalidate(GID)                                                               # …unless invalidated
        self.assertTrue(await self.cog.send_log(self.guild, title="📥 Tag Csatlakozott", event="member_join"))
        cfg = dict(await self.cog.config(GID))
        cfg["channels"] = {"messages": MSGS}
        cfg["disabled"] = ["voice_join"]
        await self.cog.save_config(GID, cfg)
        self.assertTrue(await self.cog.send_log(self.guild, title="x", event="message_edit"))
        self.assertFalse(await self.cog.send_log(self.guild, title="x", event="voice_join"))
        self.assertEqual((len(self.channels[MAIN].sent), len(self.channels[MSGS].sent)), (1, 1))
        self.assertEqual(self.channels[MAIN].sent[0]["embed"].title, "Member joined")  # guild language: English

    async def test_problems_are_reported_not_silent(self):
        await self.db.update_guild_settings(GID, log_channel_id=GONE)
        with self.assertLogs("bot.server_logs", "WARNING") as warned:
            self.assertFalse(await self.cog.send_log(self.guild, title="x", event="member_join"))
        self.assertIn("törölve", warned.output[0])
        cfg = dict(await self.cog.config(GID))
        cfg["main"], cfg["channels"] = MAIN, {"moderation": OTHER}
        await self.cog.save_config(GID, cfg)
        diag = {d["id"]: d["problem"] for d in await self.cog.diagnostics(self.guild)}
        self.assertIsNone(diag[MAIN])
        self.assertIn("Üzenetek küldése", diag[OTHER])
        results = await self.cog.send_tests(self.guild, None)
        self.assertEqual({r["id"]: r["ok"] for r in results}, {MAIN: True, OTHER: False})
        self.assertFalse(await self.cog.audit_log_ok(self.guild))

    async def test_ignored(self):
        await self.cog.save_config(GID, {**logs.default_config(), "main": MAIN, "ignored_channels": [OTHER]})
        self.assertTrue(await self.cog.ignored(self.guild, OTHER))
        self.assertTrue(await self.cog.ignored(self.guild, MAIN))           # never log the log channel itself
        self.assertTrue(await self.cog.ignored(self.guild, MSGS, is_bot=True))
        self.assertFalse(await self.cog.ignored(self.guild, MSGS))

    async def test_log_destination_helper(self):
        await self.cog.save_config(GID, {**logs.default_config(), "main": MAIN, "disabled": ["mod_case"]})
        bot = SimpleNamespace(get_cog=lambda n: self.cog, db=self.db)
        self.assertIsNone(await logs.log_destination(bot, self.guild, "mod_case"))
        self.assertIs(await logs.log_destination(bot, self.guild, "automod_action"), self.channels[MAIN])


class DashboardLogs(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "d.db")
        await self.db.connect()
        self.channels = {MAIN: FakeChannel(MAIN), MSGS: FakeChannel(MSGS)}
        guild = make_guild(self.channels)
        bot = MagicMock()
        bot.db, bot.guilds, bot.latency, bot.user = self.db, [guild], 0.05, None
        bot.start_time = datetime.now(timezone.utc)
        bot.get_guild = lambda i: guild if i == GID else None
        bot.get_user = lambda i: None
        bot.fetch_user = AsyncMock(return_value=None)
        bot.tree.get_commands.return_value = []
        self.cog = logs.ServerLogsCog(bot)
        bot.get_cog = lambda name: self.cog if name == "Szerver Logok" else None
        self.patches = [patch.object(Config, "OWNER_ID", 111), patch.object(Config, "DASHBOARD_PORT", 18767),
                        patch.object(Config, "DASHBOARD_HOST", "127.0.0.1")]
        for p in self.patches:
            p.start()
        self.dash = server.Dashboard(bot)
        await self.dash.start()
        self.base = f"http://127.0.0.1:18767/api/guild/{GID}/logs"

    async def asyncTearDown(self):
        await self.dash.stop()
        for p in self.patches:
            p.stop()
        await self.db.close()
        self.tmp.cleanup()

    async def test_get_save_test(self):
        async with aiohttp.ClientSession(cookies={server.COOKIE: server.sign(ADMIN, 60, "session")},
                                         headers={"X-Vantiq": "1"}) as s:
            async with s.get(self.base) as r:
                data = await r.json()
                self.assertEqual(data["main"], "")
                self.assertEqual(len(data["categories"]), len(logs.LOG_CATEGORIES))
            async with s.post(self.base, json={"main": str(MAIN), "channels": {"messages": str(MSGS), "voice": ""},
                                               "disabled": ["voice_join"], "ignored_channels": [str(MSGS)],
                                               "ignore_bots": False}) as r:
                data = await r.json()
                self.assertEqual(r.status, 200, data)
                cats = {c["key"]: c for c in data["categories"]}
                self.assertEqual(cats["messages"]["channel_id"], str(MSGS))
                self.assertFalse(next(e for e in cats["voice"]["events"] if e["key"] == "voice_join")["enabled"])
                self.assertEqual(data["ignored_channels"], [str(MSGS)])
            async with s.post(self.base, json={"main": "1", "disabled": ["hack"], "channels": {"x": "1"}}) as r:
                self.assertEqual(set((await r.json())["errors"]), {"main", "disabled", "channels"})
            async with s.post(f"{self.base}/test") as r:
                data = await r.json()
                self.assertTrue(data["ok"], data)
            self.assertEqual(len(self.channels[MAIN].sent) + len(self.channels[MSGS].sent), 2)
            self.assertEqual(await self.db.get_guild_settings(GID) and (await self.db.get_guild_settings(GID))["log_channel_id"], MAIN)


if __name__ == "__main__":
    unittest.main()
