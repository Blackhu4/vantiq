"""1.1.0: own captcha and /login, verification, /role, renamed commands, look settings and link previews."""
import asyncio
import hashlib
import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import test_public_and_games as pub
from bot.cogs import roles as rl
from bot.core import features as ft
from bot.core.command_catalog import RENAMED
from bot.core.database import Database
from bot.dashboard import cap, look_api, server
from bot.services import verification as vf
from config import Config
from test_turn5_features import ADMIN, GID, OWNER

ROLE, NEW, PANEL = 900, 901, 902


def solve(challenge):
    """What the widget does in the browser."""
    out = []
    for i in range(1, challenge["challenge"]["c"] + 1):
        salt, target = cap._prng(f"{challenge['token']}{i}", cap.SIZE), cap._prng(f"{challenge['token']}{i}d", cap.DIFFICULTY)
        n = 0
        while not hashlib.sha256(f"{salt}{n}".encode()).hexdigest().startswith(target):
            n += 1
        out.append(n)
    return out


def easy():
    return patch.multiple(cap, COUNT=3, DIFFICULTY=1)


class Captcha(unittest.TestCase):
    def test_solve_once(self):
        with easy():
            c = cap.Cap()
            task = c.challenge("a")
            answers = solve(task)
            self.assertFalse(c.redeem(task["token"], [0, True, "x"])["success"])      # nonsense does not burn the challenge
            done = c.redeem(task["token"], answers)
            self.assertTrue(done["success"])
            self.assertFalse(c.redeem(task["token"], answers)["success"])
            self.assertTrue(c.use(done["token"]))
            self.assertFalse(c.use(done["token"]))
            for bad in (None, "", 1, "x" * 48):
                self.assertFalse(c.use(bad))

    def test_wrong_answer_and_limits(self):
        with easy():
            c = cap.Cap()
            task = c.challenge("a")
            wrong = [n + 1 if n else 1 for n in solve(task)]
            if c.redeem(task["token"], wrong)["success"]:
                self.skipTest("the next number was right too")
            self.assertTrue(all(c.challenge("b") for _ in range(cap.PER_MINUTE)))
            self.assertIsNone(c.challenge("b"))
            self.assertIsNotNone(c.challenge("c"))


def role(rid, position, **rights):
    r = MagicMock(spec=discord.Role)
    r.id, r.position, r.name, r.managed, r.mention = rid, position, f"r{rid}", False, f"<@&{rid}>"
    r.permissions = discord.Permissions(**rights)
    r.is_default.return_value = False
    r.__lt__ = lambda a, b: a.position < b.position
    r.__ge__ = lambda a, b: a.position >= b.position
    return r


