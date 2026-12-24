"""MongoDB / Redis storage: moving in, restoring on a new machine, outages and two copies. Uses in-memory stand-ins."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("DISCORD_TOKEN", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.core import remote_store as rs
from bot.core.database import Database

try:
    import fakeredis
except ImportError:
    fakeredis = None
try:
    import mongomock
except ImportError:
    mongomock = None

BIG = 700000000000001000


class Cases:
    def store(self):
        raise NotImplementedError

    async def asyncSetUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.patch = patch("bot.core.database.open_store", lambda url, name: self.store())
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()

    async def open(self, name="a.db", url="x://"):
        (self.dir / name).parent.mkdir(exist_ok=True)
        db = Database(self.dir / name, url)
        await db.connect()
        return db

    async def test_existing_data_moves_and_comes_back(self):
        db = await self.open(url="")
        await db.update_guild_settings(BIG, language="hu")
        await db.add_coins(BIG, 2, 50)
        await db.close()
        db = await self.open()
        await db.add_coins(BIG, 2, 25)
        await db.add_media(BIG, "pic", "avatar", "image/png", b"\x00\xff" * 1000)
        self.assertEqual(await db.save_site_item("roadmap", {"title": "a"}), 1)   # triggers must not change the returned row id
        self.assertEqual(await db.save_site_item("roadmap", {"title": "b"}), 2)
        await db.delete_site_item("roadmap", 1)
        await db.executemany("INSERT INTO economy (guild_id, user_id, wallet) VALUES (9, ?, 1)", [(i,) for i in range(5000)])
        await db.execute("DELETE FROM economy WHERE guild_id = 9 AND user_id < 1000")
        (self.dir / "branding.json").write_text('{"name":"X"}')
        await db.close()
        db = await self.open("new/b.db")
        self.assertEqual(await db.get_language(BIG), "hu")
        self.assertEqual(await db.wallet(BIG, 2), 75)
        self.assertEqual((await db.get_media(BIG, "pic"))["data"], b"\x00\xff" * 1000)
        self.assertEqual([i["title"] for i in await db.list_site_items("roadmap")], ["b"])
        self.assertEqual((await db.fetch_one("SELECT COUNT(*) AS n FROM economy WHERE guild_id = 9"))["n"], 4000)
        self.assertEqual((self.dir / "new" / "branding.json").read_text(), '{"name":"X"}')
        await db.add_coins(BIG, 2, 5)
        await db.close()
        db = await self.open()   # the first machine is out of date now
        self.assertEqual(await db.wallet(BIG, 2), 80)
        self.assertEqual(len(list(self.dir.glob("a-before-sync-*"))), 1)
        await db.close()
        db = await self.open()   # and up to date now: nothing is replaced
        self.assertEqual(len(list(self.dir.glob("a-before-sync-*"))), 1)
        await db.close()

    async def test_outage_keeps_changes(self):
        db = await self.open()
        await db.add_coins(1, 1, 10)
        while await db.remote.push():
            pass
        with patch.object(type(db.remote.store), "write", side_effect=ConnectionError("down")):
            await db.add_coins(1, 1, 5)
            with self.assertRaises(ConnectionError):
                await db.remote.push()
            await db.close()
        db = await self.open()
        self.assertEqual(await db.wallet(1, 1), 15)
        await db.close()
        db = await self.open("new/c.db")
        self.assertEqual(await db.wallet(1, 1), 15)
        await db.close()

    async def test_unreachable_and_empty_refuses_to_start(self):
        db = Database(self.dir / "d.db", "x://")
        with patch.object(type(self.store()), "meta", side_effect=ConnectionError("down")):
            with self.assertRaises(rs.RemoteError):
                await db.connect()
        await db._conn.close()

    async def test_second_writer_is_noticed(self):
        one = await self.open()
        await one.add_coins(1, 1, 10)
        while await one.remote.push():
            pass
        two = await self.open("two/a.db")
        await two.add_coins(1, 1, 10)
        while await two.remote.push():
            pass
        await one.add_coins(1, 1, 1)
        with self.assertRaises(rs.RemoteError):
            await one.remote.push()
        await two.close()
        await one._conn.close()


@unittest.skipIf(fakeredis is None, "fakeredis is not installed")
class RedisTests(Cases, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = fakeredis.FakeServer()
        await super().asyncSetUp()

    def store(self):
        return rs.RedisStore("redis://x", "vantiq", fakeredis.FakeRedis(server=self.server))


@unittest.skipIf(mongomock is None, "mongomock is not installed")
class MongoTests(Cases, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = mongomock.MongoClient()
        self.client.close = lambda: None
        await super().asyncSetUp()

    def store(self):
        return rs.MongoStore("mongodb://host/vantiq", "vantiq", self.client)


class UrlTests(unittest.TestCase):
    def test_kinds(self):
        self.assertIsNone(rs.open_store("", "v"))
        with self.assertRaises(rs.RemoteError):
            rs.open_store("mysql://x", "v")


if __name__ == "__main__":
    unittest.main()
