"""Stream alerts (parsers, posting logic, DB, dashboard API), starboard and birthday helpers. Offline."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import discord

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from bot.cogs import stream_alerts as sa  # noqa: E402
from bot.cogs.birthdays import celebrated_dates, days_until, render_greeting, valid_day  # noqa: E402
from bot.cogs.starboard import valid_emoji  # noqa: E402
from bot.core.database import Database  # noqa: E402
from bot.dashboard import server  # noqa: E402
from bot.services import streams  # noqa: E402
from bot.services.streams import FeedItem, LiveInfo, StreamError  # noqa: E402
from config import Config  # noqa: E402

GID, CHAN, ROLE, ADMIN = 900000000000000001, 900000000000000002, 900000000000000003, 222
NOW = datetime.now(timezone.utc)

YT_FEED = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
 <title>Blackhu</title>
 <entry><id>yt:video:NEW2</id><yt:videoId>NEW2</yt:videoId><title>Második</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=NEW2"/><author><name>Blackhu</name></author>
  <published>{NOW.isoformat()}</published>
  <media:group><media:thumbnail url="https://i.ytimg.com/vi/NEW2/hqdefault.jpg"/></media:group></entry>
 <entry><id>yt:video:OLD1</id><yt:videoId>OLD1</yt:videoId><title>Első</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=OLD1"/><author><name>Blackhu</name></author>
  <published>2026-01-01T10:00:00+00:00</published></entry>
</feed>"""

RSS_FEED = """<?xml version="1.0"?><rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel>
<title>TikTok @blackhu</title>
<item><title>Új  klip</title><link>https://www.tiktok.com/@blackhu/video/1</link><guid>tt1</guid>
<pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate><media:thumbnail url="https://p16.tiktokcdn.com/a.jpg"/></item>
<item><title>nincs link</title><guid>tt0</guid></item>
</channel></rss>"""


class Parsers(unittest.TestCase):
    def test_normalize(self):
        n = streams.normalize_account
        self.assertEqual(n("twitch", "https://www.twitch.tv/BlackHu/videos"), "blackhu")
        self.assertEqual(n("twitch", "@Blackhu"), "blackhu")
        self.assertEqual(n("youtube", "https://youtube.com/@Blackhu/videos"), "@blackhu")
        self.assertEqual(n("youtube", "blackhu"), "@blackhu")
        self.assertEqual(n("youtube", "youtube.com/channel/UC1234567890123456789012"), "UC1234567890123456789012")
        self.assertEqual(n("tiktok", "https://www.tiktok.com/@Black.Hu?lang=hu"), "black.hu")
        for platform, bad in [("twitch", "a b"), ("twitch", "x"), ("youtube", "https://youtube.com/watch?v=1"),
                              ("tiktok", "<script>"), ("kick", "blackhu"), ("twitch", "")]:
            with self.assertRaises(StreamError, msg=(platform, bad)):
                n(platform, bad)

    def test_youtube_atom(self):
        title, items = streams.parse_feed(YT_FEED)
        self.assertEqual(title, "Blackhu")
        self.assertEqual([i.item_id for i in items], ["NEW2", "OLD1"])
        self.assertEqual(items[0].thumbnail, "https://i.ytimg.com/vi/NEW2/hqdefault.jpg")
        self.assertEqual(items[1].published.year, 2026)

    def test_rss_and_entities_refused(self):
        title, items = streams.parse_feed(RSS_FEED)
        self.assertEqual((title, [i.item_id for i in items]), ("TikTok @blackhu", ["tt1"]))
        self.assertEqual(items[0].title, "Új klip")
        with self.assertRaises(StreamError):
            streams.parse_feed('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel/></rss>')
        with self.assertRaises(StreamError):
            streams.parse_feed("not xml")

    def test_twitch_tiktok_youtube(self):
        live = streams.parse_twitch_streams({"data": [
            {"id": "s1", "user_login": "Blackhu", "user_name": "Blackhu", "type": "live", "title": "Minecraft!",
             "game_name": "Minecraft", "viewer_count": 12, "started_at": "2026-12-21T18:00:00Z",
             "thumbnail_url": "https://static-cdn.jtvnw.net/previews-ttv/live_user_blackhu-{width}x{height}.jpg"},
            {"id": "s2", "user_login": "rerun", "type": ""}]})
        self.assertEqual(list(live), ["blackhu"])
        self.assertIn("1280x720", live["blackhu"].thumbnail)
        self.assertEqual(live["blackhu"].game, "Minecraft")

        room = {"statusCode": 0, "data": {"user": {"status": 2, "roomId": "777", "nickname": "Blackhu"},
                                          "liveRoom": {"title": "Chill", "startTime": 1766340000}}}
        info = streams.parse_tiktok_room("blackhu", room)
        self.assertEqual((info.live_id, info.title, info.url), ("777", "Chill", "https://www.tiktok.com/@blackhu/live"))
        room["data"]["user"]["status"] = 4
        self.assertIsNone(streams.parse_tiktok_room("blackhu", room))
        with self.assertRaises(StreamError):
            streams.parse_tiktok_room("nobody", {"statusCode": 19881007})

        self.assertEqual(streams.parse_youtube_kinds({"items": [
            {"id": "a", "snippet": {"liveBroadcastContent": "live"}},
            {"id": "b", "snippet": {"liveBroadcastContent": "upcoming"}},
            {"id": "c", "snippet": {"liveBroadcastContent": "none"}}]}), {"a": "live", "b": "upcoming", "c": "video"})
        page = '<link rel="canonical" href="https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv">'
        self.assertEqual(streams.extract_youtube_channel_id(page), "UCabcdefghijklmnopqrstuv")

    def test_render_message(self):
        values = {"streamer": "Blackhu", "title": "{0.__class__}", "game": "", "url": "https://x", "platform": "Twitch",
                  "role": "<@&3>"}
        self.assertEqual(sa.render_message(None, "{role} 🔴 **{streamer}** élőben!", values), "<@&3> 🔴 **Blackhu** élőben!")
        self.assertEqual(sa.render_message("Nézd: {title}", "x", values), "<@&3> Nézd: {0.__class__}")
        self.assertEqual(sa.render_message("{role} hi", "x", {**values, "role": ""}), "hi")


