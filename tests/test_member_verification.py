"""Verification of new members, temporary roles and the ping number."""
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from bot.cogs import roles as rl
from bot.core.database import Database
from bot.services import verification as vf

GID = 1
ROLE, NEW, PANEL = 900, 901, 902


def role(rid, position, **rights):
    r = MagicMock(spec=discord.Role)
    r.id, r.position, r.name, r.managed, r.mention = rid, position, f"r{rid}", False, f"<@&{rid}>"
    r.permissions = discord.Permissions(**rights)
    r.is_default.return_value = False
    r.__lt__ = lambda a, b: a.position < b.position
    r.__ge__ = lambda a, b: a.position >= b.position
    return r


class Discordish(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        await self.db.connect()
        self.bot = SimpleNamespace(db=self.db)
        self.verified, self.newbie, self.top, self.boss = role(ROLE, 3), role(NEW, 2), role(1, 10), role(2, 5, ban_members=True)
        g = self.guild = MagicMock(spec=discord.Guild)
        g.id, g.name, g.owner_id = GID, "Guild", 5
        g.get_role = lambda i: {ROLE: self.verified, NEW: self.newbie, 2: self.boss}.get(i)
        g.me = SimpleNamespace(top_role=self.top, guild_permissions=discord.Permissions.all())
        self.bot.get_guild = lambda i: g if i == GID else None
        m = self.member = MagicMock(spec=discord.Member)
        m.id, m.guild, m.roles, m.bot, m.name, m.mention, m.top_role = 77, g, [], False, "zay", "<@77>", role(0, 0)
        m.created_at, m.joined_at = datetime.now(timezone.utc) - timedelta(days=100), datetime.now(timezone.utc) - timedelta(minutes=30)
        m.guild_permissions = discord.Permissions.none()
        m.add_roles, m.remove_roles, m.kick = AsyncMock(), AsyncMock(), AsyncMock()
        g.members, g.get_member = [m], lambda i: m if i == 77 else None
        await self.db.update_extras(GID, verify_enabled=1, verify_role_id=ROLE, verify_new_role_id=NEW, verify_channel_id=PANEL, verify_since=1)
        vf._wrong.clear()
        vf._codes.clear()

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    def interaction(self):
        i = MagicMock()
        i.client, i.user, i.guild, i.guild_id = self.bot, self.member, self.guild, GID
        i.response = MagicMock(send_message=AsyncMock(), defer=AsyncMock(), edit_message=AsyncMock(), send_modal=AsyncMock())
        i.response.is_done.return_value = False
        i.followup.send = AsyncMock()
        return i


class Verification(Discordish):
    async def test_code_mode(self):
        i = self.interaction()
        await vf.begin(i)
        code = vf._codes[(GID, 77)][0]
        self.assertEqual(len(code), vf.CODE_LENGTH)
        self.assertIn("file", i.response.send_message.call_args.kwargs)
        self.member.roles = [self.newbie]
        await vf.answer(self.interaction(), code, "code")
        self.member.add_roles.assert_awaited_once()
        self.assertIs(self.member.add_roles.call_args.args[0], self.verified)
        self.assertIs(self.member.remove_roles.call_args.args[0], self.newbie)
        self.assertEqual((await self.db.fetch_one("SELECT COUNT(*) AS n FROM verified"))["n"], 1)

    async def test_wrong_answers_lock_or_kick(self):
        for fail in ("wait", "kick"):
            await self.db.update_extras(GID, verify_fail=fail, verify_tries=2)
            vf._wrong.clear()
            for _ in range(2):
                vf._remember((GID, 77), "RIGHT")
                await vf.answer(self.interaction(), "WRONG", "code")
            self.assertEqual(self.member.kick.await_count, 1 if fail == "kick" else 0)
            vf._remember((GID, 77), "RIGHT")
            await vf.answer(self.interaction(), "RIGHT", "code")      # still locked, even with the right answer
            self.member.add_roles.assert_not_awaited()

    async def test_an_answer_counts_once(self):
        await vf.answer(self.interaction(), "", "code")   # nothing was asked
        self.member.add_roles.assert_not_awaited()

    async def test_young_account(self):
        await self.db.update_extras(GID, verify_min_age_days=365)
        i = self.interaction()
        await vf.begin(i)
        self.assertIn("365", i.response.send_message.call_args.args[0])

    async def test_every_mode_starts(self):
        for mode in ("button", "code", "math"):
            await self.db.update_extras(GID, verify_mode=mode)
            await vf.begin(self.interaction())
        self.member.add_roles.assert_awaited_once()    # only the button mode finishes at once

    async def test_powerful_roles_are_refused(self):
        await self.db.update_extras(GID, verify_role_id=2)
        self.assertIn("moderátori", vf.problem(self.guild, await vf.load(self.db, GID)))

    async def test_time_limit_only_for_new_members(self):
        await self.db.update_extras(GID, verify_kick_minutes=10, verify_since=int(time.time()))
        self.assertEqual(await self.db.verification_guilds(), [GID])
        self.assertEqual(await vf.sweep(self.bot, self.guild, await vf.load(self.db, GID)), 0)     # was here before
        await self.db.update_extras(GID, verify_since=1)
        self.assertEqual(await vf.sweep(self.bot, self.guild, await vf.load(self.db, GID)), 1)
        await self.db.update_extras(GID, verify_kick_minutes=0)
        self.assertEqual(await self.db.verification_guilds(), [])

    async def test_close_and_open_put_everything_back(self):
        def channel(cid, public):
            c = MagicMock()
            c.id, c.store = cid, {}
            c.permissions_for.return_value = SimpleNamespace(view_channel=public)
            c.overwrites_for = lambda who: discord.PermissionOverwrite(view_channel=c.store.get(id(who)))
            async def put(who, overwrite=None, reason=None):
                c.store[id(who)] = overwrite.view_channel if overwrite else None
            c.set_permissions = put
            return c
        rooms = [channel(PANEL, True), channel(1, True), channel(2, False)]
        self.guild.channels, self.guild.get_channel = rooms, lambda i: next((c for c in rooms if c.id == i), None)
        self.assertEqual(await vf.close_channels(self.bot, self.guild, await vf.load(self.db, GID)), (1, 0))
        self.assertEqual((rooms[1].store[id(self.guild.default_role)], rooms[1].store[id(self.verified)], rooms[2].store), (False, True, {}))
        self.assertEqual(await vf.open_channels(self.bot, self.guild, await vf.load(self.db, GID)), (1, 0))
        self.assertIsNone(rooms[1].store[id(self.guild.default_role)])
        self.assertIsNone(rooms[1].store[id(self.verified)])


class TemporaryRoles(Discordish):
    async def test_rules(self):
        me = SimpleNamespace(id=5, top_role=role(3, 0))
        self.assertIsNone(rl.problem(self.guild, me, self.verified, "en"))        # the owner
        low = SimpleNamespace(id=6, top_role=role(3, 3))
        self.assertIn("lower", rl.problem(self.guild, low, self.verified, "en"))
        self.assertIn("above", rl.problem(self.guild, me, self.top, "en"))

    async def test_expires(self):
        cog = rl.RolesCog(self.bot)
        self.guild.unavailable = False
        await self.db.save_temp_role(GID, 77, ROLE, int(time.time()) - 1, 5)
        await self.db.save_temp_role(GID, 77, NEW, int(time.time()) + 500, 5)
        self.member.roles = [self.verified, self.newbie]
        await rl.RolesCog.expire.coro(cog)
        self.member.remove_roles.assert_awaited_once()
        self.assertEqual([r["role_id"] for r in await self.db.list_temp_roles(GID)], [NEW])


class Ping(unittest.TestCase):
    def test_reconnecting_shards_do_not_count(self):
        from bot.core.utils import ping_ms
        inf, nan = float("inf"), float("nan")
        for bot, wanted in ((SimpleNamespace(latency=inf), None), (SimpleNamespace(latency=nan), None), (SimpleNamespace(latency=.05), 50),
                            (SimpleNamespace(latency=inf, latencies=[(0, .04), (1, inf), (2, .06), (3, nan)]), 50), (SimpleNamespace(latency=nan, latencies=[]), None)):
            self.assertEqual(ping_ms(bot), wanted)


if __name__ == "__main__":
    unittest.main()
