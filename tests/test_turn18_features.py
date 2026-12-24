"""1.6.0: the bot on a person's own account. Every such command runs here from raw Discord data, with no server behind it."""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import discord  # noqa: E402
from discord import app_commands  # noqa: E402

from bot.core import everywhere  # noqa: E402
from bot.core.bot import SERVER_COMMAND, CommunityBot  # noqa: E402
from bot.core.command_layout import restricted  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.services import webdata  # noqa: E402

APP, ME, YOU, FOREIGN, HOME = 77, 1001, 1002, 5555, 6666


def person(uid, name):
    return {"id": str(uid), "username": name, "global_name": name.title(), "avatar": None, "discriminator": "0", "bot": False}


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        logging.disable(logging.CRITICAL)
        self.bot = CommunityBot()
        self.bot.db = Database(Path(self.folder.name) / "t.db")
        await self.bot.db.connect()
        self.bot.session = MagicMock()
        self.bot.loop = asyncio.get_running_loop()
        self.bot.wait_until_ready = asyncio.Event().wait   # the timers of the modules sleep
        for file in sorted((ROOT / "bot/cogs").glob("*.py")):
            if not file.stem.startswith("__") and file.stem not in ("boost_notifier", "epic_games", "holidays"):
                await self.bot.load_extension(f"bot.cogs.{file.stem}")
        self.bot._connection.user = discord.ClientUser(state=self.bot._connection, data={**person(APP, "vantiq"), "bot": True})
        self.bot._connection.application_id = APP
        logging.disable(logging.NOTSET)
        self.sent = []

        async def request(_self, route, session, *, payload=None, multipart=None, files=None, **_more):
            if multipart:
                payload = json.loads(next(p["value"] for p in multipart if p["name"] == "payload_json"))
            self.sent.append((route.method, route.path, payload))
            message = {"id": "9", "channel_id": "8", "author": person(APP, "vantiq"), "content": "", "attachments": [], "embeds": [], "mentions": [], "mention_roles": [], "pinned": False,
                       "mention_everyone": False, "tts": False, "timestamp": "2026-01-01T00:00:00+00:00", "edited_timestamp": None, "type": 0, "components": []}
            if route.path.endswith("/callback"):
                return {"interaction": {"id": "1", "type": 2, "response_message_id": "9", "response_message_loading": False, "response_message_ephemeral": False}, "resource": {"type": 4, "message": message}}
            return message
        self.patches = [patch("discord.webhook.async_.AsyncWebhookAdapter.request", request), patch("bot.services.webdata.get_json", AsyncMock(side_effect=webdata.WebError("down"))),
                        patch("discord.Asset.read", AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=404, reason="x"), "no")))]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self):
        for p in self.patches:
            p.stop()
        logging.disable(logging.CRITICAL)
        self.bot.session = None
        await self.bot.close()
        logging.disable(logging.NOTSET)
        self.folder.cleanup()

    def raw(self, name, values=None, place="foreign", locale="en-US", owners=None):
        command = self.bot.tree.get_command(name.split()[0])
        for part in name.split()[1:]:
            command = command.get_command(part)
        kinds, resolved, options = {6: str(YOU), 11: "300"}, {"users": {str(YOU): person(YOU, "other")}, "members": {str(YOU): {"roles": [], "joined_at": "2024-01-01T00:00:00+00:00", "permissions": "0", "flags": 0, "deaf": False, "mute": False}},
            "attachments": {"300": {"id": "300", "filename": "a.png", "size": 10, "url": "https://cdn.discordapp.com/a.png", "proxy_url": "https://cdn.discordapp.com/a.png", "content_type": "image/png"}}}, []
        for p in command.parameters:
            if p.required or p.name in (values or {}):
                value = (values or {}).get(p.name)
                if value is None:
                    value = kinds.get(p.type.value) or (p.choices[0].value if p.choices else {3: "hello", 4: max(1, int(p.min_value or 1)), 10: 1.0, 5: True}[p.type.value])
                    if p.type.value == 3 and not p.choices:
                        value = (value * 10)[:max(5, p.min_value or 0)]
                options.append({"name": p.display_name, "type": p.type.value, "value": value})
        data = options
        parts = name.split()
        for i, part in enumerate(reversed(parts[1:])):
            data = [{"name": part, "type": 1 if i == 0 else 2, "options": data}]
        out = {"id": "1", "type": 2, "token": "tok", "version": 1, "application_id": str(APP), "locale": locale, "entitlements": [], "attachment_size_limit": 10485760, "app_permissions": "0",
               "data": {"id": "5", "name": parts[0], "type": 1, "options": data, "resolved": resolved}}
        if place == "dm":
            out.update(user=person(ME, "ann"), context=2, channel={"id": "8", "type": 1, "recipients": [person(YOU, "other")], "last_message_id": None}, channel_id="8")
        else:
            gid = FOREIGN if place == "foreign" else HOME
            out.update(guild_id=str(gid), guild={"id": str(gid), "locale": "de", "features": []}, context=0, channel_id="8", channel={"id": "8", "type": 0, "name": "chat", "position": 0, "nsfw": False, "permission_overwrites": [], "permissions": "0"},
                       member={"user": person(ME, "ann"), "roles": ["12"], "joined_at": "2024-01-01T00:00:00+00:00", "permissions": "2048", "flags": 0, "deaf": False, "mute": False, "avatar": None})
        out["authorizing_integration_owners"] = owners or {"1": str(ME)}
        return out

    async def run_command(self, name, values=None, **where):
        self.sent.clear()
        interaction = discord.Interaction(data=self.raw(name, values, **where), state=self.bot._connection)
        errors = []

        async def problem(_interaction, error):
            errors.append(error)
        self.bot.tree.on_error = problem
        with patch.object(self.bot.fake_permissions, "check", return_value=0):
            await self.bot.tree._call(interaction)
        return interaction, errors


