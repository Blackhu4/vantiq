"""
A role panel from end to end on a custom instance (Meowcord / Spacebar), with the real discord.py HTTP and Interaction objects
against a fake Spacebar-like REST server:

- the panel message: POST /channels/{id}/messages without embed.flags (Meowcord would answer 400)
- the button: callback answer 204 with an empty body (Spacebar), ephemeral flag, delete_after -> 10015 fallback
- role add / remove: PUT / DELETE /guilds/{g}/members/{m}/roles/{r}
- restart: a new CommunityBot with the same database, and the button still works
- an interaction without message/components (Spacebar) -> the listener of the cog
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import aiohttp
import discord
import discord.http
from aiohttp import web

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

if os.environ.get("BOT_PLATFORM", "discord") == "discord":
    raise unittest.SkipTest("run with BOT_PLATFORM=dawgcord: main.py chooses its patches on import")

import main  # noqa: E402  (applies the compatibility patches on custom instances)
from bot.core.bot import CommunityBot  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.services import role_panels as rp  # noqa: E402
from bot.views import role_views  # noqa: E402
from config import Config  # noqa: E402

PORT = 18767
GID, CH, APP = "930000000000000001", "930000000000000002", "930000000000000003"
BOT_UID, USER_UID = "930000000000000004", "930000000000000005"
ROLE_BOT, ROLE_GAMER, ROLE_MEMBER = "930000000000000006", "930000000000000007", "930000000000000008"
TS = "2026-10-19T10:00:00.000000+00:00"


def user(uid: str, name: str, bot: bool = False) -> dict:
    return {"id": uid, "username": name, "discriminator": "0", "avatar": None, "global_name": name, "bot": bot}


def member(uid: str, name: str, roles: list[str], bot: bool = False) -> dict:
    return {"user": user(uid, name, bot), "roles": roles, "joined_at": TS, "deaf": False, "mute": False,
            "nick": None, "flags": 0}


GUILD = {
    "id": GID, "name": "Dawg", "owner_id": "930000000000000099", "icon": None, "features": [],
    "roles": [
        {"id": GID, "name": "@everyone", "position": 0, "permissions": "1024", "color": 0, "hoist": False,
         "managed": False, "mentionable": False, "flags": 0},
        {"id": ROLE_MEMBER, "name": "Member", "position": 1, "permissions": "0", "color": 0, "hoist": False,
         "managed": False, "mentionable": False, "flags": 0},
        {"id": ROLE_GAMER, "name": "Gamer", "position": 2, "permissions": "0", "color": 0, "hoist": False,
         "managed": False, "mentionable": False, "flags": 0},
        {"id": ROLE_BOT, "name": "Vantiq", "position": 5, "permissions": str(discord.Permissions(
            manage_roles=True, view_channel=True, send_messages=True, embed_links=True,
            read_message_history=True, attach_files=True).value), "color": 0, "hoist": False,
         "managed": True, "mentionable": False, "flags": 0, "tags": {"bot_id": BOT_UID}},
    ],
    "channels": [{"id": CH, "type": 0, "name": "roles", "position": 0, "permission_overwrites": [],
                  "guild_id": GID}],
    "members": [member(BOT_UID, "Vantiq", [ROLE_BOT], bot=True), member(USER_UID, "Tag", [ROLE_MEMBER])],
    "emojis": [], "stickers": [], "member_count": 2, "verification_level": 0, "default_message_notifications": 0,
    "explicit_content_filter": 0, "mfa_level": 0, "premium_tier": 0, "system_channel_flags": 0,
    "preferred_locale": "hu", "nsfw_level": 0, "afk_timeout": 300,
}

MEOWCORD_400 = {"code": 50035, "message": "Invalid Form Body",
                "errors": {"embeds": {"0": {"_errors": [{"code": "BASE_TYPE_INVALID",
                                                          "message": "must NOT have additional properties"}]}}}}


def jresp(data: dict, status: int = 200) -> web.Response:
    # exact "application/json" (no charset): discord.py only decodes JSON for that content type
    return web.Response(body=json.dumps(data).encode(), status=status, content_type="application/json")


class FakeSpacebar:
    def __init__(self) -> None:
        self.messages: dict[str, dict] = {}
        self.role_calls: list[tuple[str, str, str]] = []
        self.callbacks: list[dict] = []
        self.webhook_calls: list[tuple[str, str]] = []
        self._next = 940000000000000000
        app = web.Application()
        r = app.router
        r.add_post("/api/v10/channels/{cid}/messages", self.create_message)
        r.add_patch("/api/v10/channels/{cid}/messages/{mid}", self.edit_message)
        r.add_put("/api/v10/guilds/{gid}/members/{uid}/roles/{rid}", self.role)
        r.add_delete("/api/v10/guilds/{gid}/members/{uid}/roles/{rid}", self.role)
        r.add_post("/api/v10/interactions/{iid}/{token}/callback", self.callback)
        r.add_route("*", "/api/v10/webhooks/{app}/{token}/messages/{mid}", self.webhook)
        self.app = app

    async def _payload(self, request: web.Request) -> dict:
        if request.content_type.startswith("multipart/"):
            reader = await request.multipart()
            data: dict = {}
            async for part in reader:
                if part.name == "payload_json":
                    data = json.loads(await part.text())
            return data
        return await request.json()

    def _message(self, cid: str, mid: str, payload: dict) -> dict:
        return {"id": mid, "channel_id": cid, "guild_id": GID, "content": payload.get("content") or "",
                "embeds": payload.get("embeds", []), "components": payload.get("components", []),
                "author": user(BOT_UID, "Vantiq", True), "attachments": [], "timestamp": TS,
                "edited_timestamp": None, "type": 0, "flags": 0, "mentions": [], "mention_roles": [],
                "pinned": False, "mention_everyone": False, "tts": False}

    async def create_message(self, request: web.Request) -> web.Response:
        payload = await self._payload(request)
        if any("flags" in e for e in payload.get("embeds", [])):
            return jresp(MEOWCORD_400, status=400)
        self._next += 1
        msg = self._message(request.match_info["cid"], str(self._next), payload)
        self.messages[msg["id"]] = msg
        return jresp(msg)

    async def edit_message(self, request: web.Request) -> web.Response:
        mid = request.match_info["mid"]
        if mid not in self.messages:
            return jresp({"code": 10008, "message": "Unknown Message"}, status=404)
        payload = await self._payload(request)
        msg = self._message(request.match_info["cid"], mid, payload)
        self.messages[mid] = msg
        return jresp(msg)

    async def role(self, request: web.Request) -> web.Response:
        self.role_calls.append((request.method, request.match_info["uid"], request.match_info["rid"]))
        return web.Response(status=204)

    async def callback(self, request: web.Request) -> web.Response:
        self.callbacks.append(await request.json())
        return web.Response(status=204)  # Spacebar: no callback JSON body

    async def webhook(self, request: web.Request) -> web.Response:
        self.webhook_calls.append((request.method, request.match_info["mid"]))
        return jresp({"code": 10015, "message": "Unknown Webhook"}, status=404)


def ensure_compat_patches() -> None:
    """main.py only patches at import time when .env selects a custom instance."""
    if getattr(discord.http.HTTPClient.request, "__name__", "") != "http_request":
        main._patch_http()
    if getattr(discord.Interaction.__init__, "__name__", "") != "patched_init":
        main._patch_interaction_tracking()


class MeowcordRolePanel(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.patches = [
            patch.object(Config, "BOT_PLATFORM", "dawgcord"),
            patch.object(Config, "DISCORD_API_BASE", f"http://127.0.0.1:{PORT}/api/v10"),
            patch.object(discord.http.Route, "BASE", f"http://127.0.0.1:{PORT}/api/v10"),
            patch.object(role_views, "CUSTOM_INSTANCE_DELETE_AFTER", 0.05),
        ]
        for p in self.patches:
            p.start()
        ensure_compat_patches()
        self.fake = FakeSpacebar()
        self.runner = web.AppRunner(self.fake.app)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", PORT).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "bot.db"
        self.bots: list[CommunityBot] = []
        rp._member_locks.clear()

    async def asyncTearDown(self) -> None:
        await asyncio.sleep(0.2)  # let pending delete_after tasks finish before the sessions close
        for bot in self.bots:
            session = bot.http._HTTPClient__session  # type: ignore[attr-defined]
            await session.close()
            await bot.db.close()
        await self.runner.cleanup()
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    async def start_bot(self) -> tuple[CommunityBot, discord.Guild]:
        """A "process start": fresh bot, DB reopened, persistent views registered, guild cached."""
        bot = CommunityBot()
        bot.db = Database(self.db_path)
        await bot.db.connect()
        bot.http._HTTPClient__session = aiohttp.ClientSession()  # type: ignore[attr-defined]
        bot.http.token = "test-token"
        bot.http._global_over = asyncio.Event()
        bot.http._global_over.set()
        state = bot._connection
        state.user = discord.ClientUser(state=state, data=user(BOT_UID, "Vantiq", True))  # type: ignore[arg-type]
        guild = state._add_guild_from_data(json.loads(json.dumps(GUILD)))  # type: ignore[arg-type]
        await bot.register_persistent_views()
        self.bots.append(bot)
        return bot, guild

    def interaction(self, bot: CommunityBot, custom_id: str, roles: list[str], message: dict | None,
                    iid: int) -> discord.Interaction:
        data = {"id": str(iid), "application_id": APP, "type": 3, "token": f"tok{iid}", "version": 1,
                "guild_id": GID, "channel_id": CH, "channel": {"id": CH, "type": 0, "name": "c"}, "member": {**member(USER_UID, "Tag", roles), "permissions": "0"},
                "data": {"custom_id": custom_id, "component_type": 2}, "locale": "hu", "guild_locale": "hu",
                "attachment_size_limit": 10 * 1024 * 1024, "entitlements": []}
        if message is not None:
            data["message"] = message
        return discord.Interaction(data=data, state=bot._connection)  # type: ignore[arg-type]

    async def click(self, bot: CommunityBot, interaction: discord.Interaction) -> None:
        custom_id = interaction.data["custom_id"]  # type: ignore[index]
        bot._connection._view_store.dispatch_view(2, custom_id, interaction)
        tasks = [t for t in asyncio.all_tasks() if t.get_name().startswith("discord-ui-dynamic-item")]
        self.assertEqual(len(tasks), 1, "exactly one handler must pick up the click")
        await asyncio.gather(*tasks)

    async def test_panel_click_add_remove_and_restart(self) -> None:
        bot, guild = await self.start_bot()
        gamer = guild.get_role(int(ROLE_GAMER))
        self.assertTrue(rp.check_role_assignable(guild, gamer).ok)
        body = {"name": "p", "channel_id": CH, "title": "🎭 Válassz rangot", "description": "Kattints!",
                "color": "#5865F2", "footer": "Vantiq",
                "buttons": [{"role_id": ROLE_GAMER, "label": "Gamer", "emoji": "🎮", "style": "primary"}]}
        check = rp.validate_panel(guild, body, executor=guild.get_member(int(BOT_UID)))  # bot is "owner-like" here
        self.assertTrue(check.ok, check.errors)
        pid = await bot.db.create_role_panel(guild.id, 1, check.draft.as_row(), check.draft.button_rows())

        # 1) panel message through the Meowcord REST rules (no embed.flags)
        message = await rp.publish_panel(bot, guild, pid)
        stored = self.fake.messages[str(message.id)]
        self.assertNotIn("flags", stored["embeds"][0])
        custom_id = stored["components"][0]["components"][0]["custom_id"]
        self.assertRegex(custom_id, rf"^vantiq:rolepanel:{pid}:\d+$")

        # 2) button interaction -> role add (PUT), ephemeral reply, Spacebar 204 callback handled
        await self.click(bot, self.interaction(bot, custom_id, [ROLE_MEMBER], stored, 1))
        self.assertEqual(self.fake.role_calls, [("PUT", USER_UID, ROLE_GAMER)])
        cb = self.fake.callbacks[-1]
        self.assertEqual(cb["type"], 4)
        self.assertEqual(cb["data"]["content"], "✅ Megkaptad a(z) **Gamer** rangot.")
        self.assertEqual(cb["data"]["flags"] & 64, 64)
        await asyncio.sleep(0.2)  # delete_after: webhook 10015 -> handled by the channel fallback, no crash
        self.assertIn(("DELETE", "@original"), self.fake.webhook_calls)

        # 3) second click with the role -> remove (DELETE)
        await self.click(bot, self.interaction(bot, custom_id, [ROLE_MEMBER, ROLE_GAMER], stored, 2))
        self.assertEqual(self.fake.role_calls[-1], ("DELETE", USER_UID, ROLE_GAMER))
        self.assertEqual(self.fake.callbacks[-1]["data"]["content"], "➖ **Gamer** was removed.")

        # 4) restart: brand-new bot instance, same DB -> the old message's button still works
        bot2, _guild2 = await self.start_bot()
        await self.click(bot2, self.interaction(bot2, custom_id, [ROLE_MEMBER], stored, 3))
        self.assertEqual(self.fake.role_calls[-1], ("PUT", USER_UID, ROLE_GAMER))

        # 5) Spacebar sends the interaction without message/components -> listener fallback
        from bot.cogs.reaction_roles import ReactionRolesCog
        cog = ReactionRolesCog(bot2)
        inter = self.interaction(bot2, custom_id, [ROLE_MEMBER, ROLE_GAMER], None, 4)
        bot2._connection._view_store.dispatch_view(2, custom_id, inter)  # library: no message -> nothing
        await asyncio.sleep(0)
        await cog.on_interaction(inter)
        self.assertEqual(self.fake.role_calls[-1], ("DELETE", USER_UID, ROLE_GAMER))
        self.assertEqual(len(self.fake.role_calls), 4)

        # 6) edit in place keeps the same custom_id and still no embed.flags
        panel = await bot2.db.get_role_panel(pid)
        await rp.publish_panel(bot2, guild, pid)
        edited = self.fake.messages[str(panel["message_id"])]
        self.assertEqual(edited["components"][0]["components"][0]["custom_id"], custom_id)


if __name__ == "__main__":
    unittest.main()
