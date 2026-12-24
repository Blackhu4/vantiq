"""1.7.0: news, roles on the dashboard, picture styles, previews, the Muted role, /alerts, and who may use what."""
from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import discord  # noqa: E402
from aiohttp import web  # noqa: E402
from PIL import Image  # noqa: E402

from bot.cogs.moderation import find_mute_role  # noqa: E402
from bot.cogs.news import NewsCog  # noqa: E402
from bot.core import command_layout as layout  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.dashboard.roles_api import RolesApi  # noqa: E402
from bot.dashboard.site_api import SiteApi  # noqa: E402
from bot.services import advent, cards, news, translator  # noqa: E402

STATIC = ROOT / "bot/dashboard/static"
NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
OWNER, ADMIN, MANAGER, GID = 1, 2, 3, 500
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Paper</title>
<item><title>First &amp; best</title><link>https://example.com/1</link><description>&lt;p&gt;Some &lt;b&gt;text&lt;/b&gt;&lt;/p&gt;</description><pubDate>Wed, 23 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Sport thing</title><link>https://example.com/2</link><pubDate>Wed, 23 Dec 2026 11:00:00 GMT</pubDate></item></channel></rss>"""


def article(title, minutes=5, source="A", **more):
    return news.Article(key=title, title=title, url="https://example.com/" + title, published=NOW - timedelta(minutes=minutes), source=source, **more)


class News(unittest.IsolatedAsyncioTestCase):
    def test_reading_and_choosing(self):
        name, found = news.parse(RSS, "Paper", "en", "tech")
        self.assertEqual((name, [a.title for a in found]), ("Paper", ["First & best", "Sport thing"]))
        self.assertEqual(found[0].summary, "Some text")
        with self.assertRaises(ValueError):
            news.parse("<html><body>no feed</body></html>")
        cfg = {**news.DEFAULTS, "max": 3}
        many = [article("a1", 1), article("a2", 2), article("a3", 3), article("b1", 9, "B"), article("old", 60 * 24 * 30)]
        self.assertEqual([a.title for a in news.pick(many, set(), cfg, NOW)], ["a1", "b1", "a2"])   # the newspapers take turns
        self.assertEqual([a.title for a in news.pick(many, {"a1", "a2"}, cfg, NOW)], ["a3", "b1"])
        self.assertEqual([a.title for a in news.pick(many, set(), {**cfg, "only": ["B1"]}, NOW)], ["b1"])
        self.assertEqual([a.title for a in news.pick(many, set(), {**cfg, "skip": ["a"]}, NOW)], ["b1"])

    def test_sources(self):
        for sid, (name, lang, cid, url) in news.SOURCES.items():
            self.assertTrue(url.startswith("https://") and name and cid in news.CATEGORIES and len(lang) == 2, sid)
        self.assertEqual({c for _, _, c, _ in news.SOURCES.values()}, set(news.CATEGORIES))

    async def test_translation(self):
        cog = SimpleNamespace(bot=SimpleNamespace(session=None))
        english, hungarian = article("Hello"), article("Szia", language="hu")
        with patch("bot.services.translator.translate", AsyncMock(side_effect=lambda _s, text, source, target: f"{text}:{source}>{target}")):
            self.assertTrue(await NewsCog.localize(cog, [english, hungarian], "hu"))
        self.assertEqual((english.title, english.translated, hungarian.title, hungarian.translated), ("Hello:en>hu", True, "Szia", False))
        with patch("bot.services.translator.translate", AsyncMock(return_value=None)):
            self.assertFalse(await NewsCog.localize(cog, [article("x")], "hu"))

    async def test_next_translator_when_one_is_down(self):
        translator._known.clear()
        translator._resting.clear()
        try:
            with patch("bot.services.translator._google", AsyncMock(side_effect=translator.WebError("down"))), patch("bot.services.translator._mymemory", AsyncMock(return_value="Szia")) as second:
                self.assertEqual(await translator.translate(None, "Hi", "en", "hu"), "Szia")
                self.assertEqual(await translator.translate(None, "Hi", "en", "hu"), "Szia")   # remembered
                self.assertEqual(second.await_count, 1)
                self.assertEqual(await translator.translate(None, "Hi", "hu", "hu"), "Hi")
        finally:
            translator._known.clear()
            translator._resting.clear()


class Role(SimpleNamespace):
    def __hash__(self):
        return self.id


def role(rid, position, name="Role", perms=0, managed=False, default=False):
    out = Role(id=rid, name=name, position=position, permissions=discord.Permissions(perms), managed=managed, hoist=False, mentionable=False, members=[], colour=discord.Colour(0), color=discord.Colour(0),
                          secondary_colour=None, tertiary_colour=None, display_icon=None, is_default=lambda: default, edit=AsyncMock(), delete=AsyncMock())
    out.edit.return_value = out
    return out


