"""Honeypot channel: who is exempt, softban / kick on a post, one action per spam burst, warning message, dashboard."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.cogs import honeypot as hp  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.dashboard import server  # noqa: E402
from config import Config  # noqa: E402

GID = 1019691417678921748
TRAP, CHAT, OTHER = 700000000000000901, 700000000000000902, 700000000000000903
VIP = 700000000000000911
OWNER, ADMIN, SPAMMER, BOT_ID = 100, 222, 333, 999


class Role:
    def __init__(self, rid: int, position: int) -> None:
        self.id, self.position = rid, position

    def __ge__(self, other: "Role") -> bool:
        return self.position >= other.position


def perms(**kw):
    base = dict(administrator=False, manage_guild=False, manage_messages=False, kick_members=False, ban_members=False)
    base.update(kw)
    return SimpleNamespace(**base)


class FakeMember:
    def __init__(self, uid: int, guild, *, bot=False, p=None, roles=(), top=1) -> None:
        self.id, self.guild, self.bot = uid, guild, bot
        self.guild_permissions = p or perms()
        self.roles = list(roles)
        self.top_role = Role(0, top)
        self.joined_at = datetime.now(timezone.utc) - timedelta(minutes=3)
        self.created_at = datetime.now(timezone.utc) - timedelta(days=2)
        self.display_avatar = SimpleNamespace(url="https://cdn.discordapp.com/a.png")
        self.dms: list[str] = []
        self.kick = AsyncMock()

    def __str__(self):
        return f"user{self.id}"

    async def send(self, text):
        self.dms.append(text)


class FakeText:
    def __init__(self, cid, name):
        self.id, self.name, self.sent, self.msgs = cid, name, [], {}

    def permissions_for(self, _m):
        return SimpleNamespace(view_channel=True, manage_messages=True, send_messages=True)

    async def send(self, **kw):
        msg = SimpleNamespace(id=self.id + 50 + len(self.sent), kw=kw, deleted=False, edits=[])

        async def delete():
            msg.deleted = True
            self.msgs.pop(msg.id, None)

        async def edit(**k):
            msg.edits.append(k)
        msg.delete, msg.edit = delete, edit
        self.sent.append(msg)
        self.msgs[msg.id] = msg
        return msg

    async def fetch_message(self, mid):
        if mid not in self.msgs:
            raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "nf")
        return self.msgs[mid]


def make_guild():
    chans = {TRAP: FakeText(TRAP, "ne-írj-ide"), CHAT: FakeText(CHAT, "chat"), OTHER: FakeText(OTHER, "logs")}
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.name, guild.owner_id, guild.icon = GID, "Blackhu Birodalma", OWNER, None
    guild.get_channel = lambda i: chans.get(i)
    guild.channels = list(chans.values())
    vip = SimpleNamespace(id=VIP, name="VIP", managed=False, is_default=lambda: False, colour="#fff")
    guild.roles = [vip]
    guild.get_role = lambda i: vip if i == VIP else None
    guild.me = SimpleNamespace(nick=None, top_role=Role(1, 10), guild_permissions=perms(kick_members=True, ban_members=True,
                                                                             manage_guild=True))
    guild.ban, guild.unban = AsyncMock(), AsyncMock()
    members: dict[int, FakeMember] = {}
    guild.get_member = lambda i: members.get(i)
    guild.default_role = object()
    guild.description, guild.afk_timeout, guild.afk_channel, guild.system_channel = None, 300, None, None
    guild.verification_level = discord.VerificationLevel.none
    guild.emojis, guild.categories, guild.voice_channels, guild.stage_channels = [], [], [], []
    guild.member_count, guild.premium_subscription_count, guild.premium_tier = 151, 0, 0
    guild.created_at = datetime(2022, 9, 14, tzinfo=timezone.utc)
    guild.members, guild.text_channels = [], list(chans.values())
    return guild, chans, members


def message(guild, author, channel_id, content="FREE NITRO discord.gift/abc"):
    msg = MagicMock()
    msg.guild, msg.author, msg.content, msg.webhook_id = guild, author, content, None
    msg.channel = SimpleNamespace(id=channel_id)
    msg.delete = AsyncMock()
    return msg


class Logic(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for name, fake in (("TextChannel", FakeText), ("Member", FakeMember)):
            p = patch.object(discord, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "h.db")
        await self.db.connect()
        await self.db.update_guild_settings(GID, language="hu")
        await self.db.update_honeypot_settings(GID, enabled=1, channel_id=TRAP, action="softban", delete_hours=2,
                                               ignored_roles=json.dumps([VIP]))
        self.guild, self.chans, self.members = make_guild()
        bot = MagicMock()
        bot.db, bot.user = self.db, SimpleNamespace(id=BOT_ID)
        bot.get_cog = lambda name: None  # no log cog: falls back to guild settings
        self.cog = hp.HoneypotCog(bot)

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_exemptions(self):
        cfg = await self.cog.config(GID)
        g = self.guild
        cases = {
            "bot": FakeMember(1, g, bot=True), "owner": FakeMember(OWNER, g),
            "staff": FakeMember(2, g, p=perms(manage_messages=True)),
            "ignored_role": FakeMember(3, g, roles=[SimpleNamespace(id=VIP)]),
            "hierarchy": FakeMember(4, g, top=10),
        }
        for want, member in cases.items():
            self.assertEqual(self.cog.exempt(member, cfg), want)
        self.assertIsNone(self.cog.exempt(FakeMember(SPAMMER, g), cfg))

    async def test_softban_once_per_burst(self):
        spammer = FakeMember(SPAMMER, self.guild)
        self.members[SPAMMER] = spammer
        first = message(self.guild, spammer, TRAP)
        await self.cog.on_message(first)
        first.delete.assert_awaited_once()
        self.guild.ban.assert_awaited_once()
        self.assertEqual(self.guild.ban.await_args.kwargs["delete_message_seconds"], 7200)
        self.guild.unban.assert_awaited_once()
        self.assertIn("csapda csatornába", spammer.dms[0])  # told before the kick
        second = message(self.guild, spammer, TRAP)
        await self.cog.on_message(second)
        second.delete.assert_awaited_once()
        self.guild.ban.assert_awaited_once()  # same burst: no second ban
        self.assertEqual((await self.db.get_honeypot_settings(GID))["caught"], 1)
        case = await self.db.fetch_one("SELECT action, reason FROM mod_cases WHERE guild_id = ?", (GID,))
        self.assertEqual(case["action"], "Softban (Csapda)")

    async def test_other_channel_staff_and_kick(self):
        spammer = FakeMember(SPAMMER, self.guild)
        elsewhere = message(self.guild, spammer, CHAT)
        await self.cog.on_message(elsewhere)
        elsewhere.delete.assert_not_awaited()
        mod = FakeMember(5, self.guild, p=perms(administrator=True))
        msg = message(self.guild, mod, TRAP, "teszt")
        await self.cog.on_message(msg)
        msg.delete.assert_not_awaited()  # staff may write there (e.g. to fix the warning)
        await self.db.update_honeypot_settings(GID, action="kick")
        self.cog.invalidate(GID)
        await self.cog.on_message(message(self.guild, spammer, TRAP))
        spammer.kick.assert_awaited_once()
        self.guild.ban.assert_not_awaited()
        await self.db.update_honeypot_settings(GID, enabled=0)
        self.cog.invalidate(GID)
        late = message(self.guild, FakeMember(777, self.guild), TRAP)
        await self.cog.on_message(late)
        late.delete.assert_not_awaited()

    async def test_warning_message_follows_settings(self):
        await self.cog.after_save(self.guild)
        warn = self.chans[TRAP].sent[0]
        self.assertIn("ne írj", warn.kw["embed"].title.lower())
        await self.cog.after_save(self.guild)
        self.assertEqual(len(self.chans[TRAP].sent), 1)  # already there: edited, not reposted
        await self.db.update_honeypot_settings(GID, channel_id=CHAT)
        await self.cog.after_save(self.guild)
        self.assertTrue(warn.deleted)
        self.assertEqual(len(self.chans[CHAT].sent), 1)
        await self.db.update_honeypot_settings(GID, enabled=0)
        await self.cog.after_save(self.guild)
        self.assertTrue(self.chans[CHAT].sent[0].deleted)
        self.assertIsNone((await self.db.get_honeypot_settings(GID))["warning_message_id"])

    async def test_problems(self):
        self.guild.me.guild_permissions.ban_members = False
        cfg = await self.db.get_honeypot_settings(GID)
        self.assertIn("A botnak nincs Tagok kitiltása joga.", self.cog.problems(self.guild, cfg))


class Dashboard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for name, fake in (("TextChannel", FakeText), ("Member", FakeMember)):
            p = patch.object(discord, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "d.db")
        await self.db.connect()
        self.guild, self.chans, self.members = make_guild()
        self.members[ADMIN] = FakeMember(ADMIN, self.guild, p=perms(manage_guild=True))
        self.members[ADMIN].display_name = "Bence"
        bot = MagicMock()
        bot.db, bot.guilds, bot.latency, bot.user = self.db, [self.guild], 0.05, SimpleNamespace(id=BOT_ID)
        bot.start_time = datetime.now(timezone.utc)
        bot.get_guild = lambda i: self.guild if i == GID else None
        bot.get_user = lambda i: None
        bot.fetch_user = AsyncMock(return_value=None)
        bot.tree.get_commands.return_value = []
        self.cog = hp.HoneypotCog(bot)
        bot.get_cog = lambda name: self.cog if name == "Csapda csatorna" else None
        self.patches = [patch.object(Config, "OWNER_ID", 111), patch.object(Config, "DASHBOARD_PORT", 18770),
                        patch.object(Config, "DASHBOARD_HOST", "127.0.0.1")]
        for p in self.patches:
            p.start()
        self.dash = server.Dashboard(bot)
        await self.dash.start()
        self.base = f"http://127.0.0.1:18770/api/guild/{GID}"

    async def asyncTearDown(self):
        await self.dash.stop()
        for p in self.patches:
            p.stop()
        await self.db.close()
        self.tmp.cleanup()

    async def test_save(self):
        async with aiohttp.ClientSession(cookies={server.COOKIE: server.sign(ADMIN, 60, "session")},
                                         headers={"X-Vantiq": "1"}) as s:
            async with s.post(f"{self.base}/honeypot", json={"enabled": True, "channel_id": ""}) as r:
                self.assertEqual(r.status, 400)
                self.assertIn("channel_id", (await r.json())["errors"])
            async with s.post(f"{self.base}/honeypot", json={"action": "nuke"}) as r:
                self.assertEqual(r.status, 400)
            body = {"enabled": True, "channel_id": str(TRAP), "action": "softban", "delete_hours": 1,
                    "notify_user": True, "post_warning": True, "ignored_roles": [str(VIP)]}
            async with s.post(f"{self.base}/honeypot", json=body) as r:
                self.assertTrue((await r.json())["ok"])
            row = await self.db.get_honeypot_settings(GID)
            self.assertEqual((row["enabled"], row["channel_id"], json.loads(row["ignored_roles"])), (1, TRAP, [VIP]))
            self.assertEqual(len(self.chans[TRAP].sent), 1)  # the warning went out on save
            async with s.get(self.base) as r:
                values = (await r.json())["values"]["honeypot"]
                self.assertEqual((values["channel_id"], values["action"], values["_caught"]), (str(TRAP), "softban", 0))


if __name__ == "__main__":
    unittest.main()
