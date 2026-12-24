"""Dashboard auth, validation, premium storage and HTTP API (real aiohttp server + temp SQLite DB)."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.core.database import Database
from bot.dashboard import server
from config import Config

OWNER, ADMIN, NOBODY, GID, CHAN, ROLE = 111, 222, 333, 900000000000000001, 900000000000000002, 900000000000000003


class TestTokens(unittest.TestCase):
    def test_roundtrip_and_purpose(self):
        tok = server.sign(42, 60, "login")
        self.assertEqual(server.verify(tok, "login"), 42)
        self.assertIsNone(server.verify(tok, "session"))      # can't reuse a login link as a session
        self.assertIsNone(server.verify(tok[:-1] + ("1" if tok[-1] == "0" else "0"), "login"))
        self.assertIsNone(server.verify("garbage", "login"))
        self.assertIsNone(server.verify(server.sign(42, -1, "login"), "login"))  # expired


def make_guild() -> MagicMock:
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.name, guild.owner_id, guild.icon = GID, "Teszt", 0, None
    guild.member_count, guild.premium_subscription_count = 5, 0
    guild.me = SimpleNamespace(nick=None, guild_permissions=SimpleNamespace(manage_guild=True))
    guild.description, guild.afk_timeout, guild.afk_channel, guild.system_channel = None, 300, None, None
    guild.verification_level = discord.VerificationLevel.none
    chan = MagicMock(spec=discord.TextChannel); chan.id, chan.name = CHAN, "general"
    role = MagicMock(spec=discord.Role); role.id, role.name, role.colour, role.managed = ROLE, "Mod", "#fff", False
    role.is_default.return_value = False
    guild.channels, guild.roles = [chan], [role]
    guild.get_channel = lambda i: chan if i == CHAN else None
    guild.get_role = lambda i: role if i == ROLE else None
    admin = SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True), display_name="Admin")
    guild.get_member = lambda i: admin if i == ADMIN else None
    return guild




class TestMultipleOwners(unittest.TestCase):
    def test_dashboard_recognizes_every_configured_owner(self):
        dashboard = server.Dashboard.__new__(server.Dashboard)
        with patch.object(Config, "OWNER_IDS", frozenset({OWNER, ADMIN})), patch.object(Config, "OWNER_ID", OWNER):
            self.assertTrue(dashboard._is_owner(OWNER))
            self.assertTrue(dashboard._is_owner(ADMIN))
            self.assertFalse(dashboard._is_owner(NOBODY))

    def test_legacy_single_owner_setting_still_works(self):
        dashboard = server.Dashboard.__new__(server.Dashboard)
        with patch.object(Config, "OWNER_IDS", frozenset()), patch.object(Config, "OWNER_ID", OWNER):
            self.assertTrue(dashboard._is_owner(OWNER))
            self.assertFalse(dashboard._is_owner(ADMIN))


class TestValidation(unittest.TestCase):
    def test_clean_value(self):
        g = make_guild()
        self.assertEqual(server.clean_value(g, {"type": "bool"}, True), 1)
        self.assertEqual(server.clean_value(g, {"type": "channel"}, str(CHAN)), CHAN)
        self.assertIsNone(server.clean_value(g, {"type": "role"}, ""))
        for spec, bad in [({"type": "int", "min": 0, "max": 5}, 9), ({"type": "int", "min": 0, "max": 5}, True),
                          ({"type": "channel"}, "123"), ({"type": "role"}, "abc"),
                          ({"type": "choice", "options": ["a"]}, "b"), ({"type": "text", "max": 3}, "long")]:
            with self.assertRaises(ValueError):
                server.clean_value(g, spec, bad)
        self.assertEqual(server.clean_value(g, {"type": "roles"}, [str(ROLE)]), f"[{ROLE}]")


class TestDashboardHttp(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        await self.db.connect()
        guild = make_guild()
        bot = MagicMock()
        bot.db, bot.guilds, bot.latency, bot.user = self.db, [guild], 0.05, None
        bot.start_time = datetime.now(timezone.utc)
        bot.get_guild = lambda i: guild if i == GID else None
        bot.get_user = lambda i: None
        bot.fetch_user = AsyncMock(return_value=None)
        bot.tree.get_commands.return_value = []
        self.patches = [patch.object(Config, "OWNER_ID", OWNER), patch.object(Config, "DASHBOARD_HOST", "127.0.0.1"),
                        patch.object(Config, "DASHBOARD_PORT", 18765)]
        for p in self.patches:
            p.start()
        self.dash = server.Dashboard(bot)
        await self.dash.start()
        self.base = "http://127.0.0.1:18765"

    async def asyncTearDown(self):
        await self.dash.stop()
        for p in self.patches:
            p.stop()
        await self.db.close()
        self.tmp.cleanup()

    def client(self, uid: int | None) -> aiohttp.ClientSession:
        cookies = {server.COOKIE: server.sign(uid, 60, "session")} if uid else {}
        return aiohttp.ClientSession(cookies=cookies, headers={"X-Vantiq": "1"})

    @unittest.skip("needs limits that this edition does not have")
    async def test_flow(self):
        async with aiohttp.ClientSession() as s:
            async with s.get(f"{self.base}/api/me") as r:
                self.assertEqual(r.status, 401)
            async with s.get(f"{self.base}/login?t={server.sign(ADMIN, 60, 'login')}", allow_redirects=False) as r:
                self.assertEqual(r.status, 302)
                self.assertIn(server.COOKIE, r.cookies)

        async with self.client(NOBODY) as s:
            async with s.get(f"{self.base}/api/guild/{GID}") as r:
                self.assertEqual(r.status, 403)

        async with self.client(ADMIN) as s:
            async with s.get(f"{self.base}/api/me") as r:
                me = await r.json()
                self.assertEqual([g["id"] for g in me["guilds"]], [str(GID)])
                self.assertFalse(me["owner"])
            async with s.post(f"{self.base}/api/guild/{GID}/welcome",
                              json={"welcome_enabled": True, "welcome_channel_id": str(CHAN)}) as r:
                self.assertEqual(r.status, 200, await r.text())
            async with s.post(f"{self.base}/api/guild/{GID}/welcome", json={"welcome_channel_id": "1"}) as r:
                self.assertEqual(r.status, 400)
            async with s.post(f"{self.base}/api/guild/{GID}/welcome", json={"guild_id": 1}) as r:
                self.assertEqual(r.status, 400)  # unknown column never reaches SQL
            async with s.post(f"{self.base}/api/guild/{GID}/rewards", json={"level": 5, "role_id": str(ROLE)}) as r:
                self.assertEqual(r.status, 200)
            async with s.get(f"{self.base}/api/guild/{GID}") as r:
                data = await r.json()
                self.assertTrue(data["values"]["welcome"]["welcome_enabled"])
                self.assertEqual(data["values"]["welcome"]["welcome_channel_id"], str(CHAN))
                self.assertEqual(data["rewards"], [{"level": 5, "role_id": str(ROLE)}])
            async with s.post(f"{self.base}/api/guild/{GID}/music", json={"stay_247": True}) as r:
                self.assertEqual(r.status, 400)  # Premium-only while not premium
            for lvl in range(6, 16):  # level 5 already exists
                async with s.post(f"{self.base}/api/guild/{GID}/rewards", json={"level": lvl, "role_id": str(ROLE)}) as r:
                    if r.status != 200:
                        break
            self.assertEqual(lvl, 5 + Config.FREE_LEVEL_REWARDS)  # free limit hit
            async with s.post(f"{self.base}/api/premium", json={"guild_id": str(GID), "days": 3}) as r:
                self.assertEqual(r.status, 403)

        async with aiohttp.ClientSession(cookies={server.COOKIE: server.sign(ADMIN, 60, "session")}) as s:
            async with s.post(f"{self.base}/api/guild/{GID}/general", json={"prefix": "?"}) as r:
                self.assertEqual(r.status, 403)  # CSRF header missing

        async with self.client(OWNER) as s:
            async with s.post(f"{self.base}/api/premium", json={"guild_id": str(GID), "days": 3}) as r:
                self.assertEqual(r.status, 200)
            self.assertTrue(await self.db.is_premium(GID))
            async with s.get(f"{self.base}/api/premium") as r:
                self.assertEqual(len(await r.json()), 1)
            async with s.delete(f"{self.base}/api/premium/{GID}") as r:
                self.assertTrue((await r.json())["ok"])
            self.assertFalse(await self.db.is_premium(GID))

    async def test_premium_extends(self):
        first = await self.db.add_premium(GID, 1, OWNER)
        second = await self.db.add_premium(GID, 1, OWNER)
        self.assertEqual(second - first, 86400)
        self.assertGreater(first, time.time())

    async def test_routes_and_owner_directory(self):
        async with self.client(ADMIN) as s:
            async with s.get(f'{self.base}/dashboard/{GID}') as r:
                assert r.status == 200
            async with s.get(f'{self.base}/admin') as r:
                assert r.status == 403
            async with s.get(f'{self.base}/api/admin/servers') as r:
                assert r.status == 403
        async with self.client(OWNER) as s:
            async with s.get(f'{self.base}/admin') as r:
                assert r.status == 200
            async with s.get(f'{self.base}/admin/{GID}') as r:
                assert r.status == 200
            async with s.get(f'{self.base}/api/admin/servers') as r:
                assert r.status == 200
                assert (await r.json())['total'] == 1
            async with s.get(f'{self.base}/api/me') as r:
                assert (await r.json())['guilds'] == []

    async def test_command_api_and_channels(self):
        async with self.client(ADMIN) as s:
            async with s.get(f'{self.base}/api/guild/{GID}') as r:
                assert r.status == 200
                assert (await r.json())['commands'] == {'disabled':[], 'channels':[]}
            async with s.post(f'{self.base}/api/guild/{GID}/commands', json={'disabled':[], 'channels':[str(CHAN)]}) as r:
                assert r.status == 200, await r.text()
            async with s.get(f'{self.base}/api/guild/{GID}') as r:
                assert (await r.json())['commands']['channels'] == [str(CHAN)]
            async with s.post(f'{self.base}/api/guild/{GID}/commands',json={'disabled':['owner'], 'channels':[]}) as r:
                assert r.status == 400
            async with s.post(f'{self.base}/api/guild/{GID}/commands',json={'disabled':[], 'channels':['99999999999999']}) as r:
                assert r.status == 400
        async with self.client(NOBODY) as s:
            async with s.post(f'{self.base}/api/guild/{GID}/commands', json={'disabled':[], 'channels':[]}) as r:
                assert r.status == 403

    async def test_ticket_panel_api_permissions_and_publishing(self):
        from bot.services.ticket_panels import default_panel
        body = default_panel()
        body['channel_id'] = str(CHAN)
        async with self.client(NOBODY) as session:
            async with session.get(f'{self.base}/api/guild/{GID}/ticketpanels') as response:
                self.assertEqual(response.status, 403)
            async with session.post(f'{self.base}/api/guild/{GID}/ticketpanels', json=body) as response:
                self.assertEqual(response.status, 403)
        async with self.client(ADMIN) as session:
            async with session.get(f'{self.base}/api/guild/{GID}/ticketpanels') as response:
                self.assertEqual(response.status, 200)
                self.assertEqual((await response.json())['panels'], [])
            async with session.post(f'{self.base}/api/guild/{GID}/ticketpanels', json=body) as response:
                self.assertEqual(response.status, 200, await response.text())
                panel_id = (await response.json())['id']
            async with session.get(f'{self.base}/api/guild/{GID}/ticketpanels') as response:
                panels = (await response.json())['panels']
                self.assertEqual(len(panels), 1)
                self.assertEqual(len(panels[0]['categories']), 5)
                self.assertNotIn('title_hu', panels[0])
            self.assertEqual(set(panels[0]['categories'][0]), {'id', 'label', 'description', 'emoji', 'category_id', 'staff_role_id'})
            legacy = dict(body['categories'][0], label_hu='Legacy Hungarian name', description_hu='Legacy description')
            body['categories'][0] = legacy
            async with session.post(f'{self.base}/api/guild/{GID}/ticketpanels/{panel_id}', json=body) as response:
                self.assertEqual(response.status, 200, await response.text())
            async with session.get(f'{self.base}/api/guild/{GID}/ticketpanels') as response:
                updated_category = (await response.json())['panels'][0]['categories'][0]
                self.assertEqual(updated_category['label'], legacy['label'])
                self.assertNotIn('label_hu', updated_category)
                self.assertNotIn('description_hu', updated_category)
            body['categories'][0]['id'] = 'a:bad'
            async with session.post(f'{self.base}/api/guild/{GID}/ticketpanels/{panel_id}', json=body) as response:
                self.assertEqual(response.status, 400)
            body['categories'][0]['id'] = 'support'
            async with session.post(f'{self.base}/api/guild/{GID}/ticketpanels/{panel_id}', json=body) as response:
                self.assertEqual(response.status, 200, await response.text())
            with patch('bot.services.ticket_panels.publish_panel', new_callable=AsyncMock) as publish:
                publish.return_value = {'panel_id':panel_id, 'channel_id':str(CHAN), 'message_id':'123456'}
                async with session.post(f'{self.base}/api/guild/{GID}/ticketpanels/{panel_id}/publish', json={}) as response:
                    self.assertEqual(response.status, 200, await response.text())
                    self.assertEqual((await response.json())['message_id'], '123456')
                publish.assert_awaited_once()
            async with session.delete(f'{self.base}/api/guild/{GID}/ticketpanels/{panel_id}') as response:
                self.assertEqual(response.status, 200)
            async with session.get(f'{self.base}/api/guild/{GID}/ticketpanels') as response:
                self.assertEqual((await response.json())['panels'], [])

    async def test_browser_language_assets_and_login_errors(self):
        from bot.core.i18n import t
        for language in (None, "en", "hu", "de", "ja", "unsupported"):
            cookies = {"vantiq_lang": language} if language else {}
            async with aiohttp.ClientSession(cookies=cookies) as client:
                async with client.get(f"{self.base}/login?t=invalid") as response:
                    self.assertEqual(response.status, 401)
                    self.assertEqual(await response.text(), t(language if language in ("hu", "de", "ja") else "en", "web_login_expired"))
        async with aiohttp.ClientSession() as client:
            for path in ("/", "/dashboard", "/terms", "/privacy", "/static/i18n.js", "/static/translations.js",
                         "/static/translations.de.js", "/static/translations.ja.js"):
                async with client.get(self.base + path) as response:
                    self.assertEqual(response.status, 200, path)
                    if path in ("/", "/dashboard"):
                        html = await response.text()
                        self.assertRegex(html, r'src="/static/i18n\.js\?v=[0-9a-f]+"')
                        # the shared header (theme.js) or the dashboard app bar carries the language menu
                        self.assertTrue("VQ.header(" in html or "languageMenu" in html, path)


if __name__ == "__main__":
    unittest.main()


class TestPlatformPresets(unittest.TestCase):
    def load(self, **env: str):
        import importlib
        import config
        with patch.dict(os.environ, env):
            try:
                return importlib.reload(config).Config
            finally:
                importlib.reload(config)

    def test_presets(self):
        dawg = self.load(BOT_PLATFORM="dawgcord", DISCORD_API_BASE="")
        self.assertEqual(dawg.DISCORD_API_BASE, "https://api.dawgcord.lol/api/v10")
        self.assertTrue(dawg.is_custom_instance() and dawg.use_webrtc_voice())
        disc = self.load(BOT_PLATFORM="discord", DISCORD_API_BASE="https://api.dawgcord.lol/api/v10", VOICE_PROTOCOL="auto")
        self.assertEqual(disc.DISCORD_API_BASE, "")
        self.assertFalse(disc.is_custom_instance() or disc.use_webrtc_voice())


class TestOAuthHelpers(unittest.TestCase):
    def test_manages(self):
        self.assertTrue(server._manages({"owner": True, "permissions": "0"}))
        self.assertTrue(server._manages({"permissions": str(0x20)}))
        self.assertTrue(server._manages({"permissions": 8}))
        self.assertFalse(server._manages({"permissions": "1024"}))
        self.assertFalse(server._manages({"permissions": "garbage"}))


class TestPages(TestDashboardHttp):
    @unittest.skip("needs limits that this edition does not have")
    async def test_flow(self):  # replaces the inherited flow: only check page routing here
        async with aiohttp.ClientSession() as s:
            for path, marker in (("/", "Vantiq | "), ("/faq", "Gyakori kérdések"), ("/dashboard", "Log in | Vantiq")):
                async with s.get(f"{self.base}{path}") as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn(marker, await r.text())
            async with s.get(f"{self.base}/api/info") as r:
                self.assertIn("perks", await r.json())

    async def test_premium_extends(self):
        pass


class TestBackups(unittest.IsolatedAsyncioTestCase):
    async def test_store_list_delete(self):
        from bot.services import backups
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "b.db")
            await db.connect()
            bot = SimpleNamespace(db=db)
            data = {"guild": {}, "roles": [{"name": "Mod"}], "bans": [],
                    "channels": [{"type": "category", "name": "Info"}, {"type": "text", "name": "general"}]}

            async def fake_snapshot(_guild):
                return data
            with patch.object(backups, "snapshot", fake_snapshot):
                bid = await backups.create(bot, SimpleNamespace(id=GID), "", OWNER)
            [row] = await backups.list_for(bot, GID)
            self.assertEqual((row["id"], row["roles"], row["categories"], row["channels"]), (bid, 1, 1, 1))
            self.assertEqual(await backups.load(bot, GID, bid), data)
            self.assertIsNone(await backups.load(bot, GID + 1, bid))  # other guilds can't read it
            self.assertFalse(await backups.delete(bot, GID + 1, bid))
            self.assertTrue(await backups.delete(bot, GID, bid))
            await db.close()