class Roles(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.everyone, self.low, self.mid, self.botrole, self.high = role(GID, 0, "@everyone", default=True), role(11, 1, "Low"), role(12, 2, "Mid"), role(13, 3, "Vantiq", managed=True), role(14, 4, "High")
        roles = [self.everyone, self.low, self.mid, self.botrole, self.high]
        people = {ADMIN: SimpleNamespace(guild_permissions=discord.Permissions(administrator=True), top_role=self.mid), MANAGER: SimpleNamespace(guild_permissions=discord.Permissions(manage_guild=True, manage_roles=True), top_role=self.high)}
        self.guild = SimpleNamespace(id=GID, owner_id=OWNER, roles=roles, _roles={r.id: r for r in roles}, member_count=9, features=[], get_role=lambda i: next((r for r in roles if r.id == i), None),
                                     get_member=people.get, fetch_member=AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason=""), "")), create_role=AsyncMock(return_value=role(20, 1, "New")), edit_role_positions=AsyncMock(),
                                     me=SimpleNamespace(top_role=self.botrole, guild_permissions=discord.Permissions(manage_roles=True, send_messages=True)))
        self.api = RolesApi()
        self.api._guild = lambda _r: self.guild
        self.api._user_id = lambda r: r.uid

        async def body(r):
            return r.body
        self.api._json = body

    def ask(self, uid, rid=None, **body):
        return SimpleNamespace(uid=uid, body=body, match_info={"rid": str(rid)} if rid else {})

    async def test_only_administrators(self):
        for uid in (MANAGER, 99):   # Manage Server and even Manage Roles are not enough
            for call in (self.api.api_roles, self.api.api_role_save, self.api.api_role_order, self.api.api_role_delete):
                with self.assertRaises(web.HTTPForbidden):
                    await call(self.ask(uid, 11))
        shown = json.loads((await self.api.api_roles(self.ask(ADMIN))).body)
        self.assertEqual({r["name"]: r["editable"] for r in shown["items"]}, {"High": False, "Vantiq": False, "Mid": False, "Low": True, "@everyone": True})
        shown = json.loads((await self.api.api_roles(self.ask(OWNER))).body)
        self.assertTrue(next(r for r in shown["items"] if r["name"] == "Mid")["editable"])

    async def test_order_of_the_roles_protects(self):
        good = {"name": "X", "permissions": ["send_messages"], "colors": ["#ff0000"]}
        for uid, rid in ((ADMIN, 12), (ADMIN, 14), (OWNER, 14), (OWNER, 13)):
            with self.assertRaises(web.HTTPForbidden):
                await self.api.api_role_save(self.ask(uid, rid, **good))
            with self.assertRaises(web.HTTPForbidden):
                await self.api.api_role_delete(self.ask(uid, rid))
        self.assertEqual((await self.api.api_role_save(self.ask(ADMIN, 11, **good))).status, 200)
        self.assertEqual(self.low.edit.await_args.kwargs["name"], "X")
        with self.assertRaises(web.HTTPForbidden):
            await self.api.api_role_delete(self.ask(OWNER, GID))

    async def test_the_bot_gives_only_what_it_has(self):
        answer = await self.api.api_role_save(self.ask(OWNER, None, name="New", permissions=["ban_members"], colors=[]))
        self.assertEqual(answer.status, 400)
        self.assertIn("Tagok kitiltása", json.loads(answer.body)["errors"]["permissions"])
        self.guild.create_role.assert_not_awaited()
        answer = await self.api.api_role_save(self.ask(OWNER, None, name="New", permissions=["send_messages"], colors=["#00ff00"]))
        self.assertEqual(answer.status, 200)
        self.assertEqual(self.guild.create_role.await_args.kwargs["colour"], discord.Colour(0x00FF00))
        for bad in ({"name": ""}, {"permissions": ["nonsense"]}, {"colors": ["red"]}, {"colors": ["#111111", "#222222"]}):
            self.assertEqual((await self.api.api_role_save(self.ask(OWNER, None, **{"name": "N", "permissions": [], "colors": [], **bad}))).status, 400, bad)

    async def test_sorting(self):
        self.assertEqual((await self.api.api_role_order(self.ask(OWNER, None, order=["11"]))).status, 409)
        self.assertEqual((await self.api.api_role_order(self.ask(OWNER, None, order=["11", "12", "14"]))).status, 409)
        self.assertEqual((await self.api.api_role_order(self.ask(OWNER, None, order=["11", "12"]))).status, 200)
        self.assertEqual((self.low.position, self.mid.position), (2, 1))


class Pictures(unittest.TestCase):
    def test_every_style(self):
        for name, draw in cards.DRAW.items():
            for title, text in (("Welcome", "Hi Bence"), ("Üdv " * 30, "szöveg " * 120), ("", "")):
                with Image.open(io.BytesIO(draw(title, text, "footer", "#22aa88", None, b"not a picture", "Bence"))) as img:
                    self.assertGreater(img.width, 600, name)

    def test_own_look_of_every_message(self):
        old = {"card_color": "#112233", "card_background": "https://a.b/c.png"}
        self.assertEqual(cards.look(old, "level"), {"style": "expressive", "color": "#112233", "background": "https://a.b/c.png"})
        own = {**old, "level_card_style": "minimal", "level_card_color": "#445566", "level_card_background": ""}
        self.assertEqual(cards.look(own, "level"), {"style": "minimal", "color": "#445566", "background": None})
        self.assertEqual(cards.look(own, "birthday")["color"], "#112233")


