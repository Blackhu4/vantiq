"""Statistics channels: templates, values, rate-limited renames, create / take over, dashboard API. Offline."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.cogs import server_counters as sc  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.dashboard import server  # noqa: E402
from config import Config  # noqa: E402

GID, VOICE, ROLE, ADMIN = 1019691417678921748, 700000000000000001, 700000000000000002, 222
VALUES = {"members": "151", "bots": "12", "created": "2022.09.14."}


class Templates(unittest.TestCase):
    def test_render(self):
        self.assertEqual(sc.render("Összes felhasználó : {members}", VALUES), "Összes felhasználó : 151")
        self.assertEqual(sc.render("Szerver készült : {created}", VALUES), "Szerver készült : 2022.09.14.")
        self.assertEqual(sc.render("VIP: {role:%d}" % ROLE, VALUES, {ROLE: 7}), "VIP: 7")
        self.assertEqual(sc.render("{role:%d} x" % ROLE, VALUES, {}), "? x")
        self.assertEqual(sc.render("{nope} {members}", VALUES), "{nope} 151")
        self.assertEqual(sc.render("   ", VALUES), "-")
        self.assertEqual(len(sc.render("x" * 99 + "{members}", VALUES)), 100)
        self.assertEqual(sc.fmt_number(12345), "12 345")

    def test_check_template(self):
        self.assertEqual(sc.check_template("  👥   Tagok: {members} "), "👥 Tagok: {members}")
        for bad in ("", "x" * 101, "Tagok: {tagok}"):
            with self.assertRaises(sc.CounterError, msg=bad):
                sc.check_template(bad)


class FakeVoice:
    def __init__(self, cid: int, name: str, *, manage: bool = True) -> None:
        self.id, self.name, self.members = cid, name, [object(), object()]
        self.renames: list[str] = []
        self._manage = manage

    def permissions_for(self, _m):
        return SimpleNamespace(manage_channels=self._manage)

    async def edit(self, *, name, reason=None):
        self.renames.append(name)
        self.name = name

    async def delete(self, reason=None):
        self.deleted = True


def make_guild(channels: dict[int, FakeVoice]) -> MagicMock:
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.name, guild.owner_id, guild.icon = GID, "Blackhu | Birodalma", 0, None
    guild.member_count, guild.premium_subscription_count, guild.premium_tier = 151, 3, 1
    guild.created_at = datetime(2022, 9, 14, 19, 29, tzinfo=timezone.utc)
    guild.members = [SimpleNamespace(bot=i < 12) for i in range(151)]
    guild.voice_channels, guild.stage_channels = list(channels.values()), []
    role = MagicMock(spec=discord.Role); role.id, role.name, role.members, role.colour, role.managed = ROLE, "VIP", [1, 2, 3], "#fff", False
    role.is_default.return_value = False
    guild.roles, guild.emojis, guild.categories = [role], [], []
    guild.channels = list(channels.values())
    guild.get_channel = lambda i: channels.get(i)
    guild.get_role = lambda i: role if i == ROLE else None
    class Me:  # hashable like a real Member (used as a permission-overwrite key)
        guild_permissions = SimpleNamespace(manage_channels=True, manage_guild=True)
        nick = None
    guild.me = Me()
    guild.default_role = object()
    admin = SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True), display_name="Bence")
    guild.get_member = lambda i: admin if i == ADMIN else None
    guild.description, guild.afk_timeout, guild.afk_channel, guild.system_channel = None, 300, None, None
    guild.verification_level = discord.VerificationLevel.none

    async def create_voice_channel(name, **kw):
        ch = FakeVoice(VOICE + 100 + len(channels), name)
        channels[ch.id] = ch
        return ch
    guild.create_voice_channel = create_voice_channel
    guild.create_category = AsyncMock(return_value=SimpleNamespace(id=5, name=sc.CATEGORY_NAME))
    return guild


class CounterLogic(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        patcher = patch.object(discord, "VoiceChannel", FakeVoice)  # isinstance checks accept the fake
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "c.db")
        await self.db.connect()
        await self.db.update_guild_settings(GID, language="hu")
        self.channels = {VOICE: FakeVoice(VOICE, "Összes felhasználó : 146")}
        self.guild = make_guild(self.channels)
        bot = MagicMock()
        bot.db = self.db
        bot.get_guild = lambda i: self.guild if i == GID else None
        bot.fetch_guild = AsyncMock(return_value=SimpleNamespace(approximate_presence_count=42))
        self.cog = sc.ServerCountersCog(bot)

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_values(self):
        v = await self.cog.values(self.guild)
        self.assertEqual((v["members"], v["bots"], v["humans"], v["online"], v["in_voice"]), ("151", "12", "139", "42", "2"))
        self.assertEqual((v["created"], v["boosts"], v["boost_level"]), ("2022.09.14.", "3", "1"))

    async def test_take_over_existing_and_rate_limit(self):
        row = await self.cog.create(self.guild, "Összes felhasználó : {members}", channel_id=VOICE)
        ch = self.channels[VOICE]
        self.assertEqual(ch.renames, ["Összes felhasználó : 151"])  # taken over: renamed right away
        self.guild.member_count = 152
        self.cog._values.clear()
        row = await self.db.get_stat_channel(GID, row["id"])
        await self.cog.apply(self.guild, row)
        self.assertEqual(len(ch.renames), 1)  # within 5.5 minutes: Discord would refuse, so we wait
        await self.db.update_stat_channel(GID, row["id"], last_update=int(time.time()) - sc.MIN_RENAME_GAP - 1)
        await self.cog.apply(self.guild, await self.db.get_stat_channel(GID, row["id"]))
        self.assertEqual(ch.renames[-1], "Összes felhasználó : 152")
        await self.db.update_stat_channel(GID, row["id"], last_update=0)
        await self.cog.apply(self.guild, await self.db.get_stat_channel(GID, row["id"]))
        self.assertEqual(len(ch.renames), 2)  # unchanged number: no rename wasted
        with self.assertRaises(sc.CounterError):
            await self.cog.create(self.guild, "{members}", channel_id=VOICE)  # already a counter

    @unittest.skip("needs limits that this edition does not have")
    async def test_create_new_and_errors(self):
        row = await self.cog.create(self.guild, "🤖 Botok: {bots}")
        self.assertEqual(self.channels[int(row["channel_id"])].name, "🤖 Botok: 12")
        self.guild.create_category.assert_awaited_once()
        self.channels[VOICE]._manage = False
        with self.assertRaises(sc.CounterError):
            await self.cog.create(self.guild, "x {members}", channel_id=VOICE)  # no Manage Channels there
        for _ in range(Config.FREE_STAT_CHANNELS - 1):
            await self.cog.create(self.guild, "{members}")
        with self.assertRaises(sc.CounterError):
            await self.cog.create(self.guild, "{members}")  # free limit
        del self.channels[int(row["channel_id"])]
        err = await self.cog.apply(self.guild, await self.db.get_stat_channel(GID, row["id"]))
        self.assertIn("törölve", err)
        self.assertTrue(await self.cog.remove(self.guild, row["id"]))


class DashboardCounters(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        patcher = patch.object(discord, "VoiceChannel", FakeVoice)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "d.db")
        await self.db.connect()
        self.channels = {VOICE: FakeVoice(VOICE, "régi név")}
        guild = make_guild(self.channels)
        bot = MagicMock()
        bot.db, bot.guilds, bot.latency, bot.user = self.db, [guild], 0.05, None
        bot.start_time = datetime.now(timezone.utc)
        bot.get_guild = lambda i: guild if i == GID else None
        bot.get_user = lambda i: None
        bot.fetch_user = AsyncMock(return_value=None)
        bot.fetch_guild = AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=500, reason="x"), "x"))
        bot.tree.get_commands.return_value = []
        self.cog = sc.ServerCountersCog(bot)
        bot.get_cog = lambda name: self.cog if name == "Statisztika csatornák" else None
        self.patches = [patch.object(Config, "OWNER_ID", 111), patch.object(Config, "DASHBOARD_PORT", 18768),
                        patch.object(Config, "DASHBOARD_HOST", "127.0.0.1")]
        for p in self.patches:
            p.start()
        self.dash = server.Dashboard(bot)
        await self.dash.start()
        self.base = f"http://127.0.0.1:18768/api/guild/{GID}/counters"

    async def asyncTearDown(self):
        await self.dash.stop()
        for p in self.patches:
            p.stop()
        await self.db.close()
        self.tmp.cleanup()

    async def test_api(self):
        async with aiohttp.ClientSession(cookies={server.COOKIE: server.sign(ADMIN, 60, "session")},
                                         headers={"X-Vantiq": "1"}) as s:
            async with s.get(self.base) as r:
                data = await r.json()
                self.assertEqual(next(v["value"] for v in data["variables"] if v["key"] == "online"), "?")
                self.assertEqual(data["role_counts"], {str(ROLE): 3})
            async with s.post(f"{self.base}/preview", json={"template": "👥 {members} · VIP {role:%d}" % ROLE}) as r:
                self.assertEqual((await r.json())["preview"], "👥 151 · VIP 3")
            async with s.post(self.base, json={"template": "{members}", "mode": "existing", "channel_id": ""}) as r:
                self.assertEqual(r.status, 400)
            async with s.post(self.base, json={"template": "Összes felhasználó : {members}", "mode": "existing",
                                               "channel_id": str(VOICE)}) as r:
                data = await r.json()
                self.assertEqual(r.status, 200, data)
                cid = data["items"][0]["id"]
                self.assertEqual(data["items"][0]["preview"], "Összes felhasználó : 151")
            self.assertEqual(self.channels[VOICE].name, "Összes felhasználó : 151")
            async with s.post(f"{self.base}/{cid}", json={"template": "{tagok}"}) as r:
                self.assertEqual(r.status, 400)
            async with s.delete(f"{self.base}/{cid}?delete_channel=0") as r:
                self.assertEqual((await r.json())["items"], [])
            self.assertFalse(hasattr(self.channels[VOICE], "deleted"))


if __name__ == "__main__":
    unittest.main()
