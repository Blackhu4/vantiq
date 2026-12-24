"""Feature switches, maintenance, blocklist, leaderboards and the member dashboard."""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

os.environ.setdefault("DISCORD_TOKEN", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot.core import features as ft, log_tail
from bot.core.bot import CommunityBot, GuildCommandTree
from bot.core.command_catalog import CATEGORIES, catalog, category_index
from bot.core.database import Database
from bot.services import autoboard, presence
from config import Config
from tests import test_public_and_games as pub
from tests.test_dashboard import ADMIN, CHAN, GID, NOBODY, OWNER, ROLE

ROOT = Path(__file__).resolve().parent.parent
MEMBER, OTHER = 800000000000000011, 800000000000000012


class Registry(unittest.TestCase):
    def test_every_module_name_and_page_exists(self):
        code = "\n".join(p.read_text("utf-8") for p in (ROOT / "bot/cogs").glob("*.py"))
        for key, feature in ft.FEATURES.items():
            self.assertEqual(len(feature.names), 4, key)
            for cog in feature.cogs:
                self.assertIn(f'"{cog}"', code, key)
        html = (ROOT / "bot/dashboard/static/index.html").read_text("utf-8")
        own = (ROOT / "bot/dashboard/static/own.js").read_text("utf-8")   # the tabs of the leaderboard page
        for page in (p for f in ft.FEATURES.values() for p in f.pages):
            if any(page in names for names in ft.SHARED_PAGES.values()) or page in ("streams", "gamenews"):   # tabs of the notifications page
                continue
            self.assertIn(f'["{page}"', html + own)

    def test_buttons(self):
        for button, feature in {"music:prev": "music", "ticket:create": "tickets", "vantiq:trate:5": "tickets", "vantiq:staffapp:apply:2": "staffapps", "giveaway:join_default": "giveaways",
                                "poll_opt:1": "polls", "role_toggle:55": "rolepanels", "vantiq:rolepanel:1:2": "rolepanels", "advent:open": "advent", "suggestion:upvote": "suggestions", "other": None}.items():
            self.assertEqual(ft.feature_of_button(button), feature, button)


class Categories(unittest.TestCase):
    def test_every_command_has_one_group(self):
        names = [n for _e, _n, commands in CATEGORIES for n in commands]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(CATEGORIES[category_index("stats counter add")][1][0], "Levels and statistics")
        self.assertEqual(CATEGORIES[category_index("brand new")][1][0], "Utilities")


class Stopping(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        await self.db.connect()
        self.bot = SimpleNamespace(db=self.db, loop=asyncio.get_running_loop(), tree=None)
        self.states = self.bot.features = ft.FeatureStates(self.bot)
        self.bot.fake_permissions = SimpleNamespace(check=lambda _i: 0)
        self.owner = patch.object(Config, "OWNER_ID", OWNER)
        self.owner.start()

    async def asyncTearDown(self):
        self.owner.stop()
        await self.db.close()
        self.tmp.cleanup()

    def interaction(self, uid=MEMBER, cog="Zene", shard=0, kind=discord.InteractionType.application_command):
        out = MagicMock()
        out.client, out.user, out.guild_id, out.type, out.extras = self.bot, SimpleNamespace(id=uid), GID, kind, {}
        out.guild = SimpleNamespace(id=GID, shard_id=shard)
        out.command = SimpleNamespace(name="play", qualified_name="play", binding=SimpleNamespace(qualified_name=cog))
        out.data, out.response = {"name": "play"}, MagicMock(send_message=AsyncMock())
        return out

    async def allowed(self, interaction) -> bool:
        return await GuildCommandTree.interaction_check(GuildCommandTree.__new__(GuildCommandTree), interaction)

    async def test_command_answers(self):
        self.assertTrue(await self.allowed(self.interaction()))
        self.states.features["music"] = {"state": "off", "reason": ""}
        for uid in (MEMBER, OWNER):   # off means off, for everybody
            i = self.interaction(uid)
            self.assertFalse(await self.allowed(i))
            self.assertIn("**Music** is disabled at the moment", i.response.send_message.await_args.args[0])
        self.assertTrue(await self.allowed(self.interaction(cog="Tickets")))
        self.states.features["music"] = {"state": "maintenance", "reason": "New player"}
        i = self.interaction()
        self.assertFalse(await self.allowed(i))
        self.assertIn("Reason: New player", i.response.send_message.await_args.args[0])
        self.assertTrue(await self.allowed(self.interaction(OWNER)))   # the owner tries the fix

    async def test_shard_and_whole_bot(self):
        self.states.shards[2] = "Update"
        self.assertTrue(await self.allowed(self.interaction(shard=0)))
        self.assertFalse(await self.allowed(self.interaction(shard=2)))
        self.assertTrue(await self.allowed(self.interaction(OWNER, shard=2)))
        await self.states.maintain(True, "Moving")
        self.assertFalse(await self.allowed(self.interaction(shard=0)))
        self.assertTrue(self.states.on("automod"))   # protection keeps running

    async def test_autocomplete_gets_no_message(self):
        self.states.features["music"] = {"state": "off", "reason": ""}
        i = self.interaction(kind=discord.InteractionType.autocomplete)
        self.assertFalse(await self.allowed(i))
        i.response.send_message.assert_not_called()

    async def test_old_server_switches_no_longer_count(self):
        await self.db.update_extras(GID, features_off=["levels"])   # saved by the version where servers had their own switches
        await self.states.load()
        self.assertTrue(self.states.on("levels"))

    async def test_everything_survives_a_restart(self):
        self.states.features["music"] = {"state": "maintenance", "reason": "x"}
        self.states.shards[3] = "y"
        await self.states.maintain(True, "z")
        self.states.blocked_users[MEMBER] = "spam"
        await self.states.save_blocked()
        fresh = ft.FeatureStates(self.bot)
        await fresh.load()
        self.assertEqual((fresh.features, fresh.shards, fresh.whole["reason"], fresh.blocked_users),
                         ({"music": {"state": "maintenance", "reason": "x"}}, {3: "y"}, "z", {MEMBER: "spam"}))

    async def test_blocked_user(self):
        self.states.blocked_users[MEMBER] = ""
        i = self.interaction()
        self.assertFalse(await self.allowed(i))
        i.response.send_message.assert_awaited_once()

    async def test_buttons_and_events(self):
        tasks, store = [], SimpleNamespace(dispatch_view=MagicMock(), add_task=lambda t: tasks.append(t))
        self.bot._connection = SimpleNamespace(_view_store=store)
        original = store.dispatch_view
        ft.gate_components(self.bot)
        store.dispatch_view(2, "music:prev", self.interaction())
        original.assert_called_once()
        self.states.features["music"] = {"state": "off", "reason": ""}
        i = self.interaction()
        store.dispatch_view(2, "music:prev", i)
        await asyncio.gather(*tasks)
        original.assert_called_once()
        self.assertIn("disabled", i.response.send_message.await_args.args[0])

        heard = []

        class Cog:
            qualified_name = "Zene"

            async def on_message(self, message):
                heard.append(message)
        bot = CommunityBot.__new__(CommunityBot)
        bot.features = self.states
        await bot._run_event(Cog().on_message, "on_message", SimpleNamespace(guild=SimpleNamespace(id=GID)))
        self.assertEqual(heard, [])
        del self.states.features["music"]
        await bot._run_event(Cog().on_message, "on_message", SimpleNamespace(guild=SimpleNamespace(id=GID)))
        self.assertEqual(len(heard), 1)

    async def test_command_list(self):
        def command(name, cog):
            out = MagicMock(spec=discord.app_commands.Command)
            out.name = out.qualified_name = name
            out.binding, out.parent, out.description = SimpleNamespace(qualified_name=cog), None, "x"
            return out
        tree = SimpleNamespace(client=self.bot, get_commands=lambda: [], walk_commands=lambda: [command("play", "Zene"), command("rank", "Szintrendszer")])
        with patch("bot.core.command_catalog.walk_public_commands", lambda t: t.walk_commands()):
            self.assertEqual([c["name"] for c in catalog(tree)], ["play", "rank"])
            self.states.features["music"] = {"state": "off", "reason": ""}
            self.assertEqual([c["name"] for c in catalog(tree)], ["rank"])
            self.assertEqual([c["name"] for c in catalog(tree, ())], ["play", "rank"])

    async def test_boards(self):
        for gid, uid, count in ((1, 10, 5), (2, 10, 6), (1, 20, 8), (1, 30, 0)):
            await self.db.execute("INSERT INTO user_stats (guild_id, user_id, message_count, first_seen, last_seen) VALUES (?, ?, ?, 1, 1)", (gid, uid, count))
        self.assertEqual([(r["user_id"], r["score"]) for r in await self.db.board("messages")], [(10, 11), (20, 8)])
        self.assertEqual([r["user_id"] for r in await self.db.board("messages", 1)], [20, 10])
        self.assertEqual(await self.db.board_place("messages", 10, 1), {"rank": 2, "score": 5})
        await self.db.hide_from_boards(10, True)
        self.assertEqual([r["user_id"] for r in await self.db.board("messages")], [20])
        self.assertIsNone(await self.db.board_place("messages", 10))
        self.assertEqual(len(await self.db.board("messages", 1)), 2)   # opting out is about the public list
        for uid, level, xp in ((10, 2, 1), (20, 1, 90)):
            await self.db.execute("INSERT INTO levels (guild_id, user_id, xp, level) VALUES (1, ?, ?, ?)", (uid, xp, level))
        self.assertEqual([r["user_id"] for r in await self.db.board("xp", 1)], [10, 20])

    async def test_usage_and_log(self):
        for name in ("play", "play", "rank"):
            await self.db.count_command(name)
        self.assertEqual((await self.db.command_usage())["commands"], [{"command": "play", "uses": 2}, {"command": "rank", "uses": 1}])
        handler, before = log_tail.TailHandler(level=logging.WARNING), list(log_tail.TAIL)
        log_tail.TAIL.clear()
        for _ in range(2):
            handler.emit(logging.LogRecord("x", logging.WARNING, "f", 1, "same %s", ("text",), None))
        self.assertEqual([(r["text"], r["times"]) for r in log_tail.TAIL], [("same text", 2)])
        log_tail.TAIL.clear()
        log_tail.TAIL.extend(before)


class Http(pub.PublicHttp):
    test_open_ticket_ceiling = test_incidents = test_pages_use_versioned_files = None   # run in their own module

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.states = self.bot.features = ft.FeatureStates(self.bot)
        self.guild = self.bot.guilds[0]
        admin = self.guild.get_member(ADMIN)
        face = MagicMock()
        face.replace.return_value.url = "https://x/a.png"
        plain = SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=False, administrator=False), display_name="Zay", bot=False, display_avatar=face, joined_at=None, roles=[])
        robot = SimpleNamespace(**{**vars(plain), "bot": True})
        self.guild.get_member = lambda i: {ADMIN: admin, MEMBER: plain, OTHER: robot}.get(i)
        for uid, count in ((MEMBER, 7), (OTHER, 99)):
            await self.db.execute("INSERT INTO user_stats (guild_id, user_id, message_count, first_seen, last_seen) VALUES (?, ?, ?, 1, 1)", (GID, uid, count))

    async def test_owner_only(self):
        for uid, status in ((None, 401), (ADMIN, 403), (OWNER, 200)):
            async with self.client(uid) as s:
                for path in ("features", "usage", "log", "blocklist", "presence"):
                    async with s.get(f"{self.base}/api/admin/{path}") as r:
                        self.assertEqual(r.status, status, path)
        async with self.client(ADMIN) as s:
            for path in ("features", "maintenance", "blocklist", "presence"):
                async with s.post(f"{self.base}/api/admin/{path}", json={}) as r:
                    self.assertEqual(r.status, 403, path)

    @unittest.skip("needs limits that this edition does not have")
    async def test_switch_and_maintenance(self):
        async with self.client(OWNER) as s, self.client(ADMIN) as admin:
            async with s.post(self.base + "/api/admin/features", json={"ids": ["advent"], "state": "off"}) as r:
                self.assertEqual(r.status, 200)
            async with s.get(self.base + "/advent", allow_redirects=False) as r:
                self.assertEqual(r.status, 302)
            async with admin.get(f"{self.base}/api/guild/{GID}/advent") as r:
                self.assertEqual(r.status, 403)
            async with s.get(self.base + "/theme-config.js") as r:
                self.assertIn('"off": ["advent"]', await r.text())
            async with s.post(self.base + "/api/admin/features", json={"ids": ["advent"], "state": "maintenance", "reason": "Fixing"}) as r:
                self.assertEqual(r.status, 200)
            async with admin.get(f"{self.base}/api/guild/{GID}/advent") as r:
                self.assertEqual(r.status, 200)
            async with admin.post(f"{self.base}/api/guild/{GID}/advent", json={}) as r:
                self.assertEqual(r.status, 503)
            async with s.get(self.base + "/api/status") as r:
                self.assertEqual((await r.json())["maintenance"][0]["reason"], "Fixing")
            async with s.post(self.base + "/api/admin/maintenance", json={"target": "website", "on": True}) as r:
                self.assertEqual(r.status, 200)
            async with admin.get(f"{self.base}/api/guild/{GID}/advent") as r:
                self.assertEqual(r.status, 503)
            for bad in ({"ids": ["nope"], "state": "off"}, {"ids": [], "state": "off"}, {"ids": ["music"], "state": "broken"}):
                async with s.post(self.base + "/api/admin/features", json=bad) as r:
                    self.assertEqual(r.status, 400)
            for bad in ({"target": "x", "on": True}, {"target": [True], "on": True}, {"target": "bot"}):
                async with s.post(self.base + "/api/admin/maintenance", json=bad) as r:
                    self.assertEqual(r.status, 400)

    async def test_only_bot_admins_switch_features(self):
        async with self.client(ADMIN) as s:
            async with s.post(f"{self.base}/api/guild/{GID}/features", json={"off": ["levels"]}) as r:
                self.assertIn(r.status, (400, 404))
            self.assertEqual(self.states.features, {})
        self.states.features.update({"levels": {"state": "off"}, "economy": {"state": "off"}, "tickets": {"state": "maintenance", "reason": "x"}})
        self.assertTrue({"levels", "rewards"} <= set(self.dash._pages_off()))
        self.assertEqual(self.states.paused_pages(), {"tickets": "x"})

    async def test_autoboard(self):
        channel = self.guild.get_channel(CHAN)
        channel.permissions_for.return_value = discord.Permissions.all()
        channel.send = AsyncMock(return_value=SimpleNamespace(id=77))
        partial = channel.get_partial_message.return_value
        partial.edit, partial.delete = AsyncMock(), AsyncMock()
        body = {"channel_id": str(CHAN), "kind": "messages", "period": "all", "size": 10, "every": 60, "title": "", "color": "#ff0000", "style": "text"}
        url = f"{self.base}/api/guild/{GID}/autoboard"
        async with self.client(MEMBER) as s, s.post(url, json=body) as r:
            self.assertEqual(r.status, 403)
        async with self.client(ADMIN) as s:
            async with s.post(url, json=body) as r:
                data = await r.json()
                self.assertEqual((r.status, data["problem"], data["items"][0]["url"].endswith("/77")), (200, None, True))
            sent = channel.send.await_args.kwargs["embed"]
            self.assertIn("🥇 **Zay** - **7**", sent.description)
            self.assertEqual(sent.description.count("\n"), 0)   # the bot on the server isn't listed
            async with s.post(f"{url}/{data['items'][0]['id']}", json={**body, "title": "Top"}) as r:
                self.assertEqual(r.status, 200)
            partial.edit.assert_awaited_once()
            channel.send.assert_awaited_once()   # edited in place, not sent again
            partial.edit.side_effect = discord.NotFound(MagicMock(status=404, reason="x"), "gone")
            self.assertIsNone(await autoboard.refresh(self.bot, self.guild, (await self.db.list_autoboards())[0]))
            self.assertEqual(channel.send.await_count, 2)
            for bad in ({"channel_id": "5"}, {"kind": "x"}, {"size": 11}, {"size": True}, {"every": 1}, {"color": "red"}, {"title": "x" * 101}, {"period": "year"}, {"renew": "day"}, {"style": "gif"}, {"kind": "coins", "renew": "week"}):
                async with s.post(url, json={**body, **bad}) as r:
                    self.assertEqual(r.status, 400, bad)
            async with s.post(url + "/preview", json={**body, "channel_id": "", "period": "week"}) as r:
                self.assertEqual(r.status, 200)
            async with s.delete(f"{url}/{data['items'][0]['id']}") as r:
                self.assertEqual((await r.json())["items"], [])
            partial.delete.assert_awaited_once()
            for _ in range(autoboard.LIMIT):
                await self.db.add_autoboard(GID, {**body, "channel_id": CHAN})
            async with s.post(url, json=body) as r:
                self.assertEqual(r.status, 400)

    async def test_autoboard_weekly(self):
        channel = self.guild.get_channel(CHAN)
        channel.permissions_for.return_value = discord.Permissions.all()
        channel.send = AsyncMock(side_effect=[SimpleNamespace(id=n) for n in range(1, 9)])
        message = channel.get_partial_message.return_value
        message.edit = AsyncMock()
        bid = await self.db.add_autoboard(GID, {"channel_id": CHAN, "kind": "xp", "period": "all", "size": 10, "every": 1440, "title": "", "color": "#ff0000", "renew": "week", "style": "image"})
        board = lambda: self.db.get_autoboard(GID, bid)
        monday = date(2026, 12, 21)
        with patch.object(autoboard, "today", return_value=monday + timedelta(days=2)):
            self.assertIsNone(await autoboard.refresh(self.bot, self.guild, await board()))
            self.assertEqual(channel.send.await_args.kwargs["file"].filename, "leaderboard.png")
            row = await board()
            self.assertEqual((row["message_id"], row["start"]), (1, "2026-12-21"))
            self.assertFalse(autoboard.due(row, row["last_update"] + 60))
        await self.db.execute("INSERT INTO daily_user_stats (guild_id, user_id, date, xp) VALUES (?, ?, '2026-12-27', 40)", (GID, MEMBER))
        with patch.object(autoboard, "today", return_value=monday + timedelta(days=7)):
            self.assertTrue(autoboard.due(await board(), row["last_update"] + 60))
            with patch.object(autoboard, "image", AsyncMock(return_value=b"x")) as image:
                await autoboard.refresh(self.bot, self.guild, await board())
                self.assertTrue(image.await_args.args[-1])   # final result of the old week
            message.edit.assert_awaited_once()
            row = await board()
            self.assertEqual((row["message_id"], row["start"], channel.send.await_count), (None, "2026-12-28", 1))   # nothing to show yet
            await self.db.execute("INSERT INTO daily_user_stats (guild_id, user_id, date, xp) VALUES (?, ?, '2026-12-28', 5)", (GID, MEMBER))
            await autoboard.refresh(self.bot, self.guild, row)
            self.assertEqual(((await board())["message_id"], channel.send.await_count), (2, 2))
            text = await autoboard.lines(self.db, self.guild, await board(), "en")
            self.assertEqual(text, ["🥇 **Zay** - **5** XP"])
        self.assertEqual(autoboard.span("month", date(2026, 12, 31)), (date(2026, 12, 1), date(2026, 12, 31)))

    async def test_daily_xp_and_wins(self):
        await self.db.add_level_xp(GID, MEMBER, 30)
        await self.db.record_game(GID, MEMBER, "tictactoe", "win")
        await self.db.record_game(GID, MEMBER, "tictactoe", "loss")
        day = autoboard.today().isoformat()
        for kind, score in (("xp", 30), ("wins", 1)):
            self.assertEqual([r["score"] for r in await self.db.recent_board(kind, GID, day, 5)], [score])

    async def test_leaderboard_command(self):
        from bot.cogs.levels import LevelsCog
        cog = LevelsCog(self.bot)
        self.bot.get_cog = MagicMock(return_value=None)
        i = MagicMock(guild=self.guild, response=AsyncMock(), followup=AsyncMock())
        i.user.id = MEMBER
        await cog.leaderboard.callback(cog, i, "messages", "all")
        self.assertEqual(i.followup.send.await_args.kwargs["file"].fp.read(4), b"\x89PNG")
        await cog.leaderboard.callback(cog, i, "wins", "day")
        self.assertIn("nincsenek adatok", i.followup.send.await_args.args[0])

    async def test_activity_numbers(self):
        self.bot.change_presence, self.bot.latency = AsyncMock(), float("nan")
        self.bot._presence_now, self.bot.shards = None, {0: MagicMock(is_closed=lambda: False), 1: MagicMock(is_closed=lambda: True)}
        async with self.client(OWNER) as s, s.post(self.base + "/api/admin/presence", json={"type": "watching", "text": "{shards_online}/{shards} {ping} {what}"}) as r:
            self.assertEqual((await r.json())["variables"]["shards"], "2")
        self.assertEqual(self.bot.change_presence.await_args.kwargs["activity"].name, "1/2 0 {what}")
        await presence.apply(self.bot)
        self.assertEqual(self.bot.change_presence.await_count, 1)   # nothing changed, nothing sent
        self.bot.shards[1] = self.bot.shards[0]
        await presence.apply(self.bot)
        self.assertEqual(self.bot.change_presence.await_args.kwargs["activity"].name, "2/2 0 {what}")

    async def test_autoboard_period(self):
        today = autoboard.today()
        for day, count in ((today, 3), (today - timedelta(days=3), 4), (today - timedelta(days=60), 50)):
            await self.db.execute("INSERT INTO daily_user_stats (guild_id, user_id, date, message_count) VALUES (?, ?, ?, ?)", (GID, MEMBER, day.isoformat(), count))
        for period, count in (("day", 3), ("week", 7), ("month", 7)):
            text = await autoboard.lines(self.db, self.guild, {"kind": "messages", "period": period, "size": 5}, "en")
            self.assertIn(f"**{count}** messages", text[0], period)

    async def test_leaderboard_page(self):
        async with self.client() as s, s.get(self.base + "/leaderboard") as r:
            self.assertEqual(r.status, 200)
            self.assertIn("Leaderboard | Vantiq", await r.text())

    async def test_leaderboard_access(self):
        async with self.client() as s:
            async with s.get(self.base + "/api/board") as r:
                data = await r.json()
                self.assertEqual((data["kinds"], data["logged_in"]), (["messages", "voice", "wins"], False))
            async with s.get(f"{self.base}/api/board?server={GID}") as r:
                self.assertEqual(r.status, 401)
        async with self.client(NOBODY) as s:
            for path in (f"/api/board?server={GID}", f"/api/member/{GID}"):
                async with s.get(self.base + path) as r:
                    self.assertEqual(r.status, 403)
        async with self.client(MEMBER) as s:
            async with s.get(f"{self.base}/api/board?server={GID}&kind=messages") as r:
                data = await r.json()
                self.assertEqual([(x["name"], x["score"], x["me"]) for x in data["rows"]], [("Zay", 7, True)])   # no bots
                self.assertNotIn(str(MEMBER), str(data))
            async with s.get(f"{self.base}/api/member/{GID}") as r:

                self.assertEqual((await r.json())["me"]["places"]["messages"]["score"], 7)
            async with s.get(f"{self.base}/api/guild/{GID}") as r:
                self.assertEqual(r.status, 403)   # settings stay closed
            async with s.post(self.base + "/api/board/hidden", json={"hidden": True}) as r:
                self.assertTrue((await r.json())["hidden"])

    async def test_blocklist(self):
        self.bot.tree.client = self.bot
        async with self.client(OWNER) as s:
            async with s.post(self.base + "/api/admin/blocklist", json={"kind": "user", "id": str(ADMIN), "on": True}) as r:
                self.assertEqual(r.status, 200 if len(str(ADMIN)) >= 15 else 400)
            async with s.post(self.base + "/api/admin/blocklist", json={"kind": "user", "id": str(MEMBER), "on": True, "reason": "spam"}) as r:
                self.assertEqual((await r.json())["users"][-1]["reason"], "spam")
        async with self.client(MEMBER) as s, s.get(f"{self.base}/api/member/{GID}") as r:
            self.assertEqual(r.status, 403)


if __name__ == "__main__":
    unittest.main()