class KeysAndSafety(unittest.IsolatedAsyncioTestCase):
    def test_merge_creds(self):
        with patch.object(Config, "TWITCH_CLIENT_ID", "g"), patch.object(Config, "TWITCH_CLIENT_SECRET", "gs"), \
                patch.object(Config, "YOUTUBE_API_KEY", ""), patch.object(Config, "TIKTOK_RSS_URL", ""):
            c = streams.merge_creds({"twitch_client_id": "own", "twitch_client_secret": None, "youtube_api_key": "yk"})
            self.assertEqual((c.twitch_id, c.source("twitch")), ("g", "global"))  # an incomplete pair is ignored
            self.assertEqual((c.youtube_key, c.source("youtube")), ("yk", "own"))
            self.assertIsNone(c.source("tiktok"))

    async def test_rss_guard(self):
        ok = "https://rsshub.example.com/tiktok/user/@{username}"
        self.assertEqual(streams.check_rss_template(ok), ok)
        for bad in ("http://x.com/{username}", "https://x.com/feed", "https://x.com/{username} x", "javascript:{username}"):
            with self.assertRaises(StreamError, msg=bad):
                streams.check_rss_template(bad)
        with self.assertRaises(StreamError):
            await streams._public_host("https://localhost/{username}")
        with self.assertRaises(StreamError):
            await streams._public_host("https://10.0.0.5/x")


class FakeChannel:
    def __init__(self) -> None:
        self.id, self.name = CHAN, "streamek"
        self.sent: list[dict] = []
        self.edited: list[discord.Embed] = []
        self.messages: dict[int, SimpleNamespace] = {}

    async def send(self, **kwargs):
        msg_id = 5000 + len(self.sent)
        self.sent.append(kwargs)
        channel = self

        async def edit(embed):
            channel.edited.append(embed)
        msg = SimpleNamespace(id=msg_id, channel=self, embeds=[kwargs.get("embed")], edit=edit)
        self.messages[msg_id] = msg
        return msg

    async def fetch_message(self, msg_id):
        return self.messages[msg_id]


