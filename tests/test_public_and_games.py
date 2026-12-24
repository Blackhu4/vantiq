"""Mini games, holiday calendar, ticket hours, public pages and the command limit."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.core.bot import CommunityBot
from bot.core.command_descriptions import DESCRIPTIONS
from bot.core.command_catalog import walk_public_commands
from bot.core.database import Database
from bot.dashboard import server
from bot.services import extras, mini_games as mg, streams, ticket_flow
from config import Config
from tests.test_dashboard import ADMIN, GID, NOBODY, OWNER, make_guild

PORT = 18781


class Games(unittest.TestCase):
    def test_tictactoe(self):
        self.assertEqual(mg.ttt_winner(["X", "X", "X"] + [""] * 6), "X")
        self.assertEqual(mg.ttt_move(["X", "X", "", "O", "O", "", "", "", ""], "O", "X", 0), 5)  # wins instead of blocking
        self.assertEqual(mg.ttt_move(["X", "X", "", "O", "", "", "", "", ""], "O", "X", 0), 2)   # blocks

    def test_word_marks_repeated_letters(self):
        self.assertEqual(mg.word_marks("apple", "paper"), "🟨🟨🟩🟨⬛")
        self.assertEqual(mg.word_marks("crane", "eerie"), "⬛⬛🟨⬛🟩")

    def test_minesweeper_board(self):
        board = mg.minesweeper(8, 10)
        self.assertEqual(board.count("💥"), 10)
        self.assertEqual(len(board.split("\n")), 8)
        self.assertNotIn("💥", re.sub(r"\|\|.*?\|\|", "", board))
        self.assertLess(len(board), 2000)


class TicketHours(unittest.TestCase):
    cfg = {**extras.DEFAULTS, "ticket_hours_enabled": True, "ticket_timezone": "UTC", "ticket_hours_weekend": False}

    def test_hours(self):
        at = lambda d, h: datetime(2026, 12, d, h, tzinfo=timezone.utc)  # noqa: E731 - 22 December 2026 is a Tuesday
        day = {**self.cfg, "ticket_hours_start": 9, "ticket_hours_end": 17}
        self.assertEqual([extras.support_open(day, at(22, h)) for h in (8, 9, 16, 17)], [False, True, True, False])
        self.assertFalse(extras.support_open(day, at(26, 12)))
        night = {**self.cfg, "ticket_hours_start": 22, "ticket_hours_end": 6}
        self.assertEqual([extras.support_open(night, at(22, h)) for h in (21, 23, 5, 6)], [False, True, True, False])


class Sources(unittest.TestCase):
    def test_bluesky_skips_replies_and_reposts(self):
        post = lambda key, **more: {"post": {"uri": f"at://did:plc:x/app.bsky.feed.post/{key}", "author": {"handle": "a.bsky.social", "displayName": "A"},  # noqa: E731
                                             "record": {"text": "hi " + key, "createdAt": "2026-12-22T10:00:00Z", **more}}}
        repost = {**post("c"), "reason": {"$type": "app.bsky.feed.defs#reasonRepost"}}
        reply = post("b", reply={"parent": {}})
        _, items = streams.parse_bluesky({"feed": [post("a"), reply, repost]}, "a.bsky.social")
        self.assertEqual(len(items), 1)


class CommandLimit(unittest.IsolatedAsyncioTestCase):
    async def test_below_discords_limit_and_described(self):
        """Discord refuses the 101st root command, and the cog that loads last would silently disappear."""
        with tempfile.TemporaryDirectory() as tmp, patch.object(Config, "DASHBOARD_ENABLED", False):
            saved = {k: v for k, v in sys.modules.items() if k.startswith("bot.cogs.")}
            bot = CommunityBot()
            bot.db = Database(Path(tmp) / "c.db")
            await bot.db.connect()
            try:
                for file in sorted((Path(server.__file__).parents[1] / "cogs").glob("*.py")):
                    if not file.name.startswith("__") and file.stem != "boost_notifier":
                        await bot.load_extension(f"bot.cogs.{file.stem}")
                self.assertLessEqual(len(bot.tree.get_commands()), 100)
                names = [c.qualified_name for c in walk_public_commands(bot.tree)]
                for name in names:
                    self.assertEqual({"en", "hu", "de", "ja", "es", "fr"} - set(DESCRIPTIONS.get(name, {})), set(), name)
                self.assertFalse([n for n in names for v in DESCRIPTIONS[n].values() if len(v) > 100])
            finally:
                for name in list(bot.extensions):
                    await bot.unload_extension(name)
                await bot.db.close()
                for name in [k for k in sys.modules if k.startswith("bot.cogs.")]:
                    del sys.modules[name]
                sys.modules.update(saved)


class PublicHttp(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        await self.db.connect()
        guild = make_guild()
        guild.shard_id = 0
        self.bot = bot = MagicMock()
        bot.db, bot.guilds, bot.latency, bot.user = self.db, [guild], 0.05, SimpleNamespace(id=1, name="B", display_avatar=SimpleNamespace(url="x"))
        bot.get_guild = lambda i: guild if i == GID else None
        bot.shard_count, bot.shards, bot.start_time = 1, None, datetime.now(timezone.utc)
        bot.get_user, bot.fetch_user = (lambda i: None), AsyncMock(return_value=None)
        bot.tree.get_commands.return_value = []
        self.patches = [patch.object(Config, "OWNER_ID", OWNER), patch.object(Config, "DASHBOARD_HOST", "127.0.0.1"),
                        patch.object(Config, "DASHBOARD_PORT", PORT)]
        for p in self.patches:
            p.start()
        self.dash = server.Dashboard(bot)
        await self.dash.start()
        self.base = f"http://127.0.0.1:{PORT}"

    async def asyncTearDown(self):
        await self.dash.stop()
        for p in self.patches:
            p.stop()
        await self.db.close()
        self.tmp.cleanup()

    def client(self, uid=None):
        cookies = {server.COOKIE: server.sign(uid, 60, "session")} if uid else {}
        return aiohttp.ClientSession(cookies=cookies, headers={"X-Vantiq": "1"})

    @unittest.skip("needs limits that this edition does not have")
    async def test_pages_use_versioned_files(self):
        async with self.client() as s:
            for path in ("/", "/status", "/advent", "/premium", "/roadmap", "/builder", "/docs", "/docs/tickets", "/terms", "/privacy", "/refund", "/commands", "/changelog", "/dashboard"):
                async with s.get(self.base + path) as r:
                    html = await r.text()
                    self.assertEqual((r.status, r.headers["Cache-Control"]), (200, "no-store"), path)
                    self.assertEqual(re.findall(r'src="/static/[^"?]+\.js"', html), [], path)
            asset = re.search(r'/static/theme\.js\?v=[0-9a-f]+', html)[0]
            async with s.get(self.base + asset) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("immutable", r.headers["Cache-Control"])
            async with s.get(self.base + "/static/theme.js") as r:
                self.assertNotIn("immutable", r.headers.get("Cache-Control", ""))

    async def test_incidents(self):
        body = {"title": "Slow", "body": "Working on it", "severity": "minor", "state": "investigating"}
        async with self.client(ADMIN) as s, s.post(self.base + "/api/admin/incidents", json=body) as r:
            self.assertEqual(r.status, 403)
        async with self.client(OWNER) as s:
            async with s.post(self.base + "/api/admin/incidents", json=body) as r:
                self.assertEqual(r.status, 200, await r.text())
            async with s.post(self.base + "/api/admin/incidents", json={**body, "severity": "x"}) as r:
                self.assertEqual(r.status, 400)
        async with self.client() as s, s.get(self.base + "/api/status") as r:
            data = await r.json()
            self.assertEqual([i["title"] for i in data["incidents"]], ["Slow"])
            self.assertNotIn("Teszt", await r.text())  # server names stay private

    @unittest.skip("needs limits that this edition does not have")
    async def test_open_ticket_ceiling(self):
        self.assertEqual(await ticket_flow.open_limit(self.bot, GID, {"ticket_max_open": 9}), Config.FREE_OPEN_TICKETS)


if __name__ == "__main__":
    unittest.main()
