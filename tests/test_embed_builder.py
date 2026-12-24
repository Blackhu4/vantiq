"""Embed builder: validation, limits, bot send / edit, webhook guild check, dashboard API. Offline."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.core.database import Database  # noqa: E402
from bot.dashboard import server  # noqa: E402
from bot.services import embed_builder as eb  # noqa: E402
from config import Config  # noqa: E402

GID, CHAN, OTHER_GID, ADMIN, BOT_ID = 1019691417678921748, 700000000000000501, 1019691417678921000, 222, 999
HOOK = "https://discord.com/api/webhooks/700000000000000777/" + "t" * 68


class Pure(unittest.TestCase):
    def test_build_ok(self):
        msg = eb.build_message({"content": "@everyone", "embeds": [{
            "title": "📜 Szabályzat", "description": "x", "color": 0x8B5CF6, "timestamp": "2026-01-01T00:00:00Z",
            "author": {"name": "Blackhu", "icon_url": "https://cdn.discordapp.com/a.png"}, "footer": {"text": "láb"},
            "image": {"url": "https://x.hu/a.png"}, "fields": [{"name": "1.", "value": "Tisztelet", "inline": True}]}],
            "buttons": [{"label": "Web", "url": "https://realblackhu.hu"}]})
        e = msg["embeds"][0]
        self.assertEqual((e.title, e.colour.value, e.fields[0].inline, e.image.url), ("📜 Szabályzat", 0x8B5CF6, True, "https://x.hu/a.png"))
        self.assertEqual(e.timestamp.year, 2026)
        self.assertEqual(eb.link_view(msg["buttons"]).children[0].url, "https://realblackhu.hu")

    def test_limits_and_bad_input(self):
        bad = [
            {}, {"content": "x" * 2001}, {"embeds": [{}]}, {"embeds": [{"title": "x" * 257}]},
            {"embeds": [{"title": "a"}] * 11}, {"embeds": [{"description": "x" * 4000}, {"description": "y" * 2500}]},
            {"embeds": [{"title": "a", "url": "javascript:alert(1)"}]}, {"embeds": [{"title": "a", "color": "red"}]},
            {"embeds": [{"title": "a", "fields": [{"name": "", "value": "v"}]}]},
            {"content": "x", "username": "Discord Bot"}, {"content": "x", "buttons": [{"label": "a", "url": "ftp://x"}]},
            {"content": "x", "buttons": [{"label": "a", "url": "https://x"}] * 6},
        ]
        for payload in bad:
            with self.assertRaises(eb.EmbedError, msg=str(payload)[:80]):
                eb.build_message(payload)

    def test_message_link_and_rate(self):
        self.assertEqual(eb.parse_message_link(f"https://discord.com/channels/{GID}/{CHAN}/700000000000000999", GID),
                         (CHAN, 700000000000000999))
        self.assertIsNone(eb.parse_message_link("", GID))
        for link in ("https://evil.com/channels/1/2/3", f"https://discord.com/channels/{OTHER_GID}/{CHAN}/700000000000000999"):
            with self.assertRaises(eb.EmbedError):
                eb.parse_message_link(link, GID)
        eb._sends.pop(42, None)
        for _ in range(eb.SEND_MAX):
            eb.check_rate(42)
        with self.assertRaises(eb.EmbedError):
            eb.check_rate(42)


class FakeText:
    def __init__(self, cid, name, ok=True):
        self.id, self.name, self.ok, self.sent, self.msgs = cid, name, ok, [], {}

    def permissions_for(self, _m):
        return SimpleNamespace(view_channel=True, send_messages=self.ok, embed_links=self.ok)

    async def send(self, **kw):
        msg = MagicMock()
        msg.id, msg.kw, msg.author = 700000000000000900 + len(self.sent), kw, SimpleNamespace(id=BOT_ID)
        msg.edit = AsyncMock()
        msg.content, msg.embeds, msg.components, msg.webhook_id = kw.get("content") or "", kw.get("embeds") or [], [], None
        self.sent.append(msg)
        self.msgs[msg.id] = msg
        return msg

    async def fetch_message(self, mid):
        if mid not in self.msgs:
            raise discord.NotFound(SimpleNamespace(status=404, reason="nf"), "nf")
        return self.msgs[mid]


def make_guild():
    chans = {CHAN: FakeText(CHAN, "szabályzat")}
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.name, guild.owner_id, guild.icon = GID, "Blackhu Birodalma", 0, None
    guild.get_channel = lambda i: chans.get(i)
    guild.channels, guild.roles = list(chans.values()), []
    guild.me = SimpleNamespace(id=BOT_ID, nick=None, guild_permissions=SimpleNamespace(manage_guild=True))
    admin = SimpleNamespace(id=ADMIN, guild_permissions=SimpleNamespace(manage_guild=True, mention_everyone=False),
                            display_name="Bence")
    guild.get_member = lambda i: admin if i == ADMIN else None
    return guild, chans


class BotSend(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        p = patch.object(discord, "TextChannel", FakeText)
        p.start()
        self.addCleanup(p.stop)
        self.guild, self.chans = make_guild()

    async def test_send_and_edit(self):
        msg = eb.build_message({"embeds": [{"title": "Szabályzat"}], "buttons": [{"label": "Web", "url": "https://x.hu"}]})
        url = await eb.send_with_bot(self.guild, CHAN, msg)
        sent = self.chans[CHAN].sent[0]
        self.assertTrue(url.endswith(f"/{GID}/{CHAN}/{sent.id}"))
        self.assertEqual(sent.kw["allowed_mentions"].everyone, False)
        self.assertEqual(sent.kw["embeds"][0].title, "Szabályzat")
        msg2 = eb.build_message({"embeds": [{"title": "Új szabályzat"}]})
        await eb.send_with_bot(self.guild, None, msg2, edit_link=url)
        sent.edit.assert_awaited_once()
        self.assertEqual(sent.edit.await_args.kwargs["embeds"][0].title, "Új szabályzat")
        sent.author = SimpleNamespace(id=123)  # someone else's message
        with self.assertRaises(eb.EmbedError):
            await eb.send_with_bot(self.guild, None, msg2, edit_link=url)
        self.chans[CHAN].ok = False
        with self.assertRaises(eb.EmbedError):
            await eb.send_with_bot(self.guild, CHAN, msg2)

    async def test_webhook_must_belong_to_guild(self):
        msg = eb.build_message({"content": "hello"})
        with self.assertRaises(eb.EmbedError):
            await eb.send_with_webhook(self.guild, "https://evil.example/api/webhooks/1/abc", msg)
        hook = MagicMock()
        hook.fetch = AsyncMock(return_value=SimpleNamespace(guild_id=OTHER_GID))
        with patch.object(discord.Webhook, "from_url", return_value=hook):
            with self.assertRaises(eb.EmbedError) as ctx:
                await eb.send_with_webhook(self.guild, HOOK, msg)
            self.assertIn("másik szerverhez", str(ctx.exception))
            info = MagicMock(guild_id=GID, channel_id=CHAN)
            info.send = AsyncMock(return_value=SimpleNamespace(id=700000000000000888))
            hook.fetch = AsyncMock(return_value=info)
            url = await eb.send_with_webhook(self.guild, HOOK, eb.build_message({"content": "hi", "username": "Blackhu"}))
            self.assertTrue(url.endswith(f"/{CHAN}/700000000000000888"))
            self.assertEqual(info.send.await_args.kwargs["username"], "Blackhu")
            with self.assertRaises(eb.EmbedError):  # plain webhooks cannot send buttons
                await eb.send_with_webhook(self.guild, HOOK, eb.build_message(
                    {"content": "x", "buttons": [{"label": "a", "url": "https://x.hu"}]}))


class Dashboard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        p = patch.object(discord, "TextChannel", FakeText)
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "d.db")
        await self.db.connect()
        self.guild, self.chans = make_guild()
        bot = MagicMock()
        bot.db, bot.guilds, bot.latency, bot.user = self.db, [self.guild], 0.05, SimpleNamespace(id=BOT_ID)
        bot.start_time = datetime.now(timezone.utc)
        bot.get_guild = lambda i: self.guild if i == GID else None
        bot.get_cog = lambda name: None
        self.patches = [patch.object(Config, "OWNER_ID", 111), patch.object(Config, "DASHBOARD_PORT", 18771),
                        patch.object(Config, "DASHBOARD_HOST", "127.0.0.1")]
        for x in self.patches:
            x.start()
        self.dash = server.Dashboard(bot)
        await self.dash.start()
        self.base = f"http://127.0.0.1:18771/api/guild/{GID}/embeds"
        eb._sends.clear()

    async def asyncTearDown(self):
        await self.dash.stop()
        for x in self.patches:
            x.stop()
        await self.db.close()
        self.tmp.cleanup()

    async def test_api(self):
        async with aiohttp.ClientSession(cookies={server.COOKIE: server.sign(ADMIN, 60, "session")},
                                         headers={"X-Vantiq": "1"}) as s:
            body = {"mode": "bot", "channel_id": str(CHAN), "message": {"embeds": [{"title": "Szabályzat", "color": 0x8B5CF6}]}}
            async with s.post(f"{self.base}/send", json=body) as r:
                data = await r.json()
                self.assertTrue(data["ok"], data)
                url = data["url"]
            async with s.post(f"{self.base}/send", json={**body, "allow_mentions": True}) as r:
                self.assertEqual(r.status, 400)  # needs Mention @everyone
            async with s.post(f"{self.base}/send", json={**body, "message": {"embeds": [{}]}}) as r:
                self.assertIn("üres", (await r.json())["error"])
            async with s.post(f"{self.base}/load", json={"link": url}) as r:
                data = await r.json()
                self.assertTrue(data["by_bot"])
                self.assertEqual(data["message"]["embeds"][0]["title"], "Szabályzat")
            async with s.post(f"{self.base}/send", json={**body, "edit_link": url,
                                                         "message": {"embeds": [{"title": "Frissítve"}]}}) as r:
                self.assertTrue((await r.json())["edited"])
            self.chans[CHAN].sent[0].edit.assert_awaited_once()
            async with s.post(f"{self.base}/send", json={**body, "mode": "nuke"}) as r:
                self.assertEqual(r.status, 400)


if __name__ == "__main__":
    unittest.main()