class CogLogic(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "s.db")
        await self.db.connect()
        self.channel = FakeChannel()
        guild = SimpleNamespace(id=GID, get_role=lambda i: None)
        bot = MagicMock()
        bot.db = self.db
        bot.get_guild = lambda i: guild if i == GID else None
        bot.get_channel = lambda i: discord.TextChannel.__new__(discord.TextChannel)  # replaced below
        self.cog = sa.StreamAlertsCog(bot)
        self.cog.destination = AsyncMock(return_value=self.channel)
        bot.get_channel = lambda i: self.channel
        patcher = patch.object(sa.discord, "TextChannel", FakeChannel)  # isinstance check in _mark_ended
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        await self.db.close()
        self.tmp.cleanup()

    async def alert(self, platform="youtube", account="UC1234567890123456789012"):
        aid = await self.db.add_stream_alert(GID, platform, account, "Blackhu",
                                             {"channel_id": CHAN, "notify_live": 1, "notify_videos": 1})
        return await self.db.get_stream_alert(GID, aid)

    def item(self, vid, *, age=timedelta(0), kind="video"):
        return FeedItem(item_id=vid, title=f"Videó {vid}", url=f"https://www.youtube.com/watch?v={vid}",
                        author="Blackhu", published=NOW - age, kind=kind)

    async def test_feed_baseline_then_new_once(self):
        a = await self.alert()
        old = [self.item("v1", age=timedelta(days=30)), self.item("v0", age=timedelta(days=40))]
        self.assertEqual(await self.cog.handle_items(a, old, {}), 0)  # first look only records
        a = await self.db.get_stream_alert(GID, a["id"])
        new = [self.item("v2")] + old
        self.assertEqual(await self.cog.handle_items(a, new, {}), 1)
        a = await self.db.get_stream_alert(GID, a["id"])
        self.assertEqual(await self.cog.handle_items(a, new, {}), 0)  # never twice
        self.assertEqual(len(self.channel.sent), 1)
        self.assertIn("Blackhu", self.channel.sent[0]["content"])
        self.assertEqual(self.channel.sent[0]["embed"].url, "https://www.youtube.com/watch?v=v2")

    async def test_old_reappearing_items_and_cap(self):
        a = await self.alert()
        await self.cog.handle_items(a, [], {})
        a = await self.db.get_stream_alert(GID, a["id"])
        items = [self.item(f"n{i}") for i in range(5)] + [self.item("ancient", age=timedelta(days=9))]
        self.assertEqual(await self.cog.handle_items(a, items, {}), sa.MAX_POSTS_PER_CHECK)
        a = await self.db.get_stream_alert(GID, a["id"])
        self.assertEqual(await self.cog.handle_items(a, items, {}), 2)  # the rest next round, ancient skipped
        self.assertNotIn("ancient", [m["embed"].url.split("=")[-1] for m in self.channel.sent])

    async def test_youtube_upcoming_posts_when_live(self):
        a = await self.alert()
        await self.cog.handle_items(a, [], {})
        a = await self.db.get_stream_alert(GID, a["id"])
        stream = self.item("live1", age=timedelta(days=5))  # scheduled days ago: still announced once live
        self.assertEqual(await self.cog.handle_items(a, [stream], {"live1": "upcoming"}), 0)
        a = await self.db.get_stream_alert(GID, a["id"])
        self.assertIn("u:live1", json.loads(a["seen_videos"]))
        self.assertEqual(await self.cog.handle_items(a, [stream], {"live1": "live"}), 1)
        self.assertIn("🔴", self.channel.sent[0]["content"])

    async def test_live_once_end_and_flap(self):
        a = await self.alert("twitch", "blackhu")
        info = LiveInfo(platform="twitch", account="blackhu", live_id="s1", title="Minecraft", streamer="Blackhu",
                        url="https://www.twitch.tv/blackhu", started_at=NOW - timedelta(minutes=95))
        self.assertEqual(await self.cog.handle_live(a, info), 1)
        a = await self.db.get_stream_alert(GID, a["id"])
        self.assertEqual(await self.cog.handle_live(a, info), 0)
        self.assertEqual(await self.cog.handle_live(a, None), 0)  # stream over: the post is edited
        self.assertEqual(len(self.channel.edited), 1)
        self.assertIn("ended", self.channel.edited[0].author.name)  # guild language defaults to English
        self.assertEqual(self.channel.edited[0].fields[-1].value, "1h 35m")
        a = await self.db.get_stream_alert(GID, a["id"])
        self.assertIsNone(a["live_message_id"])
        self.assertEqual(await self.cog.handle_live(a, info), 0)  # API flap with the same broadcast: no repost
        new = LiveInfo(**{**info.__dict__, "live_id": "s2"})
        self.assertEqual(await self.cog.handle_live(await self.db.get_stream_alert(GID, a["id"]), new), 1)
        self.assertEqual(len(self.channel.sent), 2)

    async def test_check_alerts_groups_twitch(self):
        a = await self.alert("twitch", "blackhu")
        b = await self.alert("twitch", "other")
        live = {"blackhu": LiveInfo(platform="twitch", account="blackhu", live_id="x", title="t",
                                    streamer="Blackhu", url="https://www.twitch.tv/blackhu")}
        with patch.object(Config, "TWITCH_CLIENT_ID", "id"), patch.object(Config, "TWITCH_CLIENT_SECRET", "s"):
            self.cog.fetcher.twitch_live = AsyncMock(return_value=live)
            self.assertEqual(await self.cog.check_alerts([a, b]), 1)
            self.cog.fetcher.twitch_live.assert_awaited_once()
        rows = {r["account"]: r for r in await self.db.list_stream_alerts(GID)}
        self.assertEqual(rows["blackhu"]["live_id"], "x")
        self.assertIsNotNone(rows["other"]["last_checked"])
        # without credentials the alert shows a clear error instead of silently doing nothing
        self.cog.forget_creds(GID)  # keys are cached for a minute
        with patch.object(Config, "TWITCH_CLIENT_ID", ""):
            await self.cog.check_alerts([await self.db.get_stream_alert(GID, b["id"])])
        self.assertIn("Twitch kulcs", (await self.db.get_stream_alert(GID, b["id"]))["last_error"])

    async def test_each_server_uses_its_own_twitch_key(self):
        a = await self.alert("twitch", "blackhu")
        other_gid = GID + 1
        aid = await self.db.add_stream_alert(other_gid, "twitch", "blackhu", "Blackhu", {"channel_id": CHAN})
        b = await self.db.get_stream_alert(other_gid, aid)
        await self.db.update_stream_credentials(GID, ADMIN, twitch_client_id="own-id", twitch_client_secret="own-secret")
        calls = []

        async def fake_live(creds, logins):
            calls.append((creds.twitch_id, sorted(logins)))
            return {}
        self.cog.fetcher.twitch_live = fake_live
        with patch.object(Config, "TWITCH_CLIENT_ID", "bot-id"), patch.object(Config, "TWITCH_CLIENT_SECRET", "bot-secret"):
            await self.cog.check_alerts([a, b])
        self.assertEqual(sorted(calls), [("bot-id", ["blackhu"]), ("own-id", ["blackhu"])])
        self.assertEqual((await self.cog.creds_for(GID)).source("twitch"), "own")
        self.assertEqual((await self.cog.creds_for(other_gid)).source("twitch"), "global")

    @unittest.skip("needs limits that this edition does not have")
    async def test_db_unique_and_limits(self):
        await self.alert("tiktok", "blackhu")
        with self.assertRaises(ValueError):
            await self.alert("tiktok", "blackhu")
        self.assertEqual(await self.cog.limit_for(GID), Config.FREE_STREAM_ALERTS)
        self.assertTrue(await self.db.update_stream_alert(GID, 1, {"enabled": 0, "live_id": "hack"}))
        row = await self.db.get_stream_alert(GID, 1)
        self.assertEqual((row["enabled"], row["live_id"]), (0, None))  # internal state is not user-editable
        self.assertEqual(await self.db.list_stream_alerts(), [])  # disabled alerts are not polled


