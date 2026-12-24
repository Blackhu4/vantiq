"""
Social notifications: Twitch / YouTube / TikTok live streams and uploads, plus new posts from Bluesky, Reddit,
GitHub releases and any RSS / Atom feed. The command group used to be called /stream.

/alerts social add <platform> <account> <channel> [role] [message]
/alerts social remove <alert>
/alerts social list
/alerts social test <alert>

A background task checks every
STREAM_CHECK_MINUTES (default 2). Each broadcast / upload is posted once per alert; when a stream ends
the live post is edited to say so. Existing videos are never posted: the first check only records them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.utils import error_embed, info_embed, success_embed
from bot.services.streams import (FEED_PLATFORMS, PLATFORM_COLORS, PLATFORM_NAMES, PLATFORMS, Creds, FeedItem, LiveInfo,
                                  StreamError, StreamFetcher, channel_url, merge_creds)
from config import Config

logger = logging.getLogger("bot.streams")

MAX_MESSAGE = 1500
MAX_POSTS_PER_CHECK = 3          # never flood a channel when a feed suddenly returns many new items
MAX_ITEM_AGE = timedelta(days=3)  # feed reorders / re-uploads of old videos are not "new"
SEEN_KEEP = 60

TEXT: dict[str, dict[str, str]] = {
    "hu": {
        "live_default": "{role} 🔴 **{streamer}** most élőben van!",
        "video_default": "{role} 📢 Új videó **{streamer}** csatornáján!",
        "post_default": "{role} 📣 Új bejegyzés: **{streamer}**", "post_badge": "📣 Új bejegyzés", "open": "Megnyitás",
        "live_badge": "🔴 ÉLŐ", "video_badge": "🎬 Új videó", "upcoming": "⏰ Hamarosan élő",
        "game": "Játék", "viewers": "Nézők", "watch": "Megnézem", "ended": "⚫ A stream véget ért",
        "duration": "Időtartam", "test": "TESZT • így fog kinézni az értesítés",
        "no_perm": "Nincs jogosultság", "need_manage": "Ehhez Szerver kezelése jogosultság kell.",
        "limit": "Elérted a limitet ({n} értesítő){extra}.",
        "exists": "Ezt a csatornát már figyeli a #{id} értesítő.", "added": "Értesítő hozzáadva",
        "removed": "Értesítő törölve", "not_found": "Nincs ilyen értesítő ezen a szerveren.",
        "list_title": "📣 Közösségi értesítők", "empty": "Még nincs értesítő. Add hozzá: `/alerts social add`",
        "bad_channel": "Nem használható csatorna",
        "missing_perm": "Hiányzó botjogosultság a csatornában: {p}",
        "gone": "A beállított csatorna már nem létezik.",
        "test_sent": "Teszt üzenet elküldve ide: {ch} (ping nélkül).",
        "added_body": "**{platform}** · [{name}]({url})\nCsatorna: {ch}{role}\n"
                      "Élő adás: **{live}** · Új videók: **{videos}**\nEllenőrzés: {m} percenként.",
        "yes": "igen", "no": "nem", "videos_na": "nem elérhető",
        "now_live": "\n\n🔴 Épp élőben van - az értesítést már ki is küldtem.",
        "twitch_cfg": "A Twitch értesítőhöz a bot tulajdonosának meg kell adnia a Twitch kulcsot a .env fájlban (ingyenes, 2 perc: dev.twitch.tv/console).",
    },
    "en": {
        "live_default": "{role} 🔴 **{streamer}** is live now!",
        "video_default": "{role} 📢 New upload from **{streamer}**!",
        "post_default": "{role} 📣 New post from **{streamer}**", "post_badge": "📣 New post", "open": "Open",
        "live_badge": "🔴 LIVE", "video_badge": "🎬 New video", "upcoming": "⏰ Live soon",
        "game": "Game", "viewers": "Viewers", "watch": "Watch", "ended": "⚫ The stream has ended",
        "duration": "Duration", "test": "TEST • this is how the alert will look",
        "no_perm": "Missing permission", "need_manage": "You need the Manage Server permission.",
        "limit": "You reached the limit ({n} alerts){extra}.",
        "exists": "This channel is already watched by alert #{id}.", "added": "Notification added",
        "removed": "Alert deleted", "not_found": "No such alert on this server.",
        "list_title": "📣 Social notifications", "empty": "No alerts yet. Add one with `/alerts social add`",
        "bad_channel": "Unusable channel",
        "missing_perm": "The bot is missing permissions in that channel: {p}",
        "gone": "The configured channel no longer exists.",
        "test_sent": "Test message sent to {ch} (without pings).",
        "added_body": "**{platform}** · [{name}]({url})\nChannel: {ch}{role}\n"
                      "Live streams: **{live}** · New videos: **{videos}**\nChecked every {m} minutes.",
        "yes": "yes", "no": "no", "videos_na": "not available",
        "now_live": "\n\n🔴 They are live right now - the alert has already been posted.",
        "twitch_cfg": "Twitch alerts need a Twitch key: the owner of this bot adds it to .env (free, takes 2 minutes: dev.twitch.tv/console).",
    },
}


def tx(lang: str, key: str, **fmt: Any) -> str:
    text = TEXT.get(lang, TEXT["en"]).get(key) or TEXT["en"][key]
    return text.format(**fmt) if fmt else text


class DestinationError(ValueError):
    pass


def render_message(template: str | None, default: str, values: dict[str, str]) -> str:
    """Fill {streamer} {title} {game} {url} {platform} {role}. Plain replace: no str.format injection."""
    text = (template or "").strip() or default
    had_role = "{role}" in text
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    if not had_role and values.get("role"):
        text = f"{values['role']} {text}"
    return re.sub(r"[ \t]{2,}", " ", text).strip()[:2000]


def _mentions(guild: discord.Guild, role_id: int | None) -> tuple[str, discord.AllowedMentions]:
    if not role_id:
        return "", discord.AllowedMentions.none()
    if int(role_id) == guild.id:  # @everyone was picked
        return "@everyone", discord.AllowedMentions(everyone=True, roles=False, users=False)
    role = guild.get_role(int(role_id))
    if role is None:
        return "", discord.AllowedMentions.none()
    return role.mention, discord.AllowedMentions(everyone=False, roles=[role], users=False)


def live_embed(info: LiveInfo, lang: str, *, test: bool = False) -> discord.Embed:
    embed = discord.Embed(title=info.title[:256], url=info.url, color=PLATFORM_COLORS[info.platform],
                          timestamp=info.started_at or datetime.now(timezone.utc))
    embed.set_author(name=f"{info.streamer} • {tx(lang, 'live_badge')}", url=info.url,
                     icon_url=info.avatar)
    if info.game:
        embed.add_field(name=tx(lang, "game"), value=info.game[:256], inline=True)
    if info.viewers is not None:
        embed.add_field(name=tx(lang, "viewers"), value=f"{info.viewers:,}".replace(",", " "), inline=True)
    if info.thumbnail:
        embed.set_image(url=info.thumbnail)
    embed.set_footer(text=tx(lang, "test") if test else f"{PLATFORM_NAMES[info.platform]} • Vantiq")
    return embed


def video_embed(platform: str, item: FeedItem, streamer: str, lang: str, *, test: bool = False) -> discord.Embed:
    badge = {"live": "live_badge", "upcoming": "upcoming", "post": "post_badge"}.get(item.kind, "video_badge")
    embed = discord.Embed(title=(item.title or streamer)[:256], url=item.url, color=PLATFORM_COLORS[platform],
                          timestamp=item.published or datetime.now(timezone.utc))
    embed.set_author(name=f"{item.author or streamer} • {tx(lang, badge)}", url=item.url)
    if item.thumbnail:
        embed.set_image(url=item.thumbnail)
    embed.set_footer(text=tx(lang, "test") if test else f"{PLATFORM_NAMES[platform]} • Vantiq")
    return embed


def watch_view(url: str, lang: str, post: bool = False) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=tx(lang, "open" if post else "watch"), url=url[:512], emoji="🔗" if post else "▶️"))
    return view


def _load_seen(alert: dict[str, Any]) -> list[str]:
    try:
        seen = json.loads(alert.get("seen_videos") or "[]")
        return [str(x) for x in seen if isinstance(x, (str, int))]
    except (ValueError, TypeError):
        return []


class StreamAlertsCog(commands.Cog, name="Stream értesítők"):
    """Közösségi értesítők: élő adások, új videók és bejegyzések."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self.fetcher = StreamFetcher(lambda: getattr(bot, "session", None))
        self._locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)  # per alert id
        self._sem = asyncio.Semaphore(4)
        self._creds: dict[int, tuple[float, Creds]] = {}

    async def creds_for(self, guild_id: int) -> Creds:
        """The server's own API keys, falling back to the bot owner's .env (cached for a minute)."""
        cached = self._creds.get(int(guild_id))
        if cached and cached[0] > time.monotonic():
            return cached[1]
        creds = merge_creds(await self.bot.db.get_stream_credentials(int(guild_id)))
        self._creds[int(guild_id)] = (time.monotonic() + 60, creds)
        return creds

    def forget_creds(self, guild_id: int) -> None:
        self._creds.pop(int(guild_id), None)

    async def cog_load(self) -> None:
        self.check_loop.change_interval(minutes=Config.STREAM_CHECK_MINUTES)
        if not self.check_loop.is_running():
            self.check_loop.start()

    async def cog_unload(self) -> None:
        self.check_loop.cancel()
        await self.fetcher.close()

    # ------------------------------------------------------------------ helpers
    async def limit_for(self, guild_id: int) -> int:
        return Config.MAX_STREAM_ALERTS

    async def destination(self, guild: discord.Guild, channel_id: int, lang: str = "en") -> discord.TextChannel:
        channel = guild.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await guild.fetch_channel(int(channel_id))
            except discord.HTTPException as exc:
                raise DestinationError(tx(lang, "gone")) from exc
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            raise DestinationError(tx(lang, "gone"))
        me = guild.me
        if me is None:
            raise DestinationError(tx(lang, "gone"))
        perms = channel.permissions_for(me)
        missing = [name for name, ok in (("View Channel", perms.view_channel), ("Send Messages", perms.send_messages),
                                         ("Embed Links", perms.embed_links)) if not ok]
        if missing:
            raise DestinationError(tx(lang, "missing_perm", p=", ".join(missing)))
        return channel

    async def create_alert(self, guild: discord.Guild, platform: str, raw: str, values: dict[str, Any],
                           user_id: int | None) -> tuple[dict[str, Any], str | None, bool]:
        """Validate + store a new alert. Returns (row, warning, posted_now). Raises StreamError/ValueError."""
        lang = await self.bot.db.get_language(guild.id)
        limit = await self.limit_for(guild.id)
        if await self.bot.db.count_stream_alerts(guild.id) >= limit:
            raise ValueError(tx(lang, "limit", n=limit, extra=""))
        creds = await self.creds_for(guild.id)
        if platform == "twitch" and not creds.twitch_ready:
            raise StreamError(tx(lang, "twitch_cfg"))
        await self.destination(guild, values["channel_id"], lang)
        account = await self.fetcher.resolve(creds, platform, raw)
        try:
            alert_id = await self.bot.db.add_stream_alert(guild.id, platform, account.account, account.display_name,
                                                          values, user_id)
        except ValueError as exc:
            existing = str(exc).split(":")[-1]
            raise ValueError(tx(lang, "exists", id=existing)) from exc
        row = await self.bot.db.get_stream_alert(guild.id, alert_id)
        posted = False
        try:  # first check right away: records existing videos and posts if they are live now
            posted = await self.check_alerts([row]) > 0
            row = await self.bot.db.get_stream_alert(guild.id, alert_id) or row
        except Exception:  # noqa: BLE001 - the background loop will retry
            logger.warning("Első stream ellenőrzés sikertelen (alert=%s)", alert_id, exc_info=True)
        return row, account.warning, posted

    async def send_test(self, guild: discord.Guild, alert: dict[str, Any]) -> discord.TextChannel:
        lang = await self.bot.db.get_language(guild.id, int(alert["channel_id"]))
        channel = await self.destination(guild, alert["channel_id"], lang)
        name, platform = alert["display_name"], alert["platform"]
        url = channel_url(platform, alert["account"])
        values = {"streamer": name, "title": "Teszt stream" if lang == "hu" else "Test stream",
                  "game": "Just Chatting", "url": url, "platform": PLATFORM_NAMES[platform],
                  "role": _mentions(guild, alert.get("role_id"))[0]}
        content = render_message(alert.get("live_message"), tx(lang, "live_default"), values)
        if platform in FEED_PLATFORMS:
            values["title"], values["game"] = ("Teszt bejegyzés" if lang == "hu" else "Test post"), ""
            item = FeedItem(item_id="test", title=values["title"], url=url, author=name, kind="post")
            await channel.send(content=render_message(alert.get("video_message"), tx(lang, "post_default"), values),
                               embed=video_embed(platform, item, name, lang, test=True), view=watch_view(url, lang, True),
                               allowed_mentions=discord.AllowedMentions.none())
            return channel
        info = LiveInfo(platform=platform, account=alert["account"], live_id="test", title=values["title"],
                        url=url, streamer=name, game="Just Chatting", viewers=42)
        await channel.send(content=content, embed=live_embed(info, lang, test=True), view=watch_view(url, lang),
                           allowed_mentions=discord.AllowedMentions.none())
        return channel

    # ------------------------------------------------------------------ posting
    async def _post(self, alert: dict[str, Any], *, content: str, embed: discord.Embed, url: str,
                    lang: str) -> discord.Message | None:
        guild = self.bot.get_guild(int(alert["guild_id"]))
        if guild is None:
            return None
        try:
            channel = await self.destination(guild, alert["channel_id"], lang)
            _mention, allowed = _mentions(guild, alert.get("role_id"))
            message = await channel.send(content=content or None, embed=embed,
                                         view=watch_view(url, lang, alert.get("platform") in FEED_PLATFORMS), allowed_mentions=allowed)
        except (DestinationError, discord.HTTPException) as exc:
            await self.bot.db.set_stream_state(alert["id"], last_error=str(exc)[:300])
            logger.warning("Stream értesítő kiküldése sikertelen (alert=%s): %s", alert["id"], exc)
            return None
        await self.bot.db.set_stream_state(alert["id"], last_error=None, last_post_at=int(time.time()))
        return message

    def _values(self, guild: discord.Guild | None, alert: dict[str, Any], *, streamer: str, title: str,
                url: str, game: str = "") -> dict[str, str]:
        role = _mentions(guild, alert.get("role_id"))[0] if guild else ""
        return {"streamer": streamer, "title": title, "game": game, "url": url,
                "platform": PLATFORM_NAMES[alert["platform"]], "role": role}

    async def handle_live(self, alert: dict[str, Any], info: LiveInfo | None) -> int:
        """Post a new broadcast once; edit the post when it ends."""
        guild = self.bot.get_guild(int(alert["guild_id"]))
        lang = await self.bot.db.get_language(alert["guild_id"], int(alert["channel_id"]))
        if info is None:
            if alert.get("live_message_id"):
                await self._mark_ended(alert, lang)
            return 0
        if info.live_id == alert.get("live_id") or not alert.get("notify_live"):
            if info.live_id != alert.get("live_id"):  # live alerts off: remember it so enabling later won't spam
                await self.bot.db.set_stream_state(alert["id"], live_id=info.live_id)
            return 0
        values = self._values(guild, alert, streamer=info.streamer, title=info.title, url=info.url, game=info.game)
        content = render_message(alert.get("live_message"), tx(lang, "live_default"), values)
        message = await self._post(alert, content=content, embed=live_embed(info, lang), url=info.url, lang=lang)
        if message is None:
            return 0
        state: dict[str, Any] = {"live_id": info.live_id, "live_message_id": message.id,
                                 "live_channel_id": message.channel.id}
        if info.streamer and info.streamer != alert.get("display_name"):
            state["display_name"] = info.streamer[:100]
        await self.bot.db.set_stream_state(alert["id"], **state)
        return 1

    async def _mark_ended(self, alert: dict[str, Any], lang: str) -> None:
        await self.bot.db.set_stream_state(alert["id"], live_message_id=None)  # keep live_id: no repost on flaps
        channel = self.bot.get_channel(int(alert.get("live_channel_id") or alert["channel_id"]))
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            message = await channel.fetch_message(int(alert["live_message_id"]))
            if not message.embeds:
                return
            embed = message.embeds[0]
            embed.colour = discord.Colour.dark_grey()
            author = (embed.author.name or "").split(" • ")[0]
            embed.set_author(name=f"{author} • {tx(lang, 'ended')}", url=embed.author.url)
            started = embed.timestamp
            if started:
                minutes = max(1, int((datetime.now(timezone.utc) - started).total_seconds() // 60))
                embed.add_field(name=tx(lang, "duration"), value=f"{minutes // 60}h {minutes % 60}m", inline=True)
            embed.set_image(url=None)
            await message.edit(embed=embed)
        except (discord.HTTPException, ValueError):
            pass  # deleted message or missing permission: nothing to edit

    async def handle_items(self, alert: dict[str, Any], items: list[FeedItem], kinds: dict[str, str]) -> int:
        """Post feed items (newest first in `items`) that were not seen before."""
        seen = _load_seen(alert)
        if not alert.get("baseline_done"):
            await self.bot.db.set_stream_state(alert["id"], baseline_done=1, last_error=None,
                                               seen_videos=json.dumps([i.item_id for i in items][:SEEN_KEEP]))
            return 0
        guild = self.bot.get_guild(int(alert["guild_id"]))
        lang = await self.bot.db.get_language(alert["guild_id"], int(alert["channel_id"]))
        now = datetime.now(timezone.utc)
        upcoming = {s[2:] for s in seen if s.startswith("u:")}
        plain = {s for s in seen if not s.startswith("u:")}
        posted = 0
        changed = False
        for item in reversed(items):  # oldest first, so the channel reads in order
            if item.item_id in plain:
                continue
            kind = kinds.get(item.item_id, "post" if item.kind == "post" else "video")
            if kind == "upcoming":
                if item.item_id not in upcoming:
                    upcoming.add(item.item_id)
                    changed = True
                continue
            fresh = item.item_id in upcoming or item.published is None or now - item.published <= MAX_ITEM_AGE
            wanted = alert.get("notify_live") if kind == "live" else alert.get("notify_videos")
            if fresh and wanted and posted < MAX_POSTS_PER_CHECK:
                item = FeedItem(**{**item.__dict__, "kind": kind})
                streamer = alert.get("display_name") or item.author
                values = self._values(guild, alert, streamer=streamer, title=item.title, url=item.url)
                if kind == "live":
                    content = render_message(alert.get("live_message"), tx(lang, "live_default"), values)
                else:
                    content = render_message(
                        alert.get("video_message"), tx(lang, "post_default" if kind == "post" else "video_default"), values)
                message = await self._post(alert, content=content, url=item.url, lang=lang,
                                           embed=video_embed(alert["platform"], item, streamer, lang))
                if message is None:
                    break  # channel broken: retry these items next time
                posted += 1
            elif fresh and wanted:
                break  # over the per-check cap: the rest go out next round
            upcoming.discard(item.item_id)
            plain.add(item.item_id)
            changed = True
        if changed:
            current = [i.item_id for i in items]
            ordered = [i for i in current if i in plain] + [i for i in plain if i not in current]
            store = ordered[:SEEN_KEEP] + [f"u:{u}" for u in upcoming if u in current]
            await self.bot.db.set_stream_state(alert["id"], seen_videos=json.dumps(store))
        return posted

    # ------------------------------------------------------------------ checking
    async def _guarded(self, alert: dict[str, Any], coro_factory) -> int:
        async with self._locks[int(alert["id"])]:
            fresh = await self.bot.db.get_stream_alert(alert["guild_id"], alert["id"])
            if not fresh or not fresh.get("enabled"):
                return 0
            return await coro_factory(fresh)

    async def check_alerts(self, alerts: list[dict[str, Any]]) -> int:
        """Check a set of alerts against their platforms. Returns the number of posts made."""
        alerts = [a for a in alerts if a and a.get("enabled") and a.get("platform") in PLATFORMS]
        creds = {gid: await self.creds_for(gid) for gid in {int(a["guild_id"]) for a in alerts}}
        by_platform: dict[str, dict[str, list[dict[str, Any]]]] = {p: defaultdict(list) for p in PLATFORMS}
        for alert in alerts:
            by_platform[alert["platform"]][alert["account"]].append(alert)
        posted = 0
        now = int(time.time())

        async def fail(group: list[dict[str, Any]], exc: Exception) -> None:
            for a in group:
                await self.bot.db.set_stream_state(a["id"], last_error=str(exc)[:300], last_checked=now)

        # Twitch: one batched request per Twitch key (each server may bring its own)
        by_key: dict[tuple[str, str], tuple[Creds, dict[str, list[dict[str, Any]]]]] = {}
        no_key: list[dict[str, Any]] = []
        for login, group in by_platform["twitch"].items():
            for a in group:
                c = creds[int(a["guild_id"])]
                if not c.twitch_ready:
                    no_key.append(a)
                    continue
                by_key.setdefault((c.twitch_id, c.twitch_secret), (c, defaultdict(list)))[1][login].append(a)
        if no_key:
            await fail(no_key, StreamError("Nincs Twitch kulcs beállítva (TWITCH_CLIENT_ID a .env fájlban)."))
        for c, logins in by_key.values():
            try:
                live = await self.fetcher.twitch_live(c, list(logins))
            except StreamError as exc:
                await fail([a for g in logins.values() for a in g], exc)
                continue
            for login, group in logins.items():
                for a in group:
                    await self.bot.db.set_stream_state(a["id"], last_checked=now, last_error=None)
                    posted += await self._guarded(a, lambda f, i=live.get(login): self.handle_live(f, i))

        async def youtube(channel_id: str, group: list[dict[str, Any]]) -> int:
            key = next((creds[int(a["guild_id"])] for a in group if creds[int(a["guild_id"])].youtube_api), Creds())
            async with self._sem:
                try:
                    _title, items = await self.fetcher.youtube_feed(channel_id)
                    seen_all = set().union(*({s for s in _load_seen(a) if not s.startswith("u:")} for a in group))
                    ask = [i.item_id for i in items if i.item_id not in seen_all]
                    try:
                        kinds = await self.fetcher.youtube_kinds(key, ask) if ask else {}
                    except StreamError:
                        kinds = {}  # bad / exhausted key: still post, just without live detection
                except StreamError as exc:
                    await fail(group, exc)
                    return 0
            n = 0
            for a in group:
                await self.bot.db.set_stream_state(a["id"], last_checked=now, last_error=None)
                n += await self._guarded(a, lambda f: self.handle_items(f, items, kinds))
            return n

        async def tiktok(username: str, group: list[dict[str, Any]]) -> int:
            async with self._sem:
                try:
                    info = await self.fetcher.tiktok_live(username)
                except StreamError as exc:
                    await fail(group, exc)
                    return 0
            feeds: dict[str, list[FeedItem] | StreamError] = {}
            for template in {creds[int(a["guild_id"])].tiktok_rss for a in group if a.get("notify_videos")} - {""}:
                async with self._sem:
                    try:
                        feeds[template] = await self.fetcher.tiktok_feed(template, username)
                    except StreamError as exc:
                        feeds[template] = exc
            n = 0
            for a in group:
                feed = feeds.get(creds[int(a["guild_id"])].tiktok_rss)
                await self.bot.db.set_stream_state(a["id"], last_checked=now, last_error=(
                    f"TikTok RSS: {feed}"[:300] if isinstance(feed, StreamError) else None))
                n += await self._guarded(a, lambda f: self.handle_live(f, info))
                if feed is not None and not isinstance(feed, StreamError):
                    n += await self._guarded(a, lambda f, items=feed: self.handle_items(f, items, {}))
            return n

        async def posts(platform: str, account: str, group: list[dict[str, Any]]) -> int:
            async with self._sem:
                try:
                    _title, items = await self.fetcher.feed(platform, account)
                except StreamError as exc:
                    await fail(group, exc)
                    return 0
            n = 0
            for a in group:
                await self.bot.db.set_stream_state(a["id"], last_checked=now, last_error=None)
                n += await self._guarded(a, lambda f: self.handle_items(f, items, {}))
            return n

        jobs = [youtube(cid, g) for cid, g in by_platform["youtube"].items()]
        jobs += [tiktok(user, g) for user, g in by_platform["tiktok"].items()]
        jobs += [posts(p, acc, g) for p in FEED_PLATFORMS for acc, g in by_platform[p].items()]
        for result in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(result, Exception):
                logger.warning("Stream ellenőrzés hiba: %r", result)
            else:
                posted += result
        return posted

    @tasks.loop(minutes=2)
    async def check_loop(self) -> None:
        try:
            alerts = [a for a in await self.bot.db.list_stream_alerts() if running(self.bot, "social")]
            if alerts:
                await self.check_alerts(alerts)
        except Exception:  # noqa: BLE001 - the loop must survive anything
            logger.exception("Stream értesítő ciklus hiba")

    @check_loop.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ slash commands
    stream = app_commands.Group(name="social", description="Twitch, YouTube, TikTok, Bluesky, Reddit, GitHub és RSS értesítők",
                                guild_only=True, default_permissions=discord.Permissions(manage_guild=True))

    async def _lang(self, interaction: discord.Interaction) -> str:
        return await self.bot.db.get_language(interaction.guild_id)

    @staticmethod
    def _can_manage(interaction: discord.Interaction) -> bool:
        perms = getattr(interaction.user, "guild_permissions", None)
        return bool(interaction.guild and (interaction.user.id == interaction.guild.owner_id
                                           or (perms and (perms.manage_guild or perms.administrator))))

    async def alert_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
        if not interaction.guild_id:
            return []
        rows = await self.bot.db.list_stream_alerts(interaction.guild_id)
        current = current.lower()
        out = []
        for r in rows:
            label = f"#{r['id']} · {PLATFORM_NAMES[r['platform']]} · {r['display_name']}"
            if current in label.lower():
                out.append(app_commands.Choice(name=label[:100], value=int(r["id"])))
        return out[:25]

    @stream.command(name="add", description="Értesítő egy csatorna élő adásairól, új videóiról vagy bejegyzéseiről.")
    @app_commands.describe(platform="Melyik platform", account="Csatorna neve vagy linkje (pl. @blackhu)",
                           channel="Ide kerülnek az értesítések", role="Ezt a rangot pingeli (opcionális)",
                           message="Saját szöveg: {streamer} {title} {game} {url} {platform} {role}")
    @app_commands.choices(platform=[app_commands.Choice(name=PLATFORM_NAMES[p], value=p) for p in PLATFORMS])
    async def stream_add(self, interaction: discord.Interaction, platform: app_commands.Choice[str], account: str,
                         channel: discord.TextChannel, role: discord.Role | None = None,
                         message: app_commands.Range[str, 1, MAX_MESSAGE] | None = None) -> None:
        lang = await self._lang(interaction)
        if not self._can_manage(interaction):
            await interaction.response.send_message(embed=error_embed(tx(lang, "no_perm"), tx(lang, "need_manage")),
                                                    ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        values = {"channel_id": channel.id, "role_id": role.id if role else None,
                  "live_message": message, "video_message": message}
        try:
            row, warning, posted = await self.create_alert(interaction.guild, platform.value, account, values,
                                                           interaction.user.id)
        except (StreamError, ValueError) as exc:
            await interaction.followup.send(embed=error_embed(tx(lang, "bad_channel") if isinstance(exc, DestinationError)
                                                              else "Hiba" if lang == "hu" else "Error", str(exc)),
                                            ephemeral=True)
            return
        videos_ok = platform.value != "tiktok" or (await self.creds_for(interaction.guild_id)).tiktok_videos
        body = tx(lang, "added_body", platform=platform.name, name=row["display_name"],
                  url=channel_url(row["platform"], row["account"]), ch=channel.mention,
                  role=f"\nPing: {role.mention}" if role else "",
                  live=tx(lang, "yes"), videos=tx(lang, "yes") if videos_ok else tx(lang, "videos_na"),
                  m=Config.STREAM_CHECK_MINUTES)
        if posted:
            body += tx(lang, "now_live")
        if warning:
            body += f"\n\n⚠️ {warning}"
        await interaction.followup.send(embed=success_embed(f"{tx(lang, 'added')} (#{row['id']})", body), ephemeral=True)

    @stream.command(name="remove", description="Értesítő törlése.")
    @app_commands.describe(alert="Melyik értesítő")
    @app_commands.autocomplete(alert=alert_autocomplete)
    async def stream_remove(self, interaction: discord.Interaction, alert: int) -> None:
        lang = await self._lang(interaction)
        if not self._can_manage(interaction):
            await interaction.response.send_message(embed=error_embed(tx(lang, "no_perm"), tx(lang, "need_manage")),
                                                    ephemeral=True)
            return
        row = await self.bot.db.get_stream_alert(interaction.guild_id, alert)
        if not row or not await self.bot.db.delete_stream_alert(interaction.guild_id, alert):
            await interaction.response.send_message(embed=error_embed("❌", tx(lang, "not_found")), ephemeral=True)
            return
        await interaction.response.send_message(embed=success_embed(
            tx(lang, "removed"), f"#{row['id']} · {PLATFORM_NAMES[row['platform']]} · {row['display_name']}"),
            ephemeral=True)

    @stream.command(name="list", description="A szerver értesítőinek listája.")
    async def stream_list(self, interaction: discord.Interaction) -> None:
        lang = await self._lang(interaction)
        rows = await self.bot.db.list_stream_alerts(interaction.guild_id)
        if not rows:
            await interaction.response.send_message(embed=info_embed(tx(lang, "list_title"), tx(lang, "empty")),
                                                    ephemeral=True)
            return
        lines = []
        for r in rows:
            state = "🔴" if r.get("live_message_id") else ("⚠️" if r.get("last_error") else "🟢")
            if not r.get("enabled"):
                state = "⏸️"
            role = f" · <@&{r['role_id']}>" if r.get("role_id") and r["role_id"] != interaction.guild_id else (
                " · @everyone" if r.get("role_id") else "")
            lines.append(f"{state} **#{r['id']}** {PLATFORM_NAMES[r['platform']]} · "
                         f"[{r['display_name']}]({channel_url(r['platform'], r['account'])}) → <#{r['channel_id']}>{role}")
            if r.get("last_error"):
                lines.append(f"  ↳ `{r['last_error'][:120]}`")
        limit = await self.limit_for(interaction.guild_id)
        embed = info_embed(tx(lang, "list_title"), "\n".join(lines)[:4000])
        embed.set_footer(text=f"{len(rows)} / {limit}")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @stream.command(name="test", description="Minta értesítő küldése a beállított csatornába (ping nélkül).")
    @app_commands.describe(alert="Melyik értesítő")
    @app_commands.autocomplete(alert=alert_autocomplete)
    async def stream_test(self, interaction: discord.Interaction, alert: int) -> None:
        lang = await self._lang(interaction)
        if not self._can_manage(interaction):
            await interaction.response.send_message(embed=error_embed(tx(lang, "no_perm"), tx(lang, "need_manage")),
                                                    ephemeral=True)
            return
        row = await self.bot.db.get_stream_alert(interaction.guild_id, alert)
        if not row:
            await interaction.response.send_message(embed=error_embed("❌", tx(lang, "not_found")), ephemeral=True)
            return
        try:
            channel = await self.send_test(interaction.guild, row)
        except (DestinationError, discord.HTTPException) as exc:
            await interaction.response.send_message(embed=error_embed(tx(lang, "bad_channel"), str(exc)), ephemeral=True)
            return
        await interaction.response.send_message(embed=success_embed("✅", tx(lang, "test_sent", ch=channel.mention)),
                                                ephemeral=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(StreamAlertsCog(bot))
