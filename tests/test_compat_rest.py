"""
Regression tests for the Meowcord / Spacebar compatibility layer in main.py.
Covers the two failures seen in the /search pfp paging test (2026-10-10 09:39:38):
- plain REST channel.send with an embed -> 400 "In embeds.0: must NOT have additional properties"
  (discord.py >= 2.6 always sends embed.flags)
- MESSAGE_UPDATE with role objects in member.roles crashed the gateway worker
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import aiohttp
import discord
import discord.http
import discord.message
from aiohttp import web
from discord.webhook.async_ import handle_message_parameters

if os.environ.get("BOT_PLATFORM", "discord") == "discord":
    raise unittest.SkipTest("run with BOT_PLATFORM=dawgcord: main.py chooses its patches on import")

import main  # applies the compatibility patches
from config import Config

MEOWCORD_400 = {
    "code": 50035,
    "message": "Invalid Form Body",
    "errors": {"embeds": {"0": {"_errors": [{"code": "BASE_TYPE_INVALID",
                                             "message": "must NOT have additional properties"}]}}},
}


def meowcord(enabled: bool = True):
    # Patch both: BOT_PLATFORM from the real .env would otherwise decide the mode.
    return patch.multiple(Config, BOT_PLATFORM="dawgcord" if enabled else "discord",
                          DISCORD_API_BASE="https://api.dawgcord.lol/api/v10" if enabled else "")


class FakeMeowcordServer:
    """POST/PATCH /channels/{id}/messages[/{id}] with Meowcord's schema: embed.flags -> 400."""

    def __init__(self) -> None:
        self.received: list[dict] = []
        self.files: list[tuple[str, bytes]] = []
        self.content_types: list[str | None] = []
        app = web.Application()
        app.router.add_post("/api/v10/channels/{channel_id}/messages", self.handle)
        app.router.add_patch("/api/v10/channels/{channel_id}/messages/{message_id}", self.handle)
        app.router.add_put("/api/v10/guilds/{guild_id}/bans/{user_id}", self.handle_ban)
        app.router.add_put("/api/v10/applications/{application_id}/commands", self.handle_commands)
        app.router.add_put("/api/v10/applications/{application_id}/guilds/{guild_id}/commands", self.handle_commands)
        self.app = app

    async def handle_ban(self, request: web.Request) -> web.Response:
        # Meowcord validates the body against BanCreateSchema: no body -> "In : must be object"
        raw = await request.read()
        body = json.loads(raw) if raw else None
        self.received.append({"ban": body, "query": dict(request.query)})
        if not isinstance(body, dict):
            return self._json({"code": 50035, "message": "Invalid Form Body",
                               "errors": {"": {"_errors": [{"code": "type", "message": "must be object"}]}}}, status=400)
        return web.Response(status=204)

    async def handle_commands(self, request: web.Request) -> web.Response:
        payload = await request.json()
        self.received.append(payload)

        def valid(items):
            for option in items:
                if option.get("type") == 10:
                    if any(key in option and type(option[key]) is not int for key in ("min_value", "max_value")):
                        return False
                if not valid(option.get("options", [])):
                    return False
            return True

        if not valid(payload):
            return self._json({"code": 50035, "message": "min_value must be integer"}, status=400)
        return self._json(payload)

    async def handle(self, request: web.Request) -> web.Response:
        if request.content_type.startswith("multipart/"):
            payload = {}
            reader = await request.multipart()
            async for part in reader:
                if part.name == "payload_json":
                    payload = json.loads(await part.text())
                else:
                    self.files.append((part.filename, await part.read()))
                    self.content_types.append(part.headers.get("Content-Type"))
        else:
            payload = await request.json()
        self.received.append(payload)
        if request.method == "POST" and "content" in payload and payload["content"] is None:
            return self._json({"code": 50035, "message": "Invalid Form Body",
                               "errors": {"content": {"_errors": [{"code": "type", "message": "must be string"}]}}}, status=400)
        if any(isinstance(e, dict) and "flags" in e for e in payload.get("embeds") or []):
            return self._json(MEOWCORD_400, status=400)
        return self._json({"id": "1558200000000000001", "channel_id": request.match_info["channel_id"], **payload})

    @staticmethod
    def _json(data: dict, status: int = 200) -> web.Response:
        # exactly "application/json" (without a charset), as discord.py reads it
        return web.Response(body=json.dumps(data).encode(), status=status, content_type="application/json")

    async def start(self) -> str:
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        return f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/api/v10"

    async def close(self) -> None:
        await self.runner.cleanup()


