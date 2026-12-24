import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from bot.cogs.levels import LevelsCog
from bot.core.database import Database
from bot.services import leveling


class Leveling(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "t.db"))
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_defaults_match_the_old_rules(self):
        r = await leveling.rules(self.db, 1)
        for n in (0, 1, 10, 50):
            self.assertEqual(leveling.xp_for_level(n, r), 5 * n * n + 50 * n + 100)

    async def test_custom_rules_and_skipped_level_rewards(self):
        await self.db.update_extras(1, xp_min=350, xp_max=350, level_base=100, level_linear=0, level_quadratic=0)
        cog = LevelsCog(SimpleNamespace(db=self.db))
        cog._handle_level_up = AsyncMock()
        message = MagicMock()
        message.guild.id, message.author.id, message.author.bot = 1, 2, False
        await cog.on_message(message)
        row = await self.db.fetch_one("SELECT xp, level FROM levels WHERE guild_id = 1 AND user_id = 2")
        self.assertEqual((row["level"], row["xp"]), (3, 50))
        cog._handle_level_up.assert_awaited_once_with(message.author, message.channel, 3, 0)

    async def test_voice_xp_needs_company(self):
        def member(uid, deaf=False, bot=False):
            return SimpleNamespace(id=uid, bot=bot, voice=SimpleNamespace(self_deaf=deaf, deaf=False))

        duo = SimpleNamespace(id=10, members=[member(1), member(2), member(3, deaf=True), member(4, bot=True)])
        alone = SimpleNamespace(id=11, members=[member(5), member(6, bot=True)])
        guild = SimpleNamespace(id=1, afk_channel=None, voice_channels=[duo, alone], stage_channels=[])
        cog = LevelsCog(SimpleNamespace(db=self.db))

        await cog._voice_guild(guild)   # off by default
        self.assertEqual(await self.db.fetch_all("SELECT user_id FROM levels"), [])

        await self.db.update_extras(1, voice_xp=10)
        await cog._voice_guild(guild)
        rows = await self.db.fetch_all("SELECT user_id, xp FROM levels ORDER BY user_id")
        self.assertEqual([(r["user_id"], r["xp"]) for r in rows], [(1, 10), (2, 10)])