class Commands(unittest.IsolatedAsyncioTestCase):
    def test_names(self):
        for old, new in {"social": "alerts social", "social add": "alerts social add", "gamenews channel": "alerts games channel", "stream add": "alerts social add"}.items():
            if old.startswith("stream") and layout.renamed(old) == old:
                continue
            self.assertEqual(layout.renamed(old), new)
        self.assertEqual(layout.renamed("alerts social add"), "alerts social add")

    async def test_switched_off_commands_follow(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.db"
            db = Database(path)
            await db.connect()
            await db.execute("INSERT INTO guild_settings (guild_id, disabled_commands) VALUES (5, '[\"gamenews\", \"minecraft\"]')")
            await db.execute("DELETE FROM bot_state WHERE name = 'commands_1_7'")
            await db.close()
            db = Database(path)
            await db.connect()
            try:
                row = await db.fetch_one("SELECT disabled_commands FROM guild_settings WHERE guild_id = 5")
                self.assertEqual(json.loads(row["disabled_commands"]), ["alerts games", "minecraft"])
                fid = await db.add_news_feed(5, 6, None, json.dumps({"categories": ["tech"]}))
                self.assertIsNone(await db.get_news_feed(7, fid))   # of another server
                self.assertEqual(news.config(await db.get_news_feed(5, fid))["categories"], ["tech"])
            finally:
                await db.close()

    def test_muted_role(self):
        class R(SimpleNamespace):
            def __lt__(self, other):
                return self.position < other.position
        make = lambda rid, name, position, managed=False: R(id=rid, name=name, position=position, managed=managed, is_default=lambda: False)  # noqa: E731
        guild = SimpleNamespace(me=SimpleNamespace(top_role=make(9, "Vantiq", 5)), roles=[make(1, "Tag", 1), make(2, "Némított", 2), make(3, "MUTED", 7)])
        self.assertEqual(find_mute_role(guild).id, 2)
        guild.roles = [make(3, "Muted", 7)]   # above the bot: useless
        self.assertIsNone(find_mute_role(guild))


class Advent(unittest.IsolatedAsyncioTestCase):
    async def test_every_shared_server_can_be_chosen(self):
        cal = {**advent.defaults(datetime.now(timezone.utc).date()), "enabled": True}
        guilds = [SimpleNamespace(id=i, name=f"S{i}", icon=None, get_member=lambda uid, i=i: object() if i != 3 else None) for i in (1, 2, 3, 4)]
        guilds[3].get_member = lambda uid: None
        api = SiteApi()
        api.bot = SimpleNamespace(guilds=guilds, get_guild=lambda i: next(g for g in guilds if g.id == i), db=SimpleNamespace(list_advent=AsyncMock(return_value=[{"guild_id": 2}, {"guild_id": 3}])))
        api.oauth_guilds, api._restore_oauth_session, api._can_manage = {7: [{"id": "3"}]}, AsyncMock(), lambda uid, g: g.id == 1
        api._optional_user = lambda r: 7
        api._member_calendar = AsyncMock(side_effect=lambda g, c, uid: {"server": g.name})
        with patch("bot.dashboard.site_api.ad.load", return_value=cal), patch("bot.dashboard.site_api.ad.running", return_value=True), patch("bot.dashboard.site_api.running", return_value=True):
            async def get(server=""):
                return json.loads((await api.api_advent(SimpleNamespace(query={"server": server}, cookies={}, headers={}))).body)
            first = await get()
            self.assertEqual([(s["id"], s["has"]) for s in first["servers"]], [("2", True), ("3", True), ("1", False)])   # 3 only from Discord's list, 4 is not theirs
            self.assertEqual(first["calendar"], {"server": "S2"})
            self.assertEqual((await get("3"))["calendar"], {"server": "S3"})
            self.assertIsNone((await get("1"))["calendar"])
            self.assertEqual((await get("4"))["server"], "2")


class Website(unittest.TestCase):
    def test_docs(self):
        docs = (STATIC / "docs.js").read_text("utf-8")
        ids = re.findall(r'^    \{ id: "([\w-]+)"', docs, re.M)
        self.assertEqual(len(ids), len(set(ids)), "a page is there twice")
        self.assertIn("news", ids)
        known = set(re.findall(r"(?:^  |, )\"?([\w-]+)\"?: \[", docs[docs.index("const DOC_PAGES"):docs.index("const PERMISSIONS")], re.M))
        self.assertLessEqual(known, set(ids))

    def test_no_advent_question(self):
        self.assertNotRegex((STATIC / "faq.html").read_text("utf-8"), r"(?i)adventi")

    def test_menu(self):
        page = (STATIC / "index.html").read_text("utf-8")
        nav = page[page.index("const NAV = ["):page.index("\n];", page.index("const NAV = ["))]
        for gone in ("embeds", "minecraft", "streams", "gamenews"):
            self.assertNotIn(f'["{gone}"', nav)
        for there in ("roles", "alerts", "counters"):
            self.assertIn(f'["{there}"', nav)


if __name__ == "__main__":
    unittest.main()
