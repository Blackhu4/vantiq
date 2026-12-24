"""Roles sold in the shop, and a check for undefined names in the source."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import discord  # noqa: E402

from bot.core.database import Database  # noqa: E402
from bot.core.reply_language import translate  # noqa: E402
from bot.services import shop

G, A, B = 700000000000000001, 800000000000000001, 800000000000000002


class Role(SimpleNamespace):
    def __ge__(self, other):
        return self.position >= other.position

    def is_default(self):
        return self.position == 0


def role(rid, position, **perms):
    return Role(id=rid, position=position, managed=False, permissions=discord.Permissions(**perms))


class Shop(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.folder.name) / "t.db")
        await self.db.connect()
        roles = {1: role(1, 1), 2: role(2, 2, administrator=True), 3: role(3, 3, ban_members=True), 9: role(9, 9)}
        self.guild = SimpleNamespace(id=G, me=SimpleNamespace(top_role=role(5, 5)), get_role=roles.get)

    async def asyncTearDown(self):
        await self.db.close()
        self.folder.cleanup()

    async def test_only_harmless_roles(self):
        await shop.save(self.db, self.guild, {"name": "ok", "price": 5, "role_id": "1"})
        for rid, text in (("2", "danger"), ("3", "danger"), ("9", "role"), ("77", "role"), ("x", "role")):
            with self.assertRaises(shop.ShopError) as caught:
                await shop.save(self.db, self.guild, {"name": "bad", "price": 5, "role_id": rid})
            self.assertEqual(str(caught.exception), shop.PROBLEMS[text], rid)

    async def test_input(self):
        for body in ({"name": " ", "price": 5}, {"name": "x", "price": 0}, {"name": "x", "price": "abc"}, {"name": "x", "price": 10 ** 12}):
            with self.assertRaises(shop.ShopError):
                await shop.save(self.db, self.guild, body)
        with self.assertRaises(shop.ShopError):
            await shop.save(self.db, self.guild, {"name": "x", "price": 1}, 12345)   # not an item of this server

    async def test_buying(self):
        item = await shop.save(self.db, self.guild, {"name": "Cookie", "price": 10, "stock": 2, "max_each": 1})
        self.assertEqual((await shop.buy(self.db, G, A, item))[0], "poor")
        for uid in (A, B):
            await self.db.add_coins(G, uid, 100)
        self.assertEqual((await shop.buy(self.db, G, A, item))[0], "ok")
        self.assertEqual((await shop.buy(self.db, G, A, item))[0], "limit")
        self.assertEqual((await shop.buy(self.db, G, B, item))[0], "ok")
        self.assertEqual((await shop.buy(self.db, G, B, item))[0], "stock")
        row = (await shop.items(self.db, G))[0]
        self.assertEqual((row["stock"], row["sold"]), (0, 2))
        await shop.save(self.db, self.guild, {"name": "Cookie", "price": 10, "active": False}, item)
        self.assertEqual((await shop.buy(self.db, G, B, item))[0], "missing")
        self.assertEqual((await shop.buy(self.db, G + 1, B, item))[0], "missing")   # another server
        await shop.remove(self.db, G, item)
        self.assertEqual(await shop.items(self.db, G), [])

    def test_answers_are_translated(self):
        for text in [*shop.PROBLEMS.values(), "❌ Ez a termék elfogyott.", "❌ Ebből már nem vehetsz többet."]:
            for lang in ("en", "de", "ja"):
                shown = text if text[0] == "❌" else f"❌ {text}"
                self.assertNotEqual(translate(shown, lang), shown)


class Sources(unittest.TestCase):
    def test_no_undefined_names(self):
        """1.4.0 shipped /rank without an import. pyflakes is optional, so the test is skipped without it."""
        try:
            import pyflakes  # noqa: F401
        except ImportError:
            self.skipTest("pyflakes is not installed")
        found = subprocess.run([sys.executable, "-m", "pyflakes", "bot", "config.py", "main.py"], capture_output=True, text=True, cwd=ROOT).stdout
        self.assertEqual([line for line in found.splitlines() if "undefined name" in line], [])


if __name__ == "__main__":
    unittest.main()
