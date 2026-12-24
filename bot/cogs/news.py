"""News: every channel can get its own topics from real newspapers, in the language of the server.

/alerts news add     a new news channel
/alerts news remove  stop one
/alerts news list    what runs where
/alerts news latest  today's headlines of one topic, for everybody
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import news, translator
from config import Config

logger = logging.getLogger("bot.news")
CHECK_MINUTES = 5
PATIENCE = 3        # rounds without a translation before the original goes out
WORDS = speaker({
    "manage": ("You need the Manage Server permission.", "Ehhez Szerver kezelése jogosultság kell.", "Dafür brauchst du das Recht „Server verwalten“.", "「サーバー管理」権限が必要です。"),
    "limit": ("You reached the limit ({n}).", "Elérted a limitet ({n}).", "Du hast das Limit erreicht ({n}).", "上限（{n}）に達しました。"),
    "perms": ("I can't write there. I need View Channel, Send Messages and Embed Links in {channel}.", "Oda nem tudok írni. Ezek a jogok kellenek itt: {channel}: Csatorna megtekintése, Üzenetek küldése, Linkek beágyazása.",
              "Dort kann ich nicht schreiben. In {channel} brauche ich Kanal ansehen, Nachrichten senden und Links einbetten.", "{channel} に投稿できません。チャンネルの表示、メッセージの送信、埋め込みリンクの権限が必要です。"),
    "added": ("✅ {topic} news go to {channel}.", "✅ {topic}: a hírek ide mennek: {channel}.",
              "✅ {topic}: Die Nachrichten gehen in {channel}.", "✅ {topic} のニュースを {channel} に投稿します。"),
    "gone": ("🗑️ News channel removed.", "🗑️ A hírcsatorna törölve.", "🗑️ Nachrichtenkanal entfernt.", "🗑️ ニュースチャンネルを削除しました。"),
    "missing": ("I can't find that.", "Ezt nem találom.", "Das finde ich nicht.", "見つかりません。"),
    "title": ("📰 News channels", "📰 Hírcsatornák", "📰 Nachrichtenkanäle", "📰 ニュースチャンネル"),
    "empty": ("No news channel yet. Add one with `/alerts news add`.", "Még nincs hírcsatorna. Az `/alerts news add` paranccsal adhatsz hozzá.",
              "Noch kein Nachrichtenkanal. Füge einen mit `/alerts news add` hinzu.", "ニュースチャンネルはまだありません。`/alerts news add` で追加できます。"),
    "down": ("The newspapers don't answer right now. Please try again later.", "Az újságok most nem válaszolnak. Próbáld újra később.", "Die Zeitungen antworten gerade nicht. Versuche es später noch einmal.", "新聞サイトが応答していません。後でもう一度お試しください。"),
})


def article_embed(a: news.Article, lang: str) -> discord.Embed:
    emoji, color, _ = news.CATEGORIES[a.category]
    out = discord.Embed(title=a.title[:256], url=a.url, description=a.summary or None, color=color, timestamp=a.published)
    out.set_author(name=f"{emoji} {a.source}"[:256])
    if a.image:
        out.set_image(url=a.image)
    out.set_footer(text=" · ".join([news.category(a.category, lang), *([news.TEXT(lang, "translated")] if a.translated else [])]))
    return out


def list_embed(articles: list[news.Article], lang: str) -> discord.Embed:
    lines = []
    for a in articles:
        when = f" · <t:{int(a.published.timestamp())}:R>" if a.published else ""
        title = a.title.replace("[", "(").replace("]", ")")
        lines.append(f"{news.CATEGORIES[a.category][0]} **[{title}]({a.url})**\n-# {a.source}{when}")
    out = discord.Embed(title=news.TEXT(lang, "list"), description="\n".join(lines)[:4096], color=news.CATEGORIES[articles[0].category][1] if articles else 0x3B82F6)
    if any(a.translated for a in articles):
        out.set_footer(text=news.TEXT(lang, "translated"))
    if articles and articles[0].image:
        out.set_thumbnail(url=articles[0].image)
    return out


def messages(articles: list[news.Article], cfg: dict[str, Any], lang: str, ping: str = "") -> list[dict[str, Any]]:
    """Arguments of ``send`` for one round."""
    if not articles:
        return []
    if cfg["style"] == "list":
        return [{"content": ping or None, "embed": list_embed(articles, lang)}]
    out = []
    for i, a in enumerate(articles):
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label=news.TEXT(lang, "read"), url=a.url[:512]))
        out.append({"content": ping if ping and i == 0 else None, "embed": article_embed(a, lang), "view": view})
    return out


class NewsCog(commands.Cog, name="Hírek"):
    """Friss hírek választott témákban, a szerver nyelvén."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot
        self.locks: dict[int, asyncio.Lock] = {}

    async def cog_load(self) -> None:
        self.check.start()

    async def cog_unload(self) -> None:
        self.check.cancel()

    async def limit(self, guild_id: int) -> int:
        return Config.MAX_NEWS

    async def localize(self, articles: list[news.Article], lang: str) -> bool:
        """Translate what is in another language. False when no service answered."""
        for a in articles:
            if a.translated or a.language == lang:
                continue
            source = a.language or "auto"   # the language of a server's own feed is not known
            title = await translator.translate(self.bot.session, a.title, source, lang)
            summary = await translator.translate(self.bot.session, a.summary, source, lang) if title and a.summary else ""
            if not title or summary is None:
                return False
            a.title, a.summary, a.translated = title, summary, title != a.title
        return True

    @staticmethod
    def _copy(a: news.Article) -> news.Article:
        return news.Article(**{**a.__dict__})   # the originals are shared by every server

    async def run(self, row: dict[str, Any]) -> int:
        """One round of one news channel. Returns the number of articles posted."""
        async with self.locks.setdefault(int(row["id"]), asyncio.Lock()):
            row = await self.bot.db.get_news_feed(int(row["guild_id"]), int(row["id"]))
            guild = self.bot.get_guild(int(row["guild_id"])) if row else None
            if not row or not row["enabled"] or guild is None:
                return 0
            db, cfg, now = self.bot.db, news.config(row), int(time.time())
            channel = guild.get_channel(int(row["channel_id"]))
            perms = channel.permissions_for(guild.me) if isinstance(channel, discord.TextChannel) else None
            if perms is None or not (perms.view_channel and perms.send_messages and perms.embed_links):
                await db.update_news_feed(row["id"], last_run=now, error="A bot nem tud írni ebbe a csatornába.")
                return 0
            articles, failed = await news.collect(self.bot, cfg)
            if not articles:
                await db.update_news_feed(row["id"], last_run=now, error="Egyik újság sem válaszolt." if failed else None)
                return 0
            seen = json.loads(row["seen"] or "[]")
            chosen = [self._copy(a) for a in news.pick(articles, set(seen), cfg)]
            lang, fails = await db.get_language(guild.id, channel.id), int(row["fails"])
            if chosen and cfg["language"] == "auto" and not await self.localize(chosen, lang):
                if fails + 1 < PATIENCE:
                    await db.update_news_feed(row["id"], last_run=now, fails=fails + 1, error="A fordító most nem elérhető, a bot később újra próbálja.")
                    return 0
                chosen = [self._copy(a) for a in news.pick(articles, set(seen), cfg)]
            role = guild.get_role(int(row["role_id"])) if row["role_id"] else None
            ping = ("@everyone" if role.is_default() else role.mention) if role else ""
            allowed = discord.AllowedMentions(everyone=bool(role and role.is_default()), users=False, roles=[role] if role and not role.is_default() else False)
            sent = 0
            try:
                with literal():
                    for message in messages(chosen, cfg, lang, ping):
                        await channel.send(**message, allowed_mentions=allowed)
                        sent += 1
            except discord.HTTPException as exc:
                logger.warning("Hír nem ment ki (guild=%s): %s", guild.id, exc)
                await db.update_news_feed(row["id"], last_run=now, error=f"Discord: {exc.text or exc}"[:200])
                if not sent:
                    return 0
            # What didn't fit counts as seen too: a channel should show today's news, not work through a queue.
            current = list(dict.fromkeys(a.key for a in articles))
            seen = [*current, *(k for k in seen if k not in set(current))][:max(news.SEEN, len(current))]
            await db.update_news_feed(row["id"], last_run=now, fails=0, seen=json.dumps(seen), error=("Nem válaszolt: " + ", ".join(sorted(set(failed))))[:200] if failed else None)
            return len(chosen) if cfg["style"] == "list" else sent

    @tasks.loop(minutes=CHECK_MINUTES)
    async def check(self) -> None:
        if not running(self.bot, "news"):
            return
        now = time.time()
        for row in await self.bot.db.list_news_feeds():
            # Two minutes of tolerance, so "every hour" doesn't become every 65 minutes.
            if not row["enabled"] or now - int(row["last_run"] or 0) < news.config(row)["every"] * 60 - 120:
                continue
            try:
                await self.run(row)
            except Exception:  # noqa: BLE001 - one server must not stop the others
                logger.exception("Hír hiba (guild=%s)", row["guild_id"])

    @check.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ commands
    group = app_commands.Group(name="news", description="Real news in your channels, by topic.", guild_only=True)
    TOPICS = [app_commands.Choice(name=names[0], value=cid) for cid, (_, _, names) in news.CATEGORIES.items()]

    async def say(self, interaction: discord.Interaction, text: str = "", hidden: bool = True, **more: Any) -> None:
        with literal():
            send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
            await send(text[:2000] or None, ephemeral=hidden, allowed_mentions=discord.AllowedMentions.none(), **more)

    async def manager(self, interaction: discord.Interaction) -> str | None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        if interaction.permissions.manage_guild or interaction.permissions.administrator:
            return lang
        await self.say(interaction, "❌ " + WORDS(lang, "manage"))
        return None

    async def feeds(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
        out = []
        for row in await self.bot.db.list_news_feeds(interaction.guild_id or 0):
            channel = interaction.guild.get_channel(int(row["channel_id"])) if interaction.guild else None
            label = f"#{channel.name if channel else '?'} · " + ", ".join(news.category(c, "en") for c in news.config(row)["categories"] if c in news.CATEGORIES)
            if current.lower() in label.lower():
                out.append(app_commands.Choice(name=label[:100], value=int(row["id"])))
        return out[:25]

    @group.command(name="add", description="Post news about a topic in a channel.")
    @app_commands.describe(topic="What about?", channel="Where should the news go?", role="Role to mention (optional)")
    @app_commands.choices(topic=TOPICS)
    async def add(self, interaction: discord.Interaction, topic: app_commands.Choice[str], channel: discord.TextChannel, role: discord.Role | None = None) -> None:
        lang = await self.manager(interaction)
        if lang is None:
            return
        most = await self.limit(interaction.guild_id)
        if len(await self.bot.db.list_news_feeds(interaction.guild_id)) >= most:
            await self.say(interaction, "❌ " + WORDS(lang, "limit", n=most))
            return
        perms = channel.permissions_for(interaction.guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            await self.say(interaction, "❌ " + WORDS(lang, "perms", channel=channel.mention))
            return
        await interaction.response.defer(ephemeral=True)
        fid = await self.bot.db.add_news_feed(interaction.guild_id, channel.id, role.id if role else None, json.dumps({"categories": [topic.value]}))
        await self.run({"id": fid, "guild_id": interaction.guild_id})
        await self.say(interaction, WORDS(lang, "added", topic=news.category(topic.value, lang), channel=channel.mention))

    @group.command(name="remove", description="Stop a news channel.")
    @app_commands.describe(feed="Which one?")
    @app_commands.autocomplete(feed=feeds)
    async def remove(self, interaction: discord.Interaction, feed: int) -> None:
        lang = await self.manager(interaction)
        if lang is not None:
            await self.say(interaction, WORDS(lang, "gone" if await self.bot.db.delete_news_feed(interaction.guild_id, feed) else "missing"))

    @group.command(name="list", description="The news channels of this server.")
    async def show(self, interaction: discord.Interaction) -> None:
        lang = await self.manager(interaction)
        if lang is None:
            return
        lines = []
        for row in await self.bot.db.list_news_feeds(interaction.guild_id):
            topics = ", ".join(f"{news.CATEGORIES[c][0]} {news.category(c, lang)}" for c in news.config(row)["categories"] if c in news.CATEGORIES)
            lines.append(f"{'🟢' if row['enabled'] else '⏸️'} <#{row['channel_id']}> · {topics or 'RSS'}")
        await self.say(interaction, embed=discord.Embed(title=WORDS(lang, "title"), description="\n".join(lines)[:4096] or WORDS(lang, "empty"), color=0x3B82F6))

    @group.command(name="latest", description="Today's headlines about a topic.")
    @app_commands.describe(topic="What about?")
    @app_commands.choices(topic=TOPICS)
    async def latest(self, interaction: discord.Interaction, topic: app_commands.Choice[str]) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        await interaction.response.defer()
        cfg = {**news.DEFAULTS, "categories": [topic.value], "max": 6, "style": "list"}
        found, _ = await news.collect(self.bot, cfg)
        chosen = [self._copy(a) for a in news.pick(found, set(), cfg)]
        if not chosen:
            await self.say(interaction, WORDS(lang, "down"), False)
            return
        await self.localize(chosen, lang)
        await self.say(interaction, hidden=False, embed=list_embed(chosen, lang))


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(NewsCog(bot))