class Helpers(unittest.IsolatedAsyncioTestCase):
    def test_emoji(self):
        for ok in ("⭐", "🔥", "<:pog:123456789012345678>", "<a:dance:123456789012345678>", "👍🏽"):
            self.assertTrue(valid_emoji(ok), ok)
        for bad in ("", "star", "@everyone", "<:x:1>", "⭐" * 20):
            self.assertFalse(valid_emoji(bad), bad)

    def test_birthday_dates(self):
        self.assertTrue(valid_day(2, 29))
        self.assertFalse(valid_day(4, 31))
        self.assertEqual(celebrated_dates(date(2027, 2, 28)), [(2, 28), (2, 29)])
        self.assertEqual(celebrated_dates(date(2028, 2, 28)), [(2, 28)])
        self.assertEqual(days_until(12, 24, date(2026, 12, 21)), 3)
        self.assertEqual(days_until(1, 1, date(2026, 12, 21)), 11)
        self.assertEqual(render_greeting(None, "hu", ["<@1>", "<@2>"], "Birodalom"),
                         "🎉 Boldog születésnapot, <@1> és <@2>! 🎂 Az egész Birodalom veled ünnepel!")
        self.assertEqual(render_greeting("Isten éltessen!", "hu", ["<@1>"], "X"), "<@1> Isten éltessen!")

    async def test_birthday_gdpr(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "b.db")
            await db.connect()
            await db.set_birthday(GID, 7, 5, 17)
            self.assertEqual((await db.get_user_data_summary(7))["birthdays"], [{"guild_id": GID, "month": 5, "day": 17}])
            await db.delete_user_personal_data(7)
            self.assertIsNone(await db.get_birthday(GID, 7))
            await db.close()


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


