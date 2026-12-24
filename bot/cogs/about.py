"""/about - who the bot is, in numbers that members understand, plus its shards and credits."""
from __future__ import annotations

from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.everywhere import account_url
from bot.core.bot import CommunityBot
from bot.core.command_catalog import catalog
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.core.utils import ping_ms
from bot.services.app_icons import button, icon
from config import Config

TEXT = speaker({
    "about": ("About", "Bemutatkozás", "Über mich", "概要"),
    "usage": ("Most used commands", "Legtöbbet használt parancsok", "Meistgenutzte Befehle", "よく使われるコマンド"),
    "shards": ("Shards", "Shardok", "Shards", "シャード"),
    "credits": ("Credits", "Köszönet", "Danksagung", "クレジット"),
    "intro": ("One bot for your whole server: moderation, tickets, levels, economy, music, games and Minecraft. Everything can be set up with `/setup` and `/settings`.",
              "Egy bot az egész szerveredhez: moderáció, jegyek, szintek, gazdaság, zene, játékok és Minecraft. Mindent beállíthatsz a `/setup` és a `/settings` paranccsal.",
              "Ein Bot für deinen ganzen Server: Moderation, Tickets, Level, Wirtschaft, Musik, Spiele und Minecraft. Alles lässt sich mit `/setup` und `/settings` einstellen.",
              "サーバーに必要なものをひとつに：モデレーション、チケット、レベル、経済、音楽、ゲーム、Minecraft。設定は `/setup` と `/settings` で設定できます。"),
    "commands": ("Commands", "Parancsok", "Befehle", "コマンド"), "servers": ("Servers", "Szerverek", "Server", "サーバー"), "members": ("Members", "Tagok", "Mitglieder", "メンバー"),
    "ping": ("Response time", "Válaszidő", "Antwortzeit", "応答時間"), "since": ("Online since", "Fut", "Online seit", "起動"), "version": ("Version", "Verzió", "Version", "バージョン"),
    
    "times": ("{n} times", "{n} alkalommal", "{n}-mal", "{n} 回"), "nothing": ("No statistics yet.", "Még nincs statisztika.", "Noch keine Statistik.", "まだ統計がありません。"),
    "yours": ("your server is here", "a te szervered itt van", "dein Server ist hier", "このサーバー"),
    "made": ("Made by **{name}**", "Készítette: **{name}**", "Entwickelt von **{name}**", "開発：**{name}**"),
    "thanks": ("Vantiq is built with free tools and open data. Thank you to everybody behind them.", "A Vantiq ingyenes eszközökre és nyílt adatokra épül. Köszönet mindenkinek, aki ezeken dolgozik.",
               "Vantiq nutzt freie Werkzeuge und offene Daten. Danke an alle, die daran arbeiten.", "Vantiq は無料のツールとオープンデータで作られています。関わるすべての方に感謝します。"),
    "pick": ("Show something else", "Mutass mást", "Etwas anderes zeigen", "ほかの情報を見る"),
    "add": ("Add to server", "Hozzáadás", "Hinzufügen", "サーバーに追加"), "account": ("Add to my account", "Saját fiókhoz", "Zu meinem Konto", "自分のアカウントに追加"), "code": ("Source code", "Forráskód", "Quellcode", "ソースコード"), "help": ("Help server", "Segítség", "Hilfe-Server", "サポート"),
})
PAGES = (("about", "info"), ("usage", "chart"), ("shards", "dns"), ("credits", "heart"))
CREDITS = "Material Symbols · Google Sans Flex · JetBrains Mono · discord.py · FFmpeg · yt-dlp · Twemoji · mc-heads · Wiktionary"


