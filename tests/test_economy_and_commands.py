"""Command groups, custom commands, payments between members, economy, moderation tools, logs and the Minecraft status."""
from __future__ import annotations

import asyncio
import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import discord  # noqa: E402

from bot.core.database import Database  # noqa: E402
from bot.services import custom_commands as cc, economy as eco, native_automod as na

G, A, B = 700000000000000001, 800000000000000001, 800000000000000002


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.folder.name) / "t.db")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()
        self.folder.cleanup()

    def interaction(self, uid=A, **more):
        i = MagicMock(spec=discord.Interaction)
        i.guild_id, i.user = G, SimpleNamespace(id=uid, mention=f"<@{uid}>", display_name="Ann", name="ann", roles=[], **more)
        i.response.send_message, i.response.is_done, i.followup.send = AsyncMock(), MagicMock(return_value=False), AsyncMock()
        i.permissions = discord.Permissions.none()
        return i


class Commands(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from bot.core.bot import CommunityBot
        self.bot = CommunityBot()
        quiet = patch("discord.ext.tasks.Loop.start")   # no background work: only the commands matter here
        quiet.start()
        self.addCleanup(quiet.stop)
        for f in sorted((ROOT / "bot/cogs").glob("*.py")):
            if not f.name.startswith("__") and f.stem not in ("boost_notifier", "epic_games"):
                await self.bot.load_extension(f"bot.cogs.{f.stem}")

    async def asyncTearDown(self):
        for name in list(self.bot.cogs):
            await self.bot.remove_cog(name)
        await self.bot.close()


    async def test_permission_moved_with_the_command(self):
        lock = self.bot.tree.get_command("eco").get_command("admin").get_command("addmoney")
        i = MagicMock()
        i.permissions = discord.Permissions(manage_messages=True)
        with self.assertRaises(discord.app_commands.MissingPermissions):
            await lock.checks[-1](i)
        i.permissions = discord.Permissions(administrator=True)
        self.assertTrue(await lock.checks[-1](i))

    async def test_about(self):
        cog = self.bot.get_cog("About")
        self.bot.db = SimpleNamespace(close=AsyncMock(), list_premium=AsyncMock(return_value=[]), top_commands=AsyncMock(return_value=[{"name": "play", "uses": 5}]))
        i = MagicMock(guild=None)
        for lang in ("en", "hu", "de", "ja"):
            for page in ("about", "usage", "shards", "credits"):
                view = (await cog.card(lang, page, i))["view"]
                view.to_components()
                self.assertNotIn("ython", str(view.to_components()))


class Own(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        tree = SimpleNamespace(get_commands=lambda type=None: [SimpleNamespace(name=f"c{n}") for n in range(87)])
        self.bot = SimpleNamespace(db=self.db, tree=tree, command_languages=MagicMock(), features=SimpleNamespace(on=lambda _k: True))


    def test_variables_and_pings(self):
        guild, user = SimpleNamespace(name="{user}", member_count=1234), SimpleNamespace(mention="<@1>", display_name="{server}", name="a")
        self.assertEqual(cc.fill("{user} {server} {members} {nope}", guild, user, None), "{server} {user} 1 234 {nope}")
        self.assertIn(cc.fill("{random: a | b}", guild, user, None), ("a", "b"))
        sent = cc.message({**cc.DEFAULTS, "text": "@everyone {mention}"}, guild, user, None)
        self.assertFalse(sent["allowed_mentions"].everyone or sent["allowed_mentions"].roles)

    async def test_run(self):
        await cc.save(self.bot, G, "ip", {"text": "Hi {user}", "cooldown": 60, "private": 1})
        i = self.interaction()
        i.client, i.data, i.guild, i.channel = self.bot, {"name": "ip", "type": 1}, MagicMock(member_count=5), MagicMock()
        cc._last.clear()
        self.assertTrue(await cc.run(i))
        self.assertEqual(i.response.send_message.await_args.kwargs["content"], "Hi Ann")
        self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])
        self.assertTrue(await cc.run(i))
        self.assertIn("again", i.response.send_message.await_args.args[0])
        self.assertEqual((await cc.get(self.db, G, "ip"))["uses"], 1)
        i.data = {"name": "c3", "type": 1}
        self.assertFalse(await cc.run(i))


