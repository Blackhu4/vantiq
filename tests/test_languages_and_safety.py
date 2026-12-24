"""Server language of replies and slash commands, AutoMod word lists, scam links, anti-raid, game deals, dashboard sign-out."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord

from bot.cogs.automod import AutoModCog
from bot.core.database import Database
from bot.core.guild_commands import CommandLanguages, localize
from bot.core.reply_language import table, translate, translate_embed, translate_view
from bot.dashboard import server
from bot.services import extras, game_deals as gd, streams, word_filter as wf
from config import Config

PORT, GID, UID = 18533, 700000000000000001, 111


class Replies(unittest.TestCase):
    def test_lines_values_and_unknown_text(self):
        self.assertEqual(translate("📊 Összes bump", "en", True), "📊 Total bumps")
        self.assertEqual(translate("📊 Total bumps", "hu", True), "📊 Összes bump")
        self.assertEqual(translate("Oké, holnap jövök", "en"), "Oké, holnap jövök")
        self.assertEqual(translate("Tag", "en"), "Tag")   # one ordinary word in a body is somebody's text
        self.assertEqual(table("de").value("Zsömle"), "Zsömle")

    def test_placeholders_are_the_same_in_every_language(self):
        import re
        rows = json.loads((Path(server.__file__).parents[1] / "resources" / "replies.json").read_text("utf-8"))
        for row in rows:
            self.assertEqual(len({tuple(sorted(re.findall(r"\{\w+\}", x))) for x in row}), 1, row[0])

    def test_embed_copy_and_repeated_view(self):
        embed = discord.Embed(title="📊 Bump statisztika")
        embed.add_field(name="🏆 Legjobb sorozat", value="**5**")
        done = translate_embed(embed, "en")
        self.assertEqual((done.title, done.fields[0].name, embed.title), ("📊 Bump statistics", "🏆 Best streak", "📊 Bump statisztika"))
        button = discord.ui.Button(label="Letöltés")
        view = SimpleNamespace(children=[button])
        for lang, label in (("en", "Download"), ("de", "Herunterladen"), ("hu", "Letöltés")):
            translate_view(view, lang)
            self.assertEqual(button.label, label)


class Commands(unittest.IsolatedAsyncioTestCase):
    def test_payload_has_one_language(self):
        raw = {"name": "alerts", "description": "x", "type": 1, "description_localizations": {"de": "y"}, "options": [{"name": "games", "type": 2, "description": "x", "options": [
            {"name": "now", "type": 1, "description": "x", "options": [
                {"name": "show", "type": 3, "description": "Mit mutasson", "choices": [{"name": "Off / Ki", "value": "off", "name_localizations": {}}]}]}]}]}
        hu, en = localize(raw, "hu"), localize(raw, "en")
        self.assertNotIn("description_localizations", hu)
        self.assertNotEqual(hu["description"], en["description"])
        option = en["options"][0]["options"][0]["options"][0]
        self.assertEqual((option["description"], option["choices"][0]["name"]), ("What to show", "Off"))
        self.assertEqual(hu["options"][0]["options"][0]["options"][0]["choices"][0]["name"], "Ki")

    async def test_registers_only_when_the_language_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "l.db")
            await db.connect()
            bot = MagicMock(db=db, application_id=9)
            bot.http.bulk_upsert_guild_commands = AsyncMock()
            languages = CommandLanguages(bot)
            languages._base = [{"name": "help", "description": "x", "type": 1}]
            self.assertTrue(await languages.sync_guild(1))
            self.assertFalse(await languages.sync_guild(1))
            await db.update_guild_settings(1, language="hu")
            self.assertTrue(await languages.sync_guild(1))
            self.assertEqual(bot.http.bulk_upsert_guild_commands.await_count, 2)
            await db.close()


class WordsAndLinks(unittest.TestCase):
    ALL = (list(wf.TEMPLATES), list(wf.LANGUAGES))

    def test_templates(self):
        for text in ("f u c k you", "sh1t", "Fuuuuck", "kurvára", "FREE NITRO", "無料ニトロ！", "join my server"):
            self.assertIsNotNone(wf.match_templates(text, *self.ALL), text)
        for text in ("Scunthorpe", "assassin class", "kikerics", "basszusgitár", "pina colada", "MongoDB", "negroni", "shiitake", "csatorna", "szarvas"):
            self.assertIsNone(wf.match_templates(text, *self.ALL), text)

    def test_links(self):
        for url, code in (("https://dlscord.gift/a", "fake"), ("https://discrod.com", "fake"), ("http://steamcornmunity.com/t", "fake"), ("https://discоrd.com/x", "fake"),
                          ("[https://discord.com/nitro](https://evil.tk)", "masked"), ("https://grabify.link/x", "logger"), ("https://bit.ly/x", "short")):
            self.assertEqual(wf.scam_link(url, shorteners=True), code, url)
        for url in ("https://discord.com/x", "https://steamcommunity.com/id/a", "https://discord.js.org", "https://stream.tv", "https://twitch.tv/a", "https://realblackhu.hu"):
            self.assertIsNone(wf.scam_link(url, shorteners=True), url)
        self.assertIsNone(wf.scam_link("https://bit.ly/x"))
        self.assertEqual(wf.clean_domain("https://www.Example.com/a?b"), "example.com")
        self.assertIsNone(wf.clean_domain("not a site"))

    def test_rules_follow_the_settings(self):
        cfg, more = {"anti_links": 1}, dict(extras.DEFAULTS)
        self.assertEqual(AutoModCog.content_rule("https://example.com", 0, cfg, more), "Link")
        more["automod_allowed_domains"] = '["example.com"]'
        self.assertIsNone(AutoModCog.content_rule("https://example.com", 0, cfg, more))
        self.assertIsNone(AutoModCog.content_rule("anything at all", 0, {}, dict(extras.DEFAULTS)))


class Raid(unittest.IsolatedAsyncioTestCase):
    def member(self, **kw):
        now = discord.utils.utcnow()
        base = dict(id=5, bot=False, name="x", global_name=None, avatar=object(), created_at=now - timedelta(days=400), public_flags=SimpleNamespace(verified_bot=False))
        return SimpleNamespace(**{**base, **kw})

    def test_suspicious_accounts(self):
        cfg = {**extras.DEFAULTS, "raid_min_age_days": 7, "raid_no_avatar": 1, "raid_names": '["spam"]', "raid_unverified_bots": 1}
        self.assertIsNone(AutoModCog.suspicious(self.member(), cfg))
        for kw in ({"created_at": discord.utils.utcnow()}, {"avatar": None}, {"name": "xXspamXx"}, {"bot": True}):
            self.assertIsNotNone(AutoModCog.suspicious(self.member(**kw), cfg), kw)
        self.assertIsNone(AutoModCog.suspicious(self.member(avatar=None, created_at=discord.utils.utcnow()), extras.DEFAULTS))

    async def test_raid_mode_acts_and_restores(self):
        cog = AutoModCog(MagicMock())
        cog.bot.db.get_language = AsyncMock(return_value="en")
        guild = MagicMock(id=1, owner_id=99, verification_level=discord.VerificationLevel.low)
        guild.edit, member = AsyncMock(), MagicMock(id=5, guild=guild)
        member.kick = AsyncMock()
        guild.get_member.return_value = member
        cog.bot.get_guild.return_value = guild
        cfg = {**extras.DEFAULTS, "raid_action": "kick", "raid_verification": 1, "raid_minutes": 0}
        with patch.object(cog, "_raid_alert", AsyncMock()) as alert:
            await cog.start_raid_mode(guild, cfg, [5])
        member.kick.assert_awaited_once()
        self.assertTrue(alert.await_args.kwargs["ping"])
        self.assertEqual(guild.edit.await_args.kwargs["verification_level"], discord.VerificationLevel.highest)
        await cog._end_raid_later(1, 0)
        self.assertEqual(guild.edit.await_args.kwargs["verification_level"], discord.VerificationLevel.low)


class Roles(unittest.TestCase):
    def test_old_single_role_until_the_list_is_saved(self):
        old = {"welcome_role_id": 7, "welcome_bot_role_id": None}
        self.assertEqual(extras.autoroles(old, dict(extras.DEFAULTS)), [7])
        self.assertEqual(extras.autoroles(old, {"autoroles_members": "[1, 2]"}), [1, 2])
        self.assertEqual(extras.autoroles(old, {"autoroles_members": "[]"}), [])


class Deals(unittest.IsolatedAsyncioTestCase):
    def test_parsers_and_choice(self):
        free = gd.parse_giveaways([
            {"id": 1, "title": "A", "worth": "$9.99", "open_giveaway_url": "https://x.y/1", "type": "Game", "platforms": "PC, Steam", "end_date": "N/A", "status": "Active"},
            {"id": 2, "title": "B", "worth": "N/A", "open_giveaway_url": "https://x.y/2", "type": "DLC", "platforms": "PC, GOG", "end_date": "2020-01-01 00:00:00", "status": "Active"},
            {"id": 3, "title": "C", "open_giveaway_url": "javascript:alert(1)", "type": "Game", "platforms": "Steam"}])
        self.assertEqual([(d.kind, d.store, d.title) for d in free], [("free", "steam", "A")])
        row = {"storeID": "1", "savings": "80.4", "normalPrice": "20", "salePrice": "4", "dealID": "abc", "title": "Low", "gameID": "9", "steamRatingPercent": "50"}
        deals = gd.parse_discounts([row, {**row, "title": "Good", "gameID": "8", "steamRatingPercent": "95"}, {**row, "storeID": "99"}, {}])
        self.assertEqual(len(deals), 2)
        chosen = gd.pick(deals + free, kinds={"discount"}, stores={"steam"}, min_discount=75, min_rating=70)
        self.assertEqual([d.title for d in chosen], ["Good"])
        self.assertEqual(gd.pick(chosen, kinds={"discount"}, stores={"steam"}, posted={chosen[0].key}), [])

    def test_calendar(self):
        rows = gd.load_calendar()
        self.assertEqual([d.title for d in gd.parse_calendar(rows, date(2026, 12, 22))], ["Steam Winter Sale 2026"])
        self.assertEqual(gd.parse_calendar(rows, date(2026, 12, 1)), [])

    async def test_a_dead_source_does_not_stop_the_others(self):
        source = gd.DealSource(lambda: None)
        with patch.object(source, "_epic", AsyncMock(side_effect=aiohttp.ClientError())), \
                patch.object(source, "_giveaways", AsyncMock(return_value=[gd.Deal("k", "free", "gog", "G", "https://g")])):
            self.assertEqual([d.title for d in await source.get({"free"})], ["G"])
        self.assertIn("epic", source.errors)


class TikTok(unittest.IsolatedAsyncioTestCase):
    async def test_page_is_used_when_the_api_refuses(self):
        user = {"user": {"uniqueId": "a", "nickname": "A", "status": 2, "roomId": "55"}, "liveRoom": {"title": "Hi"}}
        page = f'<script id="SIGI_STATE" type="application/json">{json.dumps({"LiveRoom": {"liveRoomUserInfo": user}})}</script>'
        fetcher = streams.StreamFetcher(None)
        with patch.object(fetcher, "_get_text", AsyncMock(side_effect=[streams.StreamError("A platform hibát adott (HTTP 403)."), page])):
            self.assertEqual((await fetcher.tiktok_live("a")).live_id, "55")
        with patch.object(fetcher, "_get_text", AsyncMock(side_effect=streams.StreamError("A platform hibát adott (HTTP 403)."))) as get:
            for _ in range(2):
                with self.assertRaises(streams.StreamError):
                    await fetcher.tiktok_live("a")
            self.assertEqual(get.await_count, 2)   # the second round waits instead of asking again


class SignOut(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "s.db")
        await self.db.connect()
        self.patches = [patch.object(Config, "DASHBOARD_HOST", "127.0.0.1"), patch.object(Config, "DASHBOARD_PORT", PORT),
                        patch.object(Config, "DASHBOARD_URL", "https://dash.example")]
        for p in self.patches:
            p.start()
        self.dash = server.Dashboard(MagicMock(db=self.db, guilds=[]))
        await self.dash.start()

    async def asyncTearDown(self):
        await self.dash.stop()
        for p in self.patches:
            p.stop()
        await self.db.close()
        self.tmp.cleanup()

    async def test_every_origin_a_browser_may_send(self):
        for origin in ("null", "https://dash.example", "http://10.0.0.5:8080", None):
            token = server.sign(UID, 600, "session")
            async with aiohttp.ClientSession() as s:
                headers = {"Cookie": f"{server.COOKIE}={token}", **({"Origin": origin} if origin else {})}
                async with s.post(f"http://127.0.0.1:{PORT}/logout", headers=headers, allow_redirects=False) as r:
                    self.assertEqual((r.status, r.headers["Location"]), (303, "/"), origin)
                    self.assertIn(f'{server.COOKIE}=""', r.headers["Set-Cookie"])
                    self.assertNotEqual(r.headers["Referrer-Policy"], "no-referrer")
                self.assertIsNone(server.verify(token, "session"))

    async def test_static_files_are_compressed_and_confined(self):
        async with aiohttp.ClientSession(auto_decompress=False) as s:
            async with s.get(f"http://127.0.0.1:{PORT}/static/icons.js", headers={"Accept-Encoding": "gzip"}) as r:
                self.assertEqual(r.headers["Content-Encoding"], "gzip")
                self.assertLess(len(await r.read()), 60_000)
                tag = r.headers["ETag"]
            async with s.get(f"http://127.0.0.1:{PORT}/static/icons.js", headers={"If-None-Match": tag}) as r:
                self.assertEqual(r.status, 304)
            async with s.get(f"http://127.0.0.1:{PORT}/static/%2e%2e/server.py") as r:
                self.assertEqual(r.status, 404)


if __name__ == "__main__":
    unittest.main()
