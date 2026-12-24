"""Bot permissions for roles (/permissions) and the bet limits of the casino."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from bot.cogs.casino import CasinoCog
from bot.core import fake_permissions as fp
from bot.core.database import Database
from bot.core.guild_commands import CommandLanguages

GID, ROLE = 100, 900


class TempDb(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()


class FakePermissionTests(TempDb):
    def member(self, uid, *roles):
        role = lambda i, position: {"id": str(i), "name": "r", "permissions": "0", "position": position, "color": 0, "hoist": False, "managed": False, "mentionable": False}  # noqa: E731
        state = MagicMock(shard_count=1, member_cache_flags=discord.MemberCacheFlags.none())
        guild = discord.Guild(state=state, data={"id": str(GID), "name": "g", "owner_id": "1", "roles": [role(GID, 0), role(ROLE, 1)]})
        user = {"id": str(uid), "username": "u", "discriminator": "0", "avatar": None, "global_name": None}
        return discord.Member(state=state, guild=guild, data={"user": user, "roles": [str(r) for r in roles], "joined_at": None, "deaf": False, "mute": False, "flags": 0})

    async def test_check(self):
        fp.install()
        bot = SimpleNamespace(db=self.db, command_languages=MagicMock())
        fakes = fp.FakePermissions(bot)
        await fakes.load()

        def ask(member, need, real=0):
            command = SimpleNamespace(root_parent=None, default_permissions=need)
            i = SimpleNamespace(guild_id=GID, user=member, permissions=discord.Permissions(real), command=command, guild=member.guild, _permissions=real)
            fp._granted.set(None)
            return fakes.check(i), i

        ban = discord.Permissions(ban_members=True)
        self.assertEqual(ask(self.member(5), ban)[0], 0)   # not used on this server: Discord decides
        await fakes.save(GID, ROLE, ban.value | discord.Permissions(administrator=True).value)
        self.assertEqual(fp.names(fakes.guilds[GID][ROLE]), ["ban_members"])   # Administrator is cut off
        bot.command_languages.changed.assert_called_once_with(GID)
        mod, other = self.member(5, ROLE), self.member(6)
        self.assertEqual(ask(other, ban)[0], ban.value)
        self.assertEqual(ask(other, None)[0], 0)
        missing, i = ask(mod, ban)
        self.assertEqual((missing, i._permissions), (0, ban.value))
        self.assertTrue(mod.guild_permissions.ban_members)          # inside this command
        self.assertFalse(other.guild_permissions.ban_members)
        self.assertNotEqual(ask(mod, discord.Permissions(administrator=True))[0], 0)
        self.assertEqual(ask(other, ban, ban.value)[0], 0)          # a real permission still counts
        fakes.open.add(GID)
        await fakes.save(GID, ROLE, 0)
        self.assertEqual(ask(other, ban)[0], ban.value)             # still guarded until Discord has the restricted list again
        fp._granted.set(None)
        self.assertFalse(mod.guild_permissions.ban_members)

    async def test_registered_list(self):
        commands = CommandLanguages(SimpleNamespace(fake_permissions=None))
        commands._base = [{"name": "ban", "description": "x", "type": 1, "default_member_permissions": 4}, {"name": "owner", "description": "x", "type": 1, "default_member_permissions": 8}]
        self.assertEqual([c["default_member_permissions"] for c in commands.payload("en")], [4, 8])
        self.assertEqual([c["default_member_permissions"] for c in commands.payload("en", True)], [None, 8])


class Casino(TempDb):
    async def test_bet_limits(self):
        cog = CasinoCog(SimpleNamespace(db=self.db))
        await self.db.add_coins(GID, 5, 10**9)

        async def bet(amount):
            cog._last.clear()
            i = SimpleNamespace(guild_id=GID, user=SimpleNamespace(id=5), response=SimpleNamespace(send_message=AsyncMock()))
            return await cog._start(i, amount) is not None
        self.assertFalse(await bet(50_001))
        self.assertTrue(await bet(50_000))
        self.assertFalse(await bet(5))


if __name__ == "__main__":
    unittest.main()