class Economy(Base):
    async def test_bank(self):
        await self.db.credit(G, A, 8000)
        self.assertTrue(await eco.move(self.db, G, A, 5000))
        self.assertFalse(await eco.move(self.db, G, A, 5000))
        self.assertFalse(await eco.move(self.db, G, A, -6000))
        self.assertTrue(await eco.move(self.db, G, A, -1000))
        self.assertEqual(await self.db.fetch_one("SELECT wallet, bank FROM economy WHERE user_id = ?", (A,)), {"wallet": 4000, "bank": 4000})

    async def test_commands(self):
        from bot.cogs.bank import BankCog
        cog = BankCog(SimpleNamespace(db=self.db))
        await self.db.credit(G, A, 20_000)
        said = lambda i: i.response.send_message.await_args.kwargs["embed"].description  # noqa: E731
        async def go(command, *args, uid=A):
            i = self.interaction(uid)
            await command.callback(cog, i, *args)
            return said(i)
        self.assertIn("5,000", await go(cog.deposit, "all"))
        self.assertIn("full", await go(cog.deposit, "1"))
        self.assertIn("10,000", await go(cog.upgrade))
        self.assertIn("2,000", await go(cog.deposit, "2k"))
        self.assertIn("number", await go(cog.deposit, "-5"))
        self.assertIn("reward", await go(cog.weekly))
        self.assertIn("again", await go(cog.weekly))
        self.assertIn("reward", await go(cog.monthly))   # free since 1.5.2
        self.assertIn("Lemonade", await go(cog.business_buy, "lemonade"))
        async with eco.change(self.db, G, A) as data:
            data["business"]["lemonade"]["at"] -= 10 * 3600
        self.assertIn("250", await go(cog.business_collect))
        self.assertIn("0", await go(cog.business_collect))
        self.assertIn("enough", await go(cog.business_buy, "rocket"))
        self.assertIn("1,000", await go(cog.business_sell, "lemonade"))
        for command in (cog.bank_info, cog.business_list, cog.cooldowns, cog.quests, cog.beg):
            self.assertTrue(await go(command))
        thief = SimpleNamespace(id=B, bot=False, mention="<@2>")
        self.assertIn("little", await go(cog.rob, thief))
        await self.db.credit(G, B, 5000)
        total = "SELECT SUM(wallet + bank) AS n FROM economy"
        before = (await self.db.fetch_one(total))["n"]
        self.assertIn("🪙", await go(cog.rob, thief))
        self.assertEqual((await self.db.fetch_one(total))["n"], before)   # robbing moves money, it never makes any
        self.assertIn("again", await go(cog.rob, thief))
        await self.db.update_extras(G, eco_rob=0)
        self.assertIn("switched off", await go(cog.rob, thief))

    async def test_two_clicks_pay_once(self):
        from bot.cogs.bank import BankCog
        cog, clicks = BankCog(SimpleNamespace(db=self.db)), [self.interaction() for _ in range(5)]
        await asyncio.gather(*(cog.weekly.callback(cog, i) for i in clicks))
        self.assertLessEqual(await self.db.wallet(G, A), 2000)

    def test_streak_and_quests(self):
        data, day = {}, datetime.date(2026, 12, 1)
        self.assertEqual([eco.streak(data, day + datetime.timedelta(days=n)) for n in (0, 1, 2, 7)], [1, 2, 3, 1])
        state = {}
        first = eco.quests(state, G, A, "2026-12-01")
        self.assertEqual([q["kind"] for q in first], [q["kind"] for q in eco.quests(state, G, A, "2026-12-01")])
        self.assertEqual(len({q["kind"] for q in first}), 3)

    async def test_step_games(self):
        from bot.cogs import casino
        cog = casino.CasinoCog(SimpleNamespace(db=self.db))
        await self.db.credit(G, A, 1000)
        game = casino.Mines(cog, self.interaction(), 100, "en", 3)
        game.bombs = {0, 1, 2}
        game.draw()
        self.assertEqual(len(game.children), 17)
        for field in (5, 6):
            i = self.interaction()
            i.response.edit_message = AsyncMock()
            await game.dig(i, field)
        self.assertEqual(game.prize, int(100 * .96 * 16 / 13 * 15 / 12))
        i.response.edit_message = AsyncMock()
        await game.take(i)
        await game.take(i)   # a second click on the same button
        self.assertEqual(await self.db.wallet(G, A), 1000 + game.prize)
        lost = casino.Mines(cog, self.interaction(), 100, "en", 3)
        lost.bombs = {0, 1, 2}
        await lost.dig(i, 0)
        self.assertTrue(lost.over)
        self.assertEqual(await self.db.wallet(G, A), 1000 + game.prize)


