"""Staff applications: config validation, eligibility, submit → review → accept/decline, panel, dashboard API. Offline."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.cogs import staff_applications as sa  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.dashboard import server  # noqa: E402
from config import Config  # noqa: E402

GID = 1019691417678921748
PANEL_CH, REVIEW_CH = 700000000000000801, 700000000000000802
STAFF_ROLE, HIGH_ROLE, PING_ROLE = 700000000000000811, 700000000000000812, 700000000000000813
ADMIN, USER = 222, 333


class FakeRole:
    def __init__(self, rid: int, name: str, position: int) -> None:
        self.id, self.name, self.position, self.managed = rid, name, position, False
        self.mention = f"<@&{rid}>"

    def is_default(self) -> bool:
        return False

    def __lt__(self, other: "FakeRole") -> bool:
        return self.position < other.position

    def __ge__(self, other: "FakeRole") -> bool:
        return self.position >= other.position


class FakeMessage:
    def __init__(self, mid: int, channel: "FakeText", **kw) -> None:
        self.id, self.channel, self.kw, self.edits = mid, channel, kw, []
        self.deleted = False

    async def edit(self, **kw):
        self.edits.append(kw)

    async def delete(self):
        self.deleted = True
        self.channel.messages.pop(self.id, None)


class FakeText:
    def __init__(self, cid: int, name: str) -> None:
        self.id, self.name, self.messages = cid, name, {}
        self.sent: list[FakeMessage] = []

    def permissions_for(self, _m):
        return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)

    async def send(self, **kw):
        msg = FakeMessage(self.id + 1000 + len(self.sent), self, **kw)
        self.sent.append(msg)
        self.messages[msg.id] = msg
        return msg

    async def fetch_message(self, mid):
        if mid not in self.messages:
            raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "nf")
        return self.messages[mid]


class FakeMember:
    def __init__(self, uid: int, guild, *, days: int = 30, roles=None, admin=False) -> None:
        self.id, self.guild = uid, guild
        self.joined_at = datetime.now(timezone.utc) - timedelta(days=days)
        self.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        self.roles = list(roles or [])
        self.display_name = f"user{uid}"
        self.display_avatar = SimpleNamespace(url="https://cdn.discordapp.com/a.png")
        self.guild_permissions = SimpleNamespace(administrator=admin, manage_guild=admin)
        self.dms: list[str] = []
        self.mention = f"<@{uid}>"

    def __str__(self) -> str:
        return f"user{self.id}"

    async def add_roles(self, *roles, reason=None):
        self.roles.extend(roles)

    async def send(self, text):
        self.dms.append(text)


def make_guild():
    channels = {PANEL_CH: FakeText(PANEL_CH, "staff-jelentkezés"), REVIEW_CH: FakeText(REVIEW_CH, "staff-chat")}
    roles = {STAFF_ROLE: FakeRole(STAFF_ROLE, "Staff Team", 5), HIGH_ROLE: FakeRole(HIGH_ROLE, "Tulajdonos", 50),
             PING_ROLE: FakeRole(PING_ROLE, "Staff ping", 3)}
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.name, guild.owner_id, guild.icon = GID, "Blackhu Birodalma", 0, None
    guild.channels = list(channels.values())
    guild.roles = list(roles.values())
    guild.get_channel = lambda i: channels.get(i)
    guild.get_role = lambda i: roles.get(i)
    guild.me = SimpleNamespace(top_role=FakeRole(1, "Vantiq", 10), guild_permissions=SimpleNamespace(manage_roles=True))
    members = {ADMIN: FakeMember(ADMIN, guild, admin=True), USER: FakeMember(USER, guild, days=30)}
    guild.get_member = lambda i: members.get(i)
    guild.fetch_member = AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason="nf"), "nf"))
    guild.default_role = object()
    guild.description, guild.afk_timeout, guild.afk_channel, guild.system_channel = None, 300, None, None
    guild.verification_level = discord.VerificationLevel.none
    guild.emojis, guild.categories, guild.voice_channels, guild.stage_channels = [], [], [], []
    guild.member_count = 151
    return guild, channels, roles, members


def interaction(guild, user):
    it = MagicMock()
    it.guild, it.user, it.guild_id = guild, user, guild.id
    it.response.send_message = AsyncMock()
    it.response.send_modal = AsyncMock()
    it.response.defer = AsyncMock()
    it.followup.send = AsyncMock()
    return it


class Pure(unittest.TestCase):
    def test_defaults_and_damaged_data(self):
        cfg = sa.parse_config(None, "hu")
        self.assertFalse(cfg["enabled"])
        self.assertEqual(len(cfg["questions"]), 5)
        self.assertTrue(all(len(q["label"]) <= sa.LABEL_MAX for q in sa.default_config("en")["questions"]))
        self.assertEqual(sa.parse_config("{nope", "hu")["min_days"], 0)
        cfg = sa.parse_config(json.dumps({"min_days": 9999, "accept_role_ids": ["811", "x", 812], "questions": []}), "hu")
        self.assertEqual(cfg["min_days"], 365)
        self.assertEqual(cfg["accept_role_ids"], [])  # too short to be Discord ids
        self.assertEqual(len(cfg["questions"]), 5)  # invalid list keeps the defaults

    def test_requirements_are_the_servers_own_text(self):
        self.assertEqual(sa.requirement_block(sa.default_config("en")), "")   # nothing is written for them
        cfg = {**sa.default_config("en"), "min_days": 7, "requirements": "Be nice\n\n• Be 16 or older"}
        self.assertEqual(sa.requirement_block(cfg), "\n\n**Requirements**\n• Be nice\n• Be 16 or older")
        self.assertEqual(sa.requirement_block({**cfg, "requirements_title": ""}), "\n\n• Be nice\n• Be 16 or older")
        old = sa.parse_config(json.dumps({"min_days": 7, "cooldown_days": 30}), "en")   # an older panel keeps its lines, now editable
        self.assertEqual(len(old["requirements"].splitlines()), 2)
        self.assertEqual(sa.parse_config(json.dumps({"min_days": 7, "requirements": ""}), "en")["requirements"], "")
        with self.assertRaises(sa.AppError):
            sa.clean_texts({**cfg, "requirements": "x" * 1001})

    def test_questions(self):
        ok = sa.clean_questions([{"label": "  Hány   éves vagy? ", "placeholder": "", "long": True}])
        self.assertEqual(ok, [{"label": "Hány éves vagy?", "placeholder": "", "long": True, "required": True}])
        for bad in ([], [{"label": ""}], [{"label": "x" * 46}], [{"label": "a"}] * 6, [{"label": "a", "placeholder": "p" * 101}]):
            with self.assertRaises(sa.AppError):
                sa.clean_questions(bad)

    def test_texts(self):
        body = {**sa.default_config("hu"), "min_days": 3}
        self.assertEqual(sa.clean_texts(body)["min_days"], 3)
        for key, value in (("color", "red"), ("min_days", 400), ("title", " "), ("enabled", "yes"), ("button_label", "x" * 81)):
            with self.assertRaises(sa.AppError, msg=key):
                sa.clean_texts({**body, key: value})

    def test_dm(self):
        self.assertEqual(sa.render_dm("{user} @ {server}: {reason}", user="Bence", server="B", reason=None, lang="hu"),
                         "Bence @ B: nincs megadva")


class Flow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for name, fake in (("TextChannel", FakeText), ("Member", FakeMember)):
            patcher = patch.object(discord, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "s.db")
        await self.db.connect()
        await self.db.update_guild_settings(GID, language="hu")
        self.guild, self.channels, self.roles, self.members = make_guild()
        bot = MagicMock()
        bot.db = self.db
        bot.get_user = lambda i: None
        self.cog = sa.StaffApplicationsCog(bot)
        cfg = await self.cog.config(GID)
        cfg.update(enabled=True, panel_channel_id=PANEL_CH, review_channel_id=REVIEW_CH, ping_role_id=PING_ROLE,
                   accept_role_ids=[STAFF_ROLE], min_days=7, cooldown_days=30)
        await self.cog.save_config(GID, cfg)

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def test_apply_review_accept(self):
        user = self.members[USER]
        it = interaction(self.guild, user)
        await self.cog.start_application(it)
        modal = it.response.send_modal.await_args.args[0]
        self.assertEqual(len(modal.inputs), 5)
        await self.cog.submit(interaction(self.guild, user), [{"q": "Hány éves vagy?", "a": "16"}])
        apps = await self.db.list_staff_applications(GID)
        self.assertEqual((len(apps), apps[0]["status"]), (1, "pending"))
        review = self.channels[REVIEW_CH].sent[0]
        self.assertEqual(review.kw["content"], f"<@&{PING_ROLE}>")
        self.assertEqual([c.custom_id for c in review.kw["view"].children],
                         [f"vantiq:staffapp:{a}:{apps[0]['id']}" for a in ("accept", "reject", "up", "down", "interview")])
        # a second application while one is pending is refused, no modal
        it2 = interaction(self.guild, user)
        await self.cog.start_application(it2)
        it2.response.send_modal.assert_not_awaited()
        self.assertIn("elbírálás alatt", it2.response.send_message.await_args.args[0])
        # a member without permission cannot press the review buttons
        it3 = interaction(self.guild, user)
        await self.cog.review_click(it3, "accept", apps[0]["id"])
        self.assertIn("staff", it3.response.send_message.await_args.args[0])
        result = await self.cog.decide(self.guild, apps[0]["id"], accept=True, reason=None, moderator_id=ADMIN)
        self.assertEqual(result["status"], "accepted")
        self.assertIn("roles", result["notes"])
        self.assertIn(self.roles[STAFF_ROLE], user.roles)
        self.assertIn("Gratulálunk", user.dms[0])
        self.assertIsNone(review.edits[-1]["view"])  # buttons removed after the decision
        again = await self.cog.decide(self.guild, apps[0]["id"], accept=False, reason="x", moderator_id=ADMIN)
        self.assertEqual(again["error"], "already")
        it4 = interaction(self.guild, user)
        await self.cog.start_application(it4)
        self.assertIn("Már tagja vagy", it4.response.send_message.await_args.args[0])

    async def test_requirements_decline_and_cooldown(self):
        newbie = FakeMember(444, self.guild, days=2)
        it = interaction(self.guild, newbie)
        await self.cog.start_application(it)
        self.assertIn("7 napja", it.response.send_message.await_args.args[0])
        user = self.members[USER]
        await self.cog.submit(interaction(self.guild, user), [{"q": "Miért?", "a": "mert"}])
        app = (await self.db.list_staff_applications(GID))[0]
        result = await self.cog.decide(self.guild, app["id"], accept=False, reason="Túl kevés aktivitás", moderator_id=ADMIN)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("Túl kevés aktivitás", user.dms[-1])
        self.assertNotIn(self.roles[STAFF_ROLE], user.roles)
        it2 = interaction(self.guild, user)
        await self.cog.start_application(it2)
        self.assertIn("30 napig", it2.response.send_message.await_args.args[0])
        await self.db.update_staff_application(GID, app["id"], decided_at=int(time.time()) - 31 * 86400)
        it3 = interaction(self.guild, user)
        await self.cog.start_application(it3)
        it3.response.send_modal.assert_awaited_once()

    async def test_closed_and_role_above_bot(self):
        await self.cog.set_enabled(self.guild, False)
        it = interaction(self.guild, self.members[USER])
        await self.cog.start_application(it)
        self.assertIn("zárva", it.response.send_message.await_args.args[0])
        await self.cog.set_enabled(self.guild, True)
        cfg = await self.cog.config(GID)
        cfg["accept_role_ids"] = [STAFF_ROLE, HIGH_ROLE]
        await self.cog.save_config(GID, cfg)
        self.assertTrue(any("Tulajdonos" in p for p in self.cog.problems(self.guild, cfg)))
        await self.cog.submit(interaction(self.guild, self.members[USER]), [{"q": "a", "a": "b"}])
        app = (await self.db.list_staff_applications(GID))[0]
        result = await self.cog.decide(self.guild, app["id"], accept=True, reason=None, moderator_id=ADMIN)
        self.assertIn("role_high", result["notes"])
        self.assertIn(self.roles[STAFF_ROLE], self.members[USER].roles)
        self.assertNotIn(self.roles[HIGH_ROLE], self.members[USER].roles)

    async def test_panel_publish_update_toggle(self):
        self.assertEqual(await self.cog.publish_panel(self.guild), "A panel kiküldve.")
        panel = self.channels[PANEL_CH].sent[0]
        self.assertFalse(panel.kw["view"].children[0].item.disabled)
        self.assertEqual(await self.cog.publish_panel(self.guild), "A panel frissítve.")
        self.assertEqual(len(self.channels[PANEL_CH].sent), 1)
        await self.cog.set_enabled(self.guild, False)
        self.assertTrue(panel.edits[-1]["view"].children[0].item.disabled)
        self.assertIn("zárva", panel.edits[-1]["embed"].description)
        cfg = await self.cog.config(GID)
        cfg["panel_channel_id"] = REVIEW_CH  # moved: new message, old one deleted
        await self.cog.save_config(GID, cfg)
        await self.cog.publish_panel(self.guild)
        self.assertTrue(panel.deleted)
        self.assertEqual(len(self.channels[REVIEW_CH].sent), 1)


class Positions(Flow):
    async def test_buttons_select_and_position(self):
        cfg = await self.cog.config(GID)
        cfg["positions"] = sa.clean_positions([{"label": "Moderátor", "emoji": "🛡️", "description": "Chat rendben tartása"},
                                               {"label": "Eseményszervező", "emoji": "", "description": ""}])
        await self.cog.save_config(GID, cfg)
        view = sa.panel_view(await self.cog.config(GID), "hu")
        self.assertEqual([c.custom_id for c in view.children], ["vantiq:staffapp:apply:0", "vantiq:staffapp:apply:1"])
        cfg["panel_style"] = "select"
        await self.cog.save_config(GID, cfg)
        view = sa.panel_view(await self.cog.config(GID), "hu")
        select = view.children[0].item
        self.assertEqual([o.label for o in select.options], ["Moderátor", "Eseményszervező"])
        self.assertEqual(select.custom_id, sa.SELECT_ID)
        cfg["positions"] = []
        await self.cog.save_config(GID, cfg)
        single = sa.panel_view(await self.cog.config(GID), "hu").children[0].item
        self.assertEqual(single.options[0].value, str(sa.SINGLE))
        cfg["positions"] = [{"label": "Moderátor", "emoji": "", "description": ""}]
        await self.cog.save_config(GID, cfg)
        it = interaction(self.guild, self.members[USER])
        await self.cog.start_application(it, 0)
        modal = it.response.send_modal.await_args.args[0]
        self.assertEqual((modal.title, modal.position), ("Jelentkezés: Moderátor", "Moderátor"))
        it2 = interaction(self.guild, self.members[USER])
        await self.cog.start_application(it2, 5)  # an old panel with a removed position
        self.assertIn("már nem létezik", it2.response.send_message.await_args.args[0])
        await self.cog.submit(interaction(self.guild, self.members[USER]), [{"q": "a", "a": "b"}], "Moderátor")
        app = (await self.db.list_staff_applications(GID))[0]
        self.assertEqual(app["position"], "Moderátor")
        embed = self.channels[REVIEW_CH].sent[0].kw["embed"]
        self.assertEqual((embed.fields[0].name, embed.fields[0].value), ("Pozíció", "Moderátor"))
        self.assertEqual(self.cog.describe(self.guild, app)["position"], "Moderátor")

    async def test_old_panel_button_still_matches(self):
        import re as _re
        self.assertTrue(_re.fullmatch(sa.APPLY_TEMPLATE, sa.APPLY_ID))
        self.assertTrue(_re.fullmatch(sa.APPLY_TEMPLATE, sa.APPLY_ID + ":3"))
        for bad in ([{"label": ""}], [{"label": "a"}, {"label": "A"}], [{"label": "a", "emoji": "nem emoji"}],
                    [{"label": f"p{i}"} for i in range(11)]):
            with self.assertRaises(sa.AppError):
                sa.clean_positions(bad)


class Dashboard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for name, fake in (("TextChannel", FakeText), ("Member", FakeMember)):
            patcher = patch.object(discord, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "d.db")
        await self.db.connect()
        self.guild, self.channels, self.roles, self.members = make_guild()
        bot = MagicMock()
        bot.db, bot.guilds, bot.latency, bot.user = self.db, [self.guild], 0.05, None
        bot.start_time = datetime.now(timezone.utc)
        bot.get_guild = lambda i: self.guild if i == GID else None
        bot.get_user = lambda i: None
        bot.fetch_user = AsyncMock(return_value=None)
        bot.tree.get_commands.return_value = []
        self.cog = sa.StaffApplicationsCog(bot)
        bot.get_cog = lambda name: self.cog if name == "Staff jelentkezés" else None
        self.patches = [patch.object(Config, "OWNER_ID", 111), patch.object(Config, "DASHBOARD_PORT", 18769),
                        patch.object(Config, "DASHBOARD_HOST", "127.0.0.1")]
        for p in self.patches:
            p.start()
        self.dash = server.Dashboard(bot)
        await self.dash.start()
        self.base = f"http://127.0.0.1:18769/api/guild/{GID}/staffapps"

    async def asyncTearDown(self):
        await self.dash.stop()
        for p in self.patches:
            p.stop()
        await self.db.close()
        self.tmp.cleanup()

    async def test_api(self):
        async with aiohttp.ClientSession(cookies={server.COOKIE: server.sign(ADMIN, 60, "session")},
                                         headers={"X-Vantiq": "1"}) as s:
            async with s.get(self.base) as r:
                data = await r.json()
                self.assertFalse(data["config"]["enabled"])
                self.assertEqual(data["counts"], {"pending": 0, "accepted": 0, "rejected": 0})
                self.assertTrue(data["problems"])
            body = {**data["config"], "panel_channel_id": str(PANEL_CH), "review_channel_id": str(REVIEW_CH),
                    "accept_role_ids": [str(STAFF_ROLE)], "enabled": True}
            async with s.post(f"{self.base}/config", json={**body, "questions": [{"label": "a"}] * 6}) as r:
                self.assertEqual(r.status, 400)
                self.assertIn("5 kérdés", (await r.json())["error"])
            async with s.post(f"{self.base}/config", json={**body, "review_channel_id": "700000000000000999"}) as r:
                self.assertEqual(r.status, 400)
            async with s.post(f"{self.base}/config", json=body) as r:
                data = await r.json()
                self.assertTrue(data["ok"])
                self.assertEqual(data["config"]["accept_role_ids"], [str(STAFF_ROLE)])
                self.assertEqual(data["problems"], [])
            async with s.post(f"{self.base}/publish", json={}) as r:
                data = await r.json()
                self.assertTrue(data["panel"]["published"])
            await self.cog.submit(interaction(self.guild, self.members[USER]), [{"q": "Miért?", "a": "mert"}])
            async with s.get(self.base) as r:
                data = await r.json()
                self.assertEqual(data["items"][0]["answers"], [{"q": "Miért?", "a": "mert"}])
                app_id = data["items"][0]["id"]
            async with s.post(f"{self.base}/{app_id}/decide", json={"decision": "reject", "reason": "nem most"}) as r:
                data = await r.json()
                self.assertEqual(data["status"], "rejected")
                self.assertEqual(data["counts"]["rejected"], 1)
            async with s.post(f"{self.base}/{app_id}/decide", json={"decision": "accept"}) as r:
                self.assertEqual(r.status, 409)
            row = await self.db.get_staff_application(GID, app_id)
            self.assertEqual((row["decided_by"], row["reason"]), (ADMIN, "nem most"))
            async with s.post(f"{self.base}/toggle", json={"enabled": False}) as r:
                self.assertFalse((await r.json())["config"]["enabled"])
            async with s.delete(f"{self.base}/{app_id}") as r:
                self.assertEqual((await r.json())["counts"]["rejected"], 0)
        async with aiohttp.ClientSession(cookies={server.COOKIE: server.sign(USER, 60, "session")},
                                         headers={"X-Vantiq": "1"}) as s:
            async with s.get(self.base) as r:
                self.assertEqual(r.status, 403)  # a normal member cannot read applications


if __name__ == "__main__":
    unittest.main()