class Discordish(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        await self.db.connect()
        self.bot = SimpleNamespace(db=self.db)
        self.bot.features = ft.FeatureStates(self.bot)
        self.verified, self.newbie, self.top, self.boss = role(ROLE, 3), role(NEW, 2), role(1, 10), role(2, 5, ban_members=True)
        g = self.guild = MagicMock(spec=discord.Guild)
        g.id, g.name, g.owner_id = GID, "Guild", 5
        g.get_role = lambda i: {ROLE: self.verified, NEW: self.newbie, 2: self.boss}.get(i)
        g.me = SimpleNamespace(top_role=self.top, guild_permissions=discord.Permissions.all())
        self.bot.get_guild = lambda i: g if i == GID else None
        m = self.member = MagicMock(spec=discord.Member)
        m.id, m.guild, m.roles, m.bot, m.name, m.mention, m.top_role = 77, g, [], False, "zay", "<@77>", role(0, 0)
        m.created_at, m.joined_at = datetime.now(timezone.utc) - timedelta(days=100), datetime.now(timezone.utc) - timedelta(minutes=30)
        m.guild_permissions = discord.Permissions.none()
        m.add_roles, m.remove_roles, m.kick = AsyncMock(), AsyncMock(), AsyncMock()
        g.members, g.get_member = [m], lambda i: m if i == 77 else None
        await self.db.update_extras(GID, verify_enabled=1, verify_role_id=ROLE, verify_new_role_id=NEW, verify_channel_id=PANEL, verify_since=1)
        vf._wrong.clear()
        vf._codes.clear()

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    def interaction(self):
        i = MagicMock()
        i.client, i.user, i.guild, i.guild_id = self.bot, self.member, self.guild, GID
        i.response = MagicMock(send_message=AsyncMock(), defer=AsyncMock(), edit_message=AsyncMock(), send_modal=AsyncMock())
        i.response.is_done.return_value = False
        i.followup.send = AsyncMock()
        return i


class Verification(Discordish):
    async def test_code_mode(self):
        i = self.interaction()
        await vf.begin(i)
        code = vf._codes[(GID, 77)][0]
        self.assertEqual(len(code), vf.CODE_LENGTH)
        self.assertIn("file", i.response.send_message.call_args.kwargs)
        self.member.roles = [self.newbie]
        await vf.answer(self.interaction(), code, "code")
        self.member.add_roles.assert_awaited_once()
        self.assertIs(self.member.add_roles.call_args.args[0], self.verified)
        self.assertIs(self.member.remove_roles.call_args.args[0], self.newbie)
        self.assertEqual((await self.db.fetch_one("SELECT COUNT(*) AS n FROM verified"))["n"], 1)

    async def test_wrong_answers_lock_or_kick(self):
        for fail in ("wait", "kick"):
            await self.db.update_extras(GID, verify_fail=fail, verify_tries=2)
            vf._wrong.clear()
            for _ in range(2):
                vf._remember((GID, 77), "RIGHT")
                await vf.answer(self.interaction(), "WRONG", "code")
            self.assertEqual(self.member.kick.await_count, 1 if fail == "kick" else 0)
            vf._remember((GID, 77), "RIGHT")
            await vf.answer(self.interaction(), "RIGHT", "code")      # still locked, even with the right answer
            self.member.add_roles.assert_not_awaited()

    async def test_an_answer_counts_once(self):
        await vf.answer(self.interaction(), "", "code")   # nothing was asked
        self.member.add_roles.assert_not_awaited()

    async def test_young_account(self):
        await self.db.update_extras(GID, verify_min_age_days=365)
        i = self.interaction()
        await vf.begin(i)
        self.assertIn("365", i.response.send_message.call_args.args[0])
        self.assertEqual(await vf.from_web(self.bot, GID, 77), "young")

    async def test_every_mode_starts(self):
        for mode in vf.MODES:
            await self.db.update_extras(GID, verify_mode=mode)
            await vf.begin(self.interaction())
        self.member.add_roles.assert_awaited_once()    # only the button mode finishes at once

    async def test_powerful_roles_are_refused(self):
        await self.db.update_extras(GID, verify_role_id=2)
        self.assertIn("moderátori", vf.problem(self.guild, await vf.load(self.db, GID)))
        self.assertEqual(await vf.from_web(self.bot, GID, 77), "broken")

    async def test_time_limit_only_for_new_members(self):
        await self.db.update_extras(GID, verify_kick_minutes=10, verify_since=int(time.time()))
        self.assertEqual(await self.db.verification_guilds(), [GID])
        self.assertEqual(await vf.sweep(self.bot, self.guild, await vf.load(self.db, GID)), 0)     # was here before
        await self.db.update_extras(GID, verify_since=1)
        self.assertEqual(await vf.sweep(self.bot, self.guild, await vf.load(self.db, GID)), 1)
        await self.db.update_extras(GID, verify_kick_minutes=0)
        self.assertEqual(await self.db.verification_guilds(), [])

    async def test_close_and_open_put_everything_back(self):
        def channel(cid, public):
            c = MagicMock()
            c.id, c.store = cid, {}
            c.permissions_for.return_value = SimpleNamespace(view_channel=public)
            c.overwrites_for = lambda who: discord.PermissionOverwrite(view_channel=c.store.get(id(who)))
            async def put(who, overwrite=None, reason=None):
                c.store[id(who)] = overwrite.view_channel if overwrite else None
            c.set_permissions = put
            return c
        rooms = [channel(PANEL, True), channel(1, True), channel(2, False)]
        self.guild.channels, self.guild.get_channel = rooms, lambda i: next((c for c in rooms if c.id == i), None)
        self.assertEqual(await vf.close_channels(self.bot, self.guild, await vf.load(self.db, GID)), (1, 0))
        self.assertEqual((rooms[1].store[id(self.guild.default_role)], rooms[1].store[id(self.verified)], rooms[2].store), (False, True, {}))
        self.assertEqual(await vf.open_channels(self.bot, self.guild, await vf.load(self.db, GID)), (1, 0))
        self.assertIsNone(rooms[1].store[id(self.guild.default_role)])
        self.assertIsNone(rooms[1].store[id(self.verified)])


class TemporaryRoles(Discordish):
    async def test_rules(self):
        me = SimpleNamespace(id=5, top_role=role(3, 0))
        self.assertIsNone(rl.problem(self.guild, me, self.verified, "en"))        # the owner
        low = SimpleNamespace(id=6, top_role=role(3, 3))
        self.assertIn("lower", rl.problem(self.guild, low, self.verified, "en"))
        self.assertIn("above", rl.problem(self.guild, me, self.top, "en"))

    async def test_expires(self):
        cog = rl.RolesCog(self.bot)
        self.guild.unavailable = False
        await self.db.save_temp_role(GID, 77, ROLE, int(time.time()) - 1, 5)
        await self.db.save_temp_role(GID, 77, NEW, int(time.time()) + 500, 5)
        self.member.roles = [self.verified, self.newbie]
        await rl.RolesCog.expire.coro(cog)
        self.member.remove_roles.assert_awaited_once()
        self.assertEqual([r["role_id"] for r in await self.db.list_temp_roles(GID)], [NEW])


class Upgrade(unittest.IsolatedAsyncioTestCase):
    async def test_old_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.db"
            db = Database(path)
            await db.connect()
            await db.close()
            con = sqlite3.connect(path)
            con.execute("ALTER TABLE guild_settings ADD COLUMN prefix TEXT DEFAULT '!'")
            con.execute("DELETE FROM bot_state WHERE name = 'commands_1_1'")
            con.execute("INSERT INTO guild_settings (guild_id, disabled_commands) VALUES (1, ?)", (json.dumps(["slots", "warnings", "ping"]),))
            con.commit()
            con.close()
            await db.connect()
            row = dict(await db.fetch_one("SELECT * FROM guild_settings WHERE guild_id = 1"))
            await db.close()
            self.assertEqual(json.loads(row["disabled_commands"]), sorted(["casino slots", "warn list", "ping"]))
            self.assertNotIn("prefix", row)
            self.assertNotIn("warn", {v for v in RENAMED.values()})


class Ping(unittest.TestCase):
    def test_reconnecting_shards_do_not_count(self):
        from bot.core.utils import ping_ms
        inf, nan = float("inf"), float("nan")
        for bot, wanted in ((SimpleNamespace(latency=inf), None), (SimpleNamespace(latency=nan), None), (SimpleNamespace(latency=.05), 50),
                            (SimpleNamespace(latency=inf, latencies=[(0, .04), (1, inf), (2, .06), (3, nan)]), 50), (SimpleNamespace(latency=nan, latencies=[]), None)):
            self.assertEqual(ping_ms(bot), wanted)


class Look(unittest.TestCase):
    def test_old_settings_still_count(self):
        look = look_api.site_look({"banner": "Hi", "layout": {"hide": False, "hidden": ["/premium"], "about": "x", "links": [{"label": "A", "url": "/a", "place": "footer"}]}})
        self.assertNotIn("premium", look["header"]["pages"])
        self.assertEqual((look["header"]["scroll"], look["footer"]["about"], look["footer"]["links"], look["notice"]["text"]), ("stay", "x", [{"label": "A", "url": "/a"}], "Hi"))
        self.assertNotIn("docs", look_api.PARTS["header"]["pages"])
        self.assertIn("docs", look_api.PARTS["footer"]["pages"])

    def test_clean(self):
        ok = look_api.clean("header", {"pages": ["faq", "nope", "faq"], "links": [{"label": "", "url": ""}, {"label": "A", "url": "https://a.b"}], "blur": 1, "scroll": "x"})
        self.assertEqual((ok["pages"], ok["links"], ok["blur"], ok["scroll"]), (["faq"], [{"label": "A", "url": "https://a.b"}], False, "hide"))
        for part, body in (("header", {"links": [{"label": "A", "url": "javascript:alert(1)"}]}), ("notice", {"text": "a", "label": "b"}), ("home", {"second_url": "//evil.example"}),
                           ("footer", {"links": [{"label": "A", "url": "/a"}] * 9})):
            with self.assertRaises(ValueError):
                look_api.clean(part, body)


class Http(pub.PublicHttp):
    test_open_ticket_ceiling = test_incidents = test_pages_use_versioned_files = None   # run in their own module

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.data = tempfile.TemporaryDirectory()
        self.patches = [patch.object(server, "DATA_DIR", Path(self.data.name)), easy(), patch.object(Config, "OAUTH_CLIENT_SECRET", "s")]
        for p in self.patches:
            p.start()
        self.bot.application_id = 123
        self.bot.features = ft.FeatureStates(self.bot)

    async def asyncTearDown(self):
        for p in self.patches:
            p.stop()
        self.data.cleanup()
        await super().asyncTearDown()

    async def token(self, s):
        async with s.post(self.base + "/cap/challenge", json={}) as r:
            task = await r.json()
        async with s.post(self.base + "/cap/redeem", json={"token": task["token"], "solutions": solve(task)}) as r:
            return (await r.json())["token"]

    async def test_login(self):
        async with self.client() as s:
            for path in ("/dashboard", f"/dashboard/{GID}/levels", "/admin/look"):
                async with s.get(self.base + path, allow_redirects=False) as r:
                    self.assertEqual((r.status, r.headers["Location"]), (302, f"/login?next={path}"))
            async with s.get(self.base + "/login") as r:
                self.assertIn("<title>Log in | Vantiq</title>", await r.text())
            async with s.post(self.base + "/api/login", json={"cap": "x"}) as r:
                self.assertEqual(r.status, 400)
            token = await self.token(s)
            async with s.post(self.base + "/api/login", json={"cap": token, "next": f"/dashboard/{GID}"}) as r:
                self.assertTrue((await r.json())["url"].startswith("https://discord.com/oauth2/authorize?client_id=123"))
                self.assertEqual(r.cookies["vantiq_next"].value.strip('"'), f"/dashboard/{GID}")
            async with s.post(self.base + "/api/login", json={"cap": token}) as r:
                self.assertEqual(r.status, 400)    # a captcha counts once
            async with s.get(self.base + "/callback?error=access_denied", allow_redirects=False) as r:
                self.assertEqual(r.headers["Location"], "/login?error=denied")
        async with self.client(ADMIN) as s, s.get(self.base + "/login?next=https://evil.example", allow_redirects=False) as r:
            self.assertEqual(r.headers["Location"], "/dashboard")

    async def test_pages_work_while_a_shard_reconnects(self):
        self.bot.latency = float("inf")
        for guild in self.bot.guilds:
            guild.me.joined_at = None
        async with self.client(OWNER) as s:
            for path in ("/api/me", "/api/status", "/api/admin/overview"):
                async with s.get(self.base + path) as r:
                    self.assertNotEqual(r.status, 500, path)

    async def test_look(self):
        async with self.client(ADMIN) as s:
            async with s.post(self.base + "/api/admin/look/header", json={}) as r:
                self.assertEqual(r.status, 403)
        async with self.client(OWNER) as s:
            async with s.post(self.base + "/api/admin/look/share", json={"pages": {"faq": {"title": "Ask <us>", "text": ""}}, "color": "#ff0000", "image": "data:text/html;base64,AA=="}) as r:
                self.assertEqual(r.status, 400)
            async with s.post(self.base + "/api/admin/look/share", json={"pages": {"faq": {"title": "Ask <us>", "text": ""}, "nope": {"title": "x"}}, "color": "#ff0000", "buttons": True}) as r:
                self.assertEqual(list((await r.json())["values"]["share"]["pages"]), ["faq"])
            async with s.post(self.base + "/api/admin/look/login", json={"captcha": False}) as r:
                self.assertEqual(r.status, 200)
            async with s.post(self.base + "/api/login", json={}) as r:
                self.assertEqual(r.status, 200)     # the captcha is off
        async with self.client() as s, s.get(self.base + "/faq") as r:
            text = await r.text()
            self.assertIn("<title>Ask &lt;us&gt; | Vantiq</title>", text)
            self.assertIn('data-own-title="Ask &lt;us&gt; | Vantiq"', text)

    async def test_discord_card(self):
        with patch.object(Config, "DASHBOARD_URL", "https://vantiq.example"):
            for name in ("home", "premium", "builder"):
                card = self.dash.head_meta(name, "/x")[2] if hasattr(self, "dash") else None
                if card is None:
                    self.skipTest("no dashboard object")
                raw = card.split('type="application/json">')[1].split("</script>")[0]
                self.assertLessEqual(len(raw.encode()), 3000)
                body = json.loads(raw)
                self.assertEqual((body["type"], [c["type"] for c in body["components"]]), (17, [12, 10, 14, 1]))

    async def test_verify_page(self):
        guild = self.bot.guilds[0]
        token = server.sign(ADMIN, 60, f"verify-{GID}")
        with patch.object(vf, "from_web", AsyncMock(return_value="ok")) as done:
            async with self.client() as s:
                async with s.get(f"{self.base}/api/verify?g={GID}&t={token}") as r:
                    self.assertEqual((await r.json())["server"], guild.name)
                for bad in ({"g": str(GID), "t": token, "cap": "x"}, {"g": "1", "t": token}, {"g": str(GID), "t": server.sign(ADMIN, 60, "session")}):
                    async with s.post(self.base + "/api/verify", json=bad) as r:
                        self.assertIn(r.status, (400, 410))
                done.assert_not_awaited()
                async with s.post(self.base + "/api/verify", json={"g": str(GID), "t": token, "cap": await self.token(s)}) as r:
                    self.assertEqual((await r.json())["result"], "ok")
                self.assertEqual(done.call_args.args[1:], (GID, ADMIN))
                async with s.post(self.base + "/api/verify", json={"g": str(GID), "t": token, "cap": await self.token(s)}) as r:
                    self.assertEqual(r.status, 410)     # the link works once


if __name__ == "__main__":
    unittest.main()