class Everywhere(Base):
    async def test_every_command_answers_without_a_server(self):
        names = [c.qualified_name for c in self.bot.tree.walk_commands() if isinstance(c, app_commands.Command) and everywhere.works(c.qualified_name)]
        self.assertGreater(len(names), 100)
        silent = []
        for name in names:
            if name == "deletedata":   # waits for the answer to its question
                continue
            for place in ("foreign", "dm"):
                command, errors = await self.run_command(name, place=place)
                bad = [e for e in errors if not isinstance(getattr(e, "original", e), (webdata.WebError, app_commands.CommandOnCooldown))]
                if bad or not (self.sent or errors):
                    silent.append((name, place, [repr(getattr(e, "original", e)) for e in bad]))
        self.assertEqual(silent, [])

    async def test_nothing_that_manages_is_in_the_list(self):
        for command in self.bot.tree.walk_commands():
            if everywhere.works(command.qualified_name):
                self.assertFalse(restricted(command), command.qualified_name)
        for name in ("ban", "mod nick", "setup", "eco admin additem", "eco rob", "ticket panel", "play", "owner sync", "nameday setup", "rank", "welcome"):
            self.assertFalse(everywhere.works(name), name)

    async def test_server_commands_are_refused(self):
        _i, errors = await self.run_command("ban", locale="hu")
        self.assertEqual((errors, self.sent[0][2]["data"]["content"]), ([], SERVER_COMMAND["hu"]))
        await self.run_command("game leaderboard", place="dm")
        self.assertEqual(self.sent[0][2]["data"]["content"], SERVER_COMMAND["en"])

    async def test_language_of_the_person(self):
        for locale, word in (("hu", "Felhasználónév"), ("en-GB", "Username"), ("fr", "Username")):
            i, _e = await self.run_command("userinfo", locale=locale)
            self.assertIn(word, [f["name"] for f in self.sent[0][2]["data"]["embeds"][0]["fields"]])
            self.assertEqual((i.guild_id, i.guild, type(i.user)), (0, None, discord.User))

    async def test_a_real_server_is_left_alone(self):
        for owners in ({"0": str(HOME)}, {"0": str(HOME), "1": str(ME)}):
            i = discord.Interaction(data=self.raw("ping", place="home", owners=owners), state=self.bot._connection)
            self.assertEqual((i.guild_id, everywhere.viewer.get()), (HOME, None))
            self.assertIsInstance(i.user, discord.Member)

    async def test_coins_are_apart_from_servers(self):
        await self.run_command("eco daily")
        await self.run_command("eco daily", place="dm")   # the same wallet, so the second one has to wait
        self.assertGreater(await self.bot.db.wallet(0, ME), 0)
        self.assertEqual(await self.bot.db.wallet(FOREIGN, ME), 0)

    async def test_reminder_goes_to_the_dm(self):
        await self.run_command("remind", {"time": "1h", "message": "tea"}, locale="hu")
        row = await self.bot.db.fetch_one("SELECT * FROM reminders")
        self.assertEqual((row["guild_id"], row["channel_id"], row["language"]), (0, 0, "hu"))
        self.assertEqual(self.sent[0][2]["data"].get("flags"), 64)