class Native(unittest.IsolatedAsyncioTestCase):
    def guild(self, rules=()):
        g = MagicMock(id=G)
        g.me.id, g.me.guild_permissions.manage_guild = 5, True
        g.fetch_automod_rules, g.create_automod_rule = AsyncMock(return_value=list(rules)), AsyncMock()
        return g

    async def test_rules(self):
        g = self.guild()
        await na.save(g, "words", {"on": True, "words": "Rossz, csúnya\nrossz", "timeout": 5})
        made = g.create_automod_rule.await_args.kwargs
        self.assertEqual(made["name"], "Vantiq Word Filter")
        self.assertEqual(made["trigger"].keyword_filter, ["rossz", "csúnya"])
        self.assertEqual([a.type for a in made["actions"]], [discord.AutoModRuleActionType.block_message, discord.AutoModRuleActionType.timeout])
        await na.save(g, "spam", {"on": True, "timeout": 5})
        self.assertEqual(len(g.create_automod_rule.await_args.kwargs["actions"]), 1)   # Discord allows no timeout here
        with self.assertRaises(na.AutoModError):
            await na.save(g, "words", {"on": True, "words": ""})
        mine, other = SimpleNamespace(creator_id=5, name="Vantiq Spam Filter", delete=AsyncMock()), SimpleNamespace(creator_id=9, name="Vantiq Spam Filter", delete=AsyncMock())
        await na.save(self.guild([other, mine]), "spam", {"on": False})
        mine.delete.assert_awaited_once()
        other.delete.assert_not_awaited()   # only rules of this bot
        g.me.guild_permissions.manage_guild = False
        with self.assertRaises(na.AutoModError):
            await na.fetch(g)


class Tools(Base):
    async def test_tempban_ends(self):
        from bot.cogs.modtools import ModToolsCog
        guild = MagicMock(id=G, unavailable=False)
        guild.unban = AsyncMock()
        cog = ModToolsCog(SimpleNamespace(db=self.db, get_guild=lambda _i: guild, get_cog=lambda _n: None))
        member, i = MagicMock(id=B), self.interaction()
        member.ban, i.response.defer = AsyncMock(), AsyncMock()
        with patch("bot.cogs.modtools.can_moderate", return_value=(True, "")):
            await cog.tempban.callback(cog, i, member, "soon")
            member.ban.assert_not_awaited()
            await cog.tempban.callback(cog, i, member, "2h")
        member.ban.assert_awaited_once()
        await cog.unban_expired.coro(cog)
        guild.unban.assert_not_awaited()
        await self.db.execute("UPDATE temp_bans SET until = 1")
        await cog.unban_expired.coro(cog)
        guild.unban.assert_awaited_once()
        self.assertEqual(await self.db.fetch_all("SELECT * FROM temp_bans"), [])

    def test_dictionary(self):
        from bot.cogs import define
        parts, sound, near = define.from_english([{"phonetic": "/x/", "meanings": [{"partOfSpeech": "noun", "definitions": [{"definition": "A thing."}], "synonyms": ["item", "item"]}]}])
        self.assertEqual((parts, sound, near), ([("noun", ["A thing."])], "/x/", ["item"]))
        self.assertEqual(define.from_wiktionary({"en": [{"partOfSpeech": "Noun", "language": "English", "definitions": [{"definition": "<b>One</b> &amp; two<style>.x{}</style>"}]}]}), [("English · Noun", ["One & two"])])
        self.assertEqual(define.from_extract("== Magyar ==\n=== Főnév ===\nalma\nEgy gyümölcs.\n")[0], ("Főnév", ["alma", "Egy gyümölcs."]))

    def test_rank_card(self):
        from bot.services import cards
        for args in ((1, 0, 100, 1), (113, 10_000, 11_400, 12_345), (5, 500, 0, 2)):
            self.assertTrue(cards.rank("Nagyon hosszú név " * 4, "handle", *args, None, ("レベル", "順位", "XP")).startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