class TestRestEmbedFlags(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = FakeMeowcordServer()
        base = await self.server.start()
        self.base_patch = patch.object(discord.http.Route, "BASE", base)
        self.base_patch.start()
        self.http = discord.http.HTTPClient(asyncio.get_running_loop())
        # The state that static_login sets (without calling /users/@me)
        self.http._HTTPClient__session = aiohttp.ClientSession()
        self.http._global_over = asyncio.Event()
        self.http._global_over.set()
        self.http.token = "test-token"

    async def asyncTearDown(self):
        await self.http._HTTPClient__session.close()
        self.base_patch.stop()
        await self.server.close()

    def embed(self) -> discord.Embed:
        embed = discord.Embed(title="📌 Pinterest PFP keresés", description="Találat **2 / 10**")
        embed.set_image(url="attachment://pinterest.jpg")
        self.assertIn("flags", embed.to_dict())  # discord.py always sends this
        return embed

    async def test_channel_send_with_attachment_and_embed(self):
        data = b"\xff\xd8\xff\xe0image-2"
        params = handle_message_parameters(embed=self.embed(),
                                           file=discord.File(io.BytesIO(data), filename="pinterest.jpg"))
        with meowcord(True):
            result = await self.http.send_message(1558105234943799729, params=params)
        payload = self.server.received[-1]
        self.assertNotIn("flags", payload["embeds"][0])
        self.assertNotIn("type", payload["embeds"][0])
        self.assertEqual(payload["embeds"][0]["image"]["url"], "attachment://pinterest.jpg")
        self.assertEqual(payload["attachments"], [{"id": 0, "filename": "pinterest.jpg"}])
        self.assertEqual(self.server.files, [("pinterest.jpg", data)])
        self.assertEqual(self.server.content_types, ["image/jpeg"])  # not octet-stream, so the client shows it as a picture
        self.assertEqual(result["id"], "1558200000000000001")

    async def test_json_send_and_edit(self):
        with meowcord(True):
            await self.http.send_message(1, params=handle_message_parameters(embed=self.embed()))
            await self.http.edit_message(1, 2, params=handle_message_parameters(embed=self.embed()))
        self.assertTrue(all("flags" not in p["embeds"][0] for p in self.server.received))

    async def test_without_fix_meowcord_rejects(self):
        # On the official Discord the payload stays untouched, so a Meowcord-like server answers 400
        with meowcord(False), self.assertLogs("bot.debug400", "ERROR"):
            with self.assertRaises(discord.HTTPException) as ctx:
                await self.http.send_message(1, params=handle_message_parameters(embed=self.embed()))
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(ctx.exception.code, 50035)

    async def test_embed_only_send_drops_null_content(self):
        # /warn add DM: discord.py sends "content": null for embed-only messages
        with meowcord(True):
            await self.http.send_message(1, params=handle_message_parameters(content=None, embed=self.embed()))
        self.assertNotIn("content", self.server.received[-1])

    async def test_ban_sends_json_body(self):
        with meowcord(True):
            await self.http.ban(2, 1, delete_message_seconds=3600, reason="test")
        self.assertEqual(self.server.received[-1]["ban"], {"delete_message_seconds": 3600})

    def test_embed_type_and_flags_are_removed_for_meowcord(self):
        payload = {"embeds": [{"type": "rich", "flags": 0, "title": "ok"}]}
        with meowcord(True):
            fixed = main._sanitize_rest_message_kwargs(
                discord.http.Route("POST", "/channels/{channel_id}/messages", channel_id=1),
                {"json": payload},
            )
        self.assertNotIn("type", fixed["json"]["embeds"][0])
        self.assertNotIn("flags", fixed["json"]["embeds"][0])
        self.assertEqual(payload["embeds"][0]["type"], "rich")  # input payload untouched

    def test_thread_null_normalization(self):
        original = {"id": "1", "thread": None, "content": "ok"}
        fixed = main._normalize_message_thread(original)
        self.assertNotIn("thread", fixed)
        self.assertIn("thread", original)  # input payload is not mutated
        self.assertEqual(fixed["content"], "ok")

    def test_resolved_channel_without_permissions_is_normalized_conservatively(self):
        original = {"id": "123", "name": "free-games", "type": 0}
        fixed = main._normalize_app_command_channel(original)
        self.assertEqual(fixed["permissions"], "0")
        self.assertNotIn("permissions", original)  # caller's interaction payload is untouched
        explicit = {**original, "permissions": "2048"}
        self.assertEqual(main._normalize_app_command_channel(explicit)["permissions"], "2048")

    def test_interaction_webhook_token_is_redacted_from_logs(self):
        url = "https://api.dawgcord.lol/api/v10/webhooks/123/secret-token?wait=true"
        redacted = main._redact_interaction_webhook_url(url)
        self.assertIn("/webhooks/123/[REDACTED]", redacted)
        self.assertNotIn("secret-token", redacted)

    def test_other_routes_untouched(self):
        route = discord.http.Route("POST", "/channels/{channel_id}/webhooks", channel_id=1)
        kwargs = {"json": {"embeds": [{"flags": 0}]}}
        with meowcord(True):
            self.assertIs(main._sanitize_rest_message_kwargs(route, kwargs), kwargs)


class TestMessageUpdateRoleObjects(unittest.TestCase):
    MEMBER = {
        "roles": [{"id": "1557835212476412147", "name": "@everyone"}, "1557835212476412999"],
        "joined_at": "2026-10-09T10:00:00.000Z",
        "nick": None,
    }

    def fake_message(self) -> SimpleNamespace:
        author = SimpleNamespace()
        author._update_from_message = lambda data: discord.Member._update_from_message(author, data)
        # The handler table of the real Message class, so exactly the MESSAGE_UPDATE path runs
        return SimpleNamespace(author=author, _HANDLERS=discord.message.Message._HANDLERS, _CACHED_SLOTS=[])

    def test_member_handler_is_patched(self):
        handler = dict(discord.message.Message._HANDLERS)["member"]
        self.assertIs(handler, discord.message.Message._handle_member)
        self.assertEqual(handler.__name__, "patched_handle_member")

    def test_message_update_with_role_objects(self):
        message = self.fake_message()
        discord.message.Message._update(message, {"member": self.MEMBER})  # earlier: TypeError, and the bot stopped
        self.assertEqual(list(message.author._roles), [1557835212476412147, 1557835212476412999])

    def test_role_ids_unchanged(self):
        message = self.fake_message()
        discord.message.Message._update(message, {"member": {**self.MEMBER, "roles": ["5", "3"]}})
        self.assertEqual(list(message.author._roles), [3, 5])


class TestFollowupReplacesThinkingMessage(unittest.IsolatedAsyncioTestCase):
    """When the followup webhook answers 10015, the "thinking" message of the defer must not stay (two answers)."""

    async def test_loading_original_deleted_after_fallback_post(self):
        http = SimpleNamespace(calls=[])

        async def request(route, **kwargs):
            http.calls.append((route.method, route.path, getattr(route, "url", "")))
            return {"id": "777"} if route.method == "POST" else None

        http.request = request
        ctx = main._InteractionContext(1, 555, http)
        ctx.original_message_id, ctx.original_loading = 111, True  # "clyde is thinking..."
        route = SimpleNamespace(method="POST", url="https://api.dawgcord.lol/api/v10/webhooks/1/tok")
        await main._interaction_webhook_fallback(route, ctx, {"payload": {"content": "anime pfp"}})

        self.assertEqual([(m, p) for m, p, _ in http.calls],
                         [("POST", "/channels/{channel_id}/messages"),
                          ("DELETE", "/channels/{channel_id}/messages/{message_id}")])
        self.assertTrue(http.calls[1][2].endswith("/messages/111"))
        self.assertEqual((ctx.original_message_id, ctx.original_loading), (777, False))

    async def test_normal_original_kept(self):
        http = SimpleNamespace(calls=[])

        async def request(route, **kwargs):
            http.calls.append(route.method)
            return {"id": "778"}

        http.request = request
        ctx = main._InteractionContext(1, 555, http)
        ctx.original_message_id = 111  # not loading: a real answer next to the followup
        route = SimpleNamespace(method="POST", url="https://api.dawgcord.lol/api/v10/webhooks/1/tok")
        await main._interaction_webhook_fallback(route, ctx, {"payload": {"content": "x"}})
        self.assertEqual(http.calls, ["POST"])


class TestBotPlatform(unittest.TestCase):
    def mode(self, platform: str, base: str) -> bool:
        with patch.object(Config, "BOT_PLATFORM", platform), patch.object(Config, "DISCORD_API_BASE", base):
            return Config.is_custom_instance()

    def test_modes(self):
        self.assertFalse(self.mode("discord", "https://api.dawgcord.lol/api/v10"))
        self.assertTrue(self.mode("custom", "https://api.dawgcord.lol/api/v10"))
        self.assertTrue(self.mode("meowcord", "https://api.dawgcord.lol/api/v10"))
        self.assertTrue(self.mode("auto", "https://api.dawgcord.lol/api/v10"))
        self.assertFalse(self.mode("auto", ""))
        self.assertFalse(self.mode("auto", "https://discord.com/api/v10"))

    def test_validate(self):
        with patch.object(Config, "BOT_TOKEN", "x"):
            with patch.object(Config, "BOT_PLATFORM", "custom"), patch.object(Config, "DISCORD_API_BASE", ""):
                self.assertRaises(ValueError, Config.validate)
            with patch.object(Config, "BOT_PLATFORM", "slack"):
                self.assertRaises(ValueError, Config.validate)
            with patch.object(Config, "BOT_PLATFORM", "discord"), patch.object(Config, "DISCORD_API_BASE", ""):
                Config.validate()


class TestNumberCommandBounds(unittest.IsolatedAsyncioTestCase):
    def payload(self):
        from bot.cogs.image_editing import ImageEditingCog
        from discord.ext import commands
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        return [ImageEditingCog.media.to_dict(bot.tree)]

    def speed(self, payload):
        return next(c for c in payload[0]["options"] if c["name"] == "speed")["options"][2]

    def test_custom_bounds_are_safe_without_changing_native_payload(self):
        payload = self.payload()
        self.assertEqual(self.speed(payload)["min_value"], .25)
        with meowcord(True):
            sanitized = main._prepare_command_payload(payload)
        self.assertNotIn("min_value", self.speed(sanitized))
        self.assertEqual(self.speed(sanitized)["max_value"], 4)
        self.assertIs(type(self.speed(sanitized)["max_value"]), int)
        self.assertEqual(self.speed(payload)["min_value"], .25)
        with meowcord(False):
            self.assertIs(main._prepare_command_payload(payload), payload)

    async def test_global_and_guild_upserts_use_compatibility_payload(self):
        from unittest.mock import AsyncMock
        for function, original, args in (
            (main._patched_global_upsert, "_orig_global_upsert", (object(), 123)),
            (main._patched_guild_upsert, "_orig_guild_upsert", (object(), 123, 456)),
        ):
            upsert = AsyncMock(return_value=[])
            with meowcord(True), patch.object(main, original, upsert):
                await function(*args, self.payload())
            sent = upsert.call_args.args[-1]
            self.assertNotIn("min_value", self.speed(sent))

    async def test_real_http_sync_accepts_nested_media_number_options(self):
        server = FakeMeowcordServer()
        base = await server.start()
        http = discord.http.HTTPClient(asyncio.get_running_loop())
        http._HTTPClient__session = aiohttp.ClientSession()
        http._global_over = asyncio.Event()
        http._global_over.set()
        http.token = "test-token"
        try:
            with patch.object(discord.http.Route, "BASE", base), meowcord(True):
                result = await main._patched_global_upsert(http, 123, self.payload())
                self.assertEqual(result[0]["name"], "media")
                self.assertEqual(len(result[0]["options"]), 25)
                await main._patched_guild_upsert(http, 123, 456, self.payload())
                self.assertEqual(len(server.received), 2)
            with patch.object(discord.http.Route, "BASE", base), meowcord(False):
                with self.assertLogs("bot.debug400", "ERROR"), self.assertRaises(discord.HTTPException):
                    await main._patched_global_upsert(http, 123, self.payload())
        finally:
            await http._HTTPClient__session.close()
            await server.close()


if __name__ == "__main__":
    unittest.main()