class Registration(Base):
    async def test_global_list(self):
        rows = {c["name"]: c for c in self.bot.command_languages.everywhere()}
        self.assertLessEqual(len(rows), 100)
        self.assertEqual((rows["fun"]["integration_types"], rows["fun"]["contexts"]), ([1], [0, 1, 2]))
        self.assertEqual((rows["mydata"]["integration_types"], rows["mydata"]["contexts"]), ([0, 1], [1, 2]))
        self.assertEqual({o["name"] for o in rows["nameday"]["options"]}, {"today", "find"})
        self.assertNotIn("admin", {o["name"] for o in rows["eco"]["options"]})
        self.assertNotIn("ban", rows)
        self.assertEqual(rows["Quote"]["type"], 3)
        self.assertEqual(set(rows["userinfo"]["description_localizations"]), {"hu", "de", "ja"})

        def check(item):
            for text in (item.get("description"), *(item.get("description_localizations") or {}).values()):
                self.assertTrue(text is None or 0 < len(text) <= 100, item["name"])
            for o in item.get("options") or ():
                check(o)

        def size(item, path=""):
            texts = [item["name"], max([item.get("description") or "", *(item.get("description_localizations") or {}).values()], key=len)]
            return sum(map(len, texts)) + sum(len(c["name"]) + len(str(c["value"])) for c in item.get("choices") or ()) + sum(size(o) for o in item.get("options") or ())
        for row in rows.values():
            check(row)
            self.assertLessEqual(size(row), 8000, row["name"])

    async def test_switching_it_on(self):
        calls = []

        async def request(route, **more):
            calls.append((route.method, more.get("json")))
            return {"integration_types_config": {"0": {"oauth2_install_params": {"scopes": ["bot"], "permissions": "8"}}}}
        self.bot.http.request = request
        self.assertTrue(await self.bot.command_languages.allow_user_install())
        config = calls[1][1]["integration_types_config"]
        self.assertEqual(config["0"]["oauth2_install_params"]["permissions"], "8")   # the server part stays
        self.assertEqual(config["1"]["oauth2_install_params"]["scopes"], ["applications.commands"])
        self.bot.http.request = AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=400, reason="x"), "no"))
        with self.assertLogs("bot.commands", "WARNING"):
            self.assertFalse(await self.bot.command_languages.allow_user_install())
        plain = self.bot.command_languages.everywhere(False)
        self.assertTrue(all(c["integration_types"] == [0] and c["contexts"] == [1] for c in plain))


if __name__ == "__main__":
    unittest.main()