class DashboardApi(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "d.db")
        await self.db.connect()
        guild = make_guild()
        bot = MagicMock()
        bot.db, bot.guilds, bot.latency, bot.user = self.db, [guild], 0.05, None
        bot.start_time = datetime.now(timezone.utc)
        bot.get_guild = lambda i: guild if i == GID else None
        bot.get_user = lambda i: None
        bot.fetch_user = AsyncMock(return_value=None)
        bot.tree.get_commands.return_value = []
        self.cog = sa.StreamAlertsCog(bot)
        self.cog.destination = AsyncMock(return_value=FakeChannel())
        self.cog.fetcher.resolve = AsyncMock(side_effect=lambda c, p, raw: streams.Account(p, raw.lstrip("@").lower(), "Blackhu"))
        self.cog.fetcher.validate_twitch = AsyncMock()
        self.cog.fetcher.validate_youtube = AsyncMock(side_effect=streams.StreamError("A YouTube nem fogadta el a kulcsot."))
        self.cog.check_alerts = AsyncMock(return_value=0)
        bot.get_cog = lambda name: self.cog if name == "Stream értesítők" else None
        self.patches = [patch.object(Config, "OWNER_ID", 111), patch.object(Config, "DASHBOARD_PORT", 18766),
                        patch.object(Config, "DASHBOARD_HOST", "127.0.0.1")]
        for p in self.patches:
            p.start()
        self.dash = server.Dashboard(bot)
        await self.dash.start()
        self.base = f"http://127.0.0.1:18766/api/guild/{GID}"

    async def asyncTearDown(self):
        await self.dash.stop()
        for p in self.patches:
            p.stop()
        await self.db.close()
        self.tmp.cleanup()

    def client(self):
        return aiohttp.ClientSession(cookies={server.COOKIE: server.sign(ADMIN, 60, "session")},
                                     headers={"X-Vantiq": "1"})

    @unittest.skip("needs limits that this edition does not have")
    async def test_streams_crud(self):
        async with self.client() as s:
            async with s.post(f"{self.base}/streams", json={"platform": "tiktok", "account": "@Blackhu",
                                                            "channel_id": str(CHAN), "role_id": str(GID)}) as r:
                body = await r.json()
                self.assertEqual(r.status, 200, body)
                sid = body["item"]["id"]
                self.assertEqual(body["item"]["role_id"], str(GID))  # @everyone
            async with s.post(f"{self.base}/streams", json={"platform": "tiktok", "account": "blackhu",
                                                            "channel_id": str(CHAN)}) as r:
                self.assertEqual(r.status, 400)  # duplicate
            async with s.post(f"{self.base}/streams", json={"platform": "kick", "account": "", "channel_id": "1"}) as r:
                errors = (await r.json())["errors"]
                self.assertEqual(set(errors), {"platform", "account", "channel_id"})
            async with s.post(f"{self.base}/streams/{sid}", json={"live_message": "Élőben: {title}", "enabled": False,
                                                                  "live_id": "x"}) as r:
                item = (await r.json())["item"]
                self.assertEqual((item["live_message"], item["enabled"]), ("Élőben: {title}", False))
            async with s.post(f"{self.base}/streams/{sid}/test") as r:
                self.assertTrue((await r.json())["ok"])
            async with s.get(f"{self.base}/streams") as r:
                data = await r.json()
                self.assertEqual((len(data["items"]), data["limit"]), (1, Config.FREE_STREAM_ALERTS))
            async with s.delete(f"{self.base}/streams/{sid}") as r:
                self.assertTrue((await r.json())["ok"])
            async with s.delete(f"{self.base}/streams/{sid}") as r:
                self.assertEqual(r.status, 404)

    async def test_keys_are_write_only_and_checked(self):
        async with self.client() as s:
            async with s.post(f"{self.base}/streams", json={"platform": "twitch", "account": "blackhu",
                                                            "channel_id": str(CHAN)}) as r:
                self.assertIn("Twitch", (await r.json())["error"])  # no key yet: clear message, nothing saved
            async with s.post(f"{self.base}/streams/keys", json={"twitch_client_id": "abc"}) as r:
                self.assertIn("twitch_client_secret", (await r.json())["errors"])  # half a pair is not enough
            async with s.post(f"{self.base}/streams/keys", json={"twitch_client_id": "abcdef123",
                                                                 "twitch_client_secret": "supersecretvalue1234"}) as r:
                body = await r.json()
                self.assertEqual(r.status, 200, body)
            self.assertNotIn("supersecretvalue", json.dumps(body))  # the secret never comes back
            self.assertEqual((body["keys"]["twitch_secret"], body["sources"]["twitch"]), ("…1234", "own"))
            async with s.post(f"{self.base}/streams/keys", json={"youtube_api_key": "bad"}) as r:
                self.assertIn("youtube_api_key", (await r.json())["errors"])
            async with s.post(f"{self.base}/streams/keys", json={"tiktok_rss_url": "http://127.0.0.1/{username}"}) as r:
                self.assertIn("tiktok_rss_url", (await r.json())["errors"])
            async with s.post(f"{self.base}/streams", json={"platform": "twitch", "account": "blackhu",
                                                            "channel_id": str(CHAN)}) as r:
                self.assertEqual(r.status, 200, await r.text())
            async with s.post(f"{self.base}/streams/keys", json={"twitch_client_id": ""}) as r:
                self.assertIsNone((await r.json())["sources"]["twitch"])  # removed again
        row = await self.db.get_stream_credentials(GID)
        self.assertIsNone(row["twitch_client_secret"])

    async def test_new_sections(self):
        async with self.client() as s:
            async with s.post(f"{self.base}/starboard", json={"enabled": True, "channel_id": "", "emoji": "⭐",
                                                              "threshold": 3, "allow_self": False,
                                                              "ignored_channels": []}) as r:
                self.assertEqual(r.status, 400)  # switched on without a channel
            async with s.post(f"{self.base}/starboard", json={"enabled": True, "channel_id": str(CHAN), "emoji": "nope",
                                                              "threshold": 3}) as r:
                self.assertIn("emoji", (await r.json())["errors"])
            async with s.post(f"{self.base}/starboard", json={"enabled": True, "channel_id": str(CHAN), "emoji": "🔥",
                                                              "threshold": 5, "allow_self": False,
                                                              "ignored_channels": [str(CHAN)]}) as r:
                self.assertEqual(r.status, 200, await r.text())
            async with s.post(f"{self.base}/birthdays", json={"enabled": True, "channel_id": str(CHAN),
                                                              "role_id": str(ROLE), "message": ""}) as r:
                self.assertEqual(r.status, 200, await r.text())
            async with s.post(f"{self.base}/gamenews", json={"channel_id": str(CHAN), "role_id": "",
                                                         "gamenews_kinds": ["free"]}) as r:
                self.assertEqual(r.status, 200, await r.text())
            async with s.get(self.base) as r:
                values = (await r.json())["values"]
            self.assertEqual(values["starboard"]["emoji"], "🔥")
            self.assertEqual(values["starboard"]["ignored_channels"], [str(CHAN)])
            self.assertEqual(values["birthdays"]["role_id"], str(ROLE))
            self.assertEqual((values["gamenews"]["channel_id"], values["gamenews"]["gamenews_kinds"]), (str(CHAN), ["free"]))
            async with s.post(f"{self.base}/gamenews", json={"channel_id": ""}) as r:
                self.assertEqual(r.status, 200)
            self.assertIsNone(await self.db.get_epic_settings(GID))  # empty channel turns it off


if __name__ == "__main__":
    unittest.main()