async def body(bot: CommunityBot, page: str, lang: str, guild: Any) -> str:
    if page == "usage":
        rows = await bot.db.top_commands(10)
        return "\n".join(f"{n}. `/{r['name']}` - {TEXT(lang, 'times', n=format(r['uses'], ','))}" for n, r in enumerate(rows, 1)) or TEXT(lang, "nothing")
    if page == "shards":
        out = []
        for number in sorted(bot.shards) or [0]:
            here = [g for g in bot.guilds if g.shard_id == number]
            shard = bot.shards.get(number)
            wait = getattr(shard, "latency", 0) or 0
            ms = "-" if wait != wait or wait in (float("inf"), float("-inf")) else round(wait * 1000)
            mine = f" ({TEXT(lang, 'yours')})" if guild is not None and guild.shard_id == number else ""
            out.append(f"**Shard {number + 1}**{mine}\n-# {len(here):,} {TEXT(lang, 'servers').lower()} · {sum(g.member_count or 0 for g in here):,} {TEXT(lang, 'members').lower()} · {ms} ms")
        return "\n".join(out[:25])
    if page == "credits":
        name = Config.AUTHOR
        return f"{TEXT(lang, 'made', name=name)}\n{TEXT(lang, 'thanks')}\n-# {CREDITS}"
    ms = ping_ms(bot)
    rows = (("code", "commands", sum(1 for c in catalog(bot.tree) if not c["group"])), ("dns", "servers", f"{len(bot.guilds):,}"), ("users", "members", f"{sum(g.member_count or 0 for g in bot.guilds):,}"),
            ("pulse2", "ping", "-" if ms is None else f"{ms} ms"), ("timer", "since", f"<t:{int(bot.start_time.timestamp())}:R>"), ("bolt", "version", Config.BOT_VERSION))
    return TEXT(lang, "intro") + "\n\n" + "\n".join(f"{icon(picture)} {TEXT(lang, key)}: **{value}**" for picture, key, value in rows)


class _Pick(discord.ui.Select):
    def __init__(self, cog: AboutCog, lang: str, page: str, author_id: int) -> None:
        super().__init__(placeholder=TEXT(lang, "pick"), options=[discord.SelectOption(label=TEXT(lang, key), value=key, emoji=button(picture), default=key == page) for key, picture in PAGES])
        self.cog, self.lang, self.author_id = cog, lang, author_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id:
            with literal():
                await interaction.response.send_message(**await self.cog.card(self.lang, self.values[0], interaction), ephemeral=True)
            return
        with literal():
            await interaction.response.edit_message(**await self.cog.card(self.lang, self.values[0], interaction))


class AboutCog(commands.Cog, name="About"):
    """A bot bemutatkozása."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def card(self, lang: str, page: str, interaction: discord.Interaction) -> dict[str, Any]:
        me = self.bot.user
        name = (interaction.guild.me.display_name if interaction.guild and interaction.guild.me else None) or (me.display_name if me else "Vantiq")
        head = f"## {name}\n-# {TEXT(lang, page)}"
        text = await body(self.bot, page, lang, interaction.guild)
        links = [discord.ui.Button(label=TEXT(lang, "add"), url=f"{Config.DISCORD_WEB_BASE}/oauth2/authorize?client_id={me.id if me else 0}&permissions=8&scope=bot%20applications.commands")]
        if Config.USER_INSTALL and me:
            links.append(discord.ui.Button(label=TEXT(lang, "account"), url=account_url(me.id)))
        if Config.REPOSITORY.startswith("https://"):
            links.append(discord.ui.Button(label=TEXT(lang, "code"), url=Config.REPOSITORY))
        if Config.SUPPORT_URL.startswith("https://"):
            links.append(discord.ui.Button(label=TEXT(lang, "help"), url=Config.SUPPORT_URL))
        pick = _Pick(self, lang, page, interaction.user.id)
        if Config.is_custom_instance():
            view = discord.ui.View(timeout=600).add_item(pick)
            for link in links:
                view.add_item(link)
            return {"embed": discord.Embed(description=f"{head}\n\n{text}", color=Config.COLOR_PRIMARY), "view": view}
        layout = discord.ui.LayoutView(timeout=600)
        box = discord.ui.Container(accent_colour=Config.COLOR_PRIMARY)
        avatar = str(me.display_avatar.url) if me else ""
        box.add_item(discord.ui.Section(discord.ui.TextDisplay(head), accessory=discord.ui.Thumbnail(avatar)) if avatar.startswith("http") else discord.ui.TextDisplay(head))
        box.add_item(discord.ui.Separator()).add_item(discord.ui.TextDisplay(text[:3500])).add_item(discord.ui.Separator())
        box.add_item(discord.ui.ActionRow(pick)).add_item(discord.ui.ActionRow(*links))
        return {"view": layout.add_item(box)}

    @app_commands.command(name="about", description="Get to know the bot: numbers, shards and credits.")
    async def about(self, interaction: discord.Interaction) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        with literal():
            await interaction.response.send_message(**await self.card(lang, "about", interaction))


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(AboutCog(bot))
