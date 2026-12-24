"""/nameday: today's names, search, and a daily message that greets members with that name."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.cogs.birthdays import zone
from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import cards, extras, namedays as nd

logger = logging.getLogger("bot.namedays")
TEXT = speaker({
    "title": ("🌼 Today's name day", "🌼 Mai névnap", "🌼 Heutiger Namenstag", "🌼 今日の聖名祝日"),
    "today": ("**{day}**: {names}", "**{day}** {names}", "**{day}**: {names}", "**{day}**: {names}"),
    "none": ("Nobody has a name day on this day.", "Ezen a napon nincs névnap.", "An diesem Tag gibt es keinen Namenstag.", "この日の聖名祝日はありません。"),
    "tomorrow": ("Tomorrow: {names}", "Holnap: {names}", "Morgen: {names}", "明日: {names}"),
    "greet": ("Happy name day, {who}! 🎉", "Boldog névnapot, {who}! 🎉", "Alles Gute zum Namenstag, {who}! 🎉", "{who} さん、聖名祝日おめでとうございます！ 🎉"),
    "found": ("🌼 Name days of **{name}**", "🌼 **{name}** névnapjai", "🌼 Namenstage von **{name}**", "🌼 **{name}** の聖名祝日"),
    "in": ("{day} · in {n} days", "{day} · {n} nap múlva", "{day} · in {n} Tagen", "{day} · あと {n} 日"),
    "now": ("{day} · **today** 🎉", "{day} · **ma** 🎉", "{day} · **heute** 🎉", "{day} · **今日** 🎉"),
    "unknown": ("I can't find **{name}** in the {cal} calendar.", "Ezt a nevet nem találom a naptárban ({cal}): **{name}**.", "**{name}** steht nicht im Kalender ({cal}).", "カレンダー（{cal}）に **{name}** は見つかりません。"),
    "saved": ("🌼 Saved: **{name}**. Your next name day: {day}", "🌼 Elmentve: **{name}**. A következő névnapod: {day}", "🌼 Gespeichert: **{name}**. Dein nächster Namenstag: {day}", "🌼 **{name}** を保存しました。次の聖名祝日: {day}"),
    "removed": ("Your name was removed.", "A neved törölve.", "Dein Name wurde gelöscht.", "名前を削除しました。"),
    "manage": ("You need the Manage Server permission.", "Ehhez Szerver kezelése jogosultság kell.", "Dafür brauchst du das Recht „Server verwalten“.", "「サーバー管理」権限が必要です。"),
    "set": ("✅ The name day message goes to {channel} every day at {hour}:00.", "✅ A névnapi üzenet minden nap {hour}:00-kor megy ide: {channel}", "✅ Die Namenstags-Nachricht kommt täglich um {hour}:00 Uhr in {channel}.", "✅ 毎日 {hour}:00 に {channel} へ投稿します。"),
    "off": ("Name day messages are off.", "A névnapi üzenet kikapcsolva.", "Namenstags-Nachrichten sind aus.", "聖名祝日の投稿をオフにしました。"),
})


def text(cfg: dict[str, Any], lang: str, today: date, members: list[discord.Member], server: str) -> str:
    """The daily message; the server can write its own."""
    names, who = ", ".join(nd.names(today, cfg["nameday_calendar"])), ", ".join(m.mention for m in members[:40])
    own = (cfg["nameday_message"] or "").strip()
    if own:
        for key, value in {"names": names or "-", "date": nd.show(today, lang), "mentions": who, "server": server, "tomorrow": ", ".join(nd.names(today + timedelta(1), cfg["nameday_calendar"])) or "-"}.items():
            own = own.replace("{" + key + "}", value)
        return own[:2000]
    lines = [TEXT(lang, "today", day=nd.show(today, lang), names=names) if names else TEXT(lang, "none")]
    if who:
        lines.append(TEXT(lang, "greet", who=who))
    return "\n".join(lines)[:2000]


async def celebrating(db: Any, guild: discord.Guild, today: date, cal: str) -> list[discord.Member]:
    names = {n.casefold() for n in nd.names(today, cal)}
    if not names:
        return []
    found = [guild.get_member(r["user_id"]) for r in await db.nameday_users(guild.id) if r["name"].casefold() in names]
    return [m for m in found if m is not None]


async def compose(bot: Any, guild: discord.Guild, cfg: dict[str, Any], today: date, members: list[discord.Member], role: discord.Role | None, lang: str) -> dict[str, Any]:
    """The finished daily message."""
    ping = " ".join([*([role.mention] if role else []), *[m.mention for m in members[:40]]])
    card = discord.Embed(title=TEXT(lang, "title"), description=text(cfg, lang, today, members, guild.name), color=discord.Color.from_str(cards.look(cfg, "nameday")["color"]))
    message = await cards.build(cfg, cfg["nameday_format"], card, members[0] if members else None, guild, ping, bot.db, "nameday")
    if cfg["nameday_format"] == "embed":
        message["content"] = ping or None
    elif cfg["nameday_format"] == "text" and role:
        message["content"] = f"{role.mention}\n{message['content']}"[:2000]
    return message


async def run(bot: Any, guild: discord.Guild, cfg: dict[str, Any], today: date) -> bool:
    """Send today's message. False when there is nothing to send, or no place for it."""
    channel = guild.get_channel(int(cfg["nameday_channel_id"] or 0))
    if not isinstance(channel, discord.TextChannel):
        return False
    members = await celebrating(bot.db, guild, today, cfg["nameday_calendar"])
    if not nd.names(today, cfg["nameday_calendar"]) or cfg["nameday_quiet"] and not members:
        return False
    role = guild.get_role(int(cfg["nameday_role_id"] or 0))
    message = await compose(bot, guild, cfg, today, members, role, await bot.db.get_language(guild.id, channel.id))
    with literal():
        await channel.send(**message, allowed_mentions=discord.AllowedMentions(everyone=False, users=members, roles=[role] if role else False))
    return True


class NamedaysCog(commands.Cog, name="Névnapok"):
    """Névnapok, keresés és napi köszöntő."""

    nameday = app_commands.Group(name="nameday", description="Name days: today, search and a daily greeting.", guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.daily.start()

    async def cog_unload(self) -> None:
        self.daily.cancel()

    @tasks.loop(minutes=5)
    async def daily(self) -> None:
        now = datetime.now(zone())
        if not running(self.bot, "namedays"):
            return
        for gid in await self.bot.db.guilds_with("nameday_enabled"):
            guild = self.bot.get_guild(gid)
            if guild is None:
                continue
            cfg = await extras.load(self.bot.db, gid)
            if not cfg["nameday_enabled"] or now.hour < int(cfg["nameday_hour"]) or cfg["nameday_last"] == now.date().isoformat():
                continue
            await self.bot.db.update_extras(gid, nameday_last=now.date().isoformat())   # first: a failing channel must not be tried all day
            try:
                await run(self.bot, guild, cfg, now.date())
            except Exception:  # noqa: BLE001 - one server must not stop the others
                logger.exception("Névnapi üzenet hiba (guild=%d)", gid)

    @daily.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    async def base(self, interaction: discord.Interaction) -> tuple[str, str, date]:
        return await self.bot.db.get_language(interaction.guild_id), (await extras.load(self.bot.db, interaction.guild_id))["nameday_calendar"], datetime.now(zone()).date()

    async def reply(self, interaction: discord.Interaction, body: str, hidden: bool = False) -> None:
        with literal():
            await interaction.response.send_message(body[:2000], ephemeral=hidden, allowed_mentions=discord.AllowedMentions.none())

    @nameday.command(name="today", description="Whose name day is it today?")
    async def today(self, interaction: discord.Interaction) -> None:
        lang, cal, day = await self.base(interaction)
        found = nd.names(day, cal)
        lines = [TEXT(lang, "today", day=nd.show(day, lang), names=", ".join(found)) if found else TEXT(lang, "none")]
        members = await celebrating(self.bot.db, interaction.guild, day, cal) if interaction.guild else []
        if members:
            lines.append(TEXT(lang, "greet", who=", ".join(m.mention for m in members[:40])))
        card = discord.Embed(title=TEXT(lang, "title"), description="\n".join(lines), color=0x8B7CFF)
        card.set_footer(text=TEXT(lang, "tomorrow", names=", ".join(nd.names(day + timedelta(1), cal)) or "-"))
        with literal():
            await interaction.response.send_message(embed=card)

    @nameday.command(name="find", description="When is the name day of a name?")
    @app_commands.describe(name="A first name")
    async def search(self, interaction: discord.Interaction, name: app_commands.Range[str, 2, 40]) -> None:
        lang, cal, today = await self.base(interaction)
        days, shown = nd.search(name, today, cal), discord.utils.escape_markdown(name.strip())
        if not days:
            await self.reply(interaction, "❌ " + TEXT(lang, "unknown", name=shown, cal=nd.CALENDARS[cal]), True)
            return
        lines = [TEXT(lang, "now" if d == today else "in", day=nd.show(d, lang), n=(d - today).days) for d in days[:12]]
        await self.reply(interaction, TEXT(lang, "found", name=shown) + "\n" + "\n".join(f"• {x}" for x in lines))

    @nameday.command(name="set", description="Save your name, so the server can greet you on your name day.")
    @app_commands.describe(name="Your first name")
    async def set(self, interaction: discord.Interaction, name: app_commands.Range[str, 2, 40]) -> None:
        lang, cal, today = await self.base(interaction)
        days, shown = nd.search(name, today, cal), discord.utils.escape_markdown(name.strip())
        if not days:
            await self.reply(interaction, "❌ " + TEXT(lang, "unknown", name=shown, cal=nd.CALENDARS[cal]), True)
            return
        saved = next(n for n in nd.names(days[0], cal) if nd.fold(n) == nd.fold(name))
        await self.bot.db.set_nameday(interaction.guild_id, interaction.user.id, saved)
        await self.reply(interaction, TEXT(lang, "saved", name=saved, day=nd.show(days[0], lang)), True)

    @nameday.command(name="remove", description="Delete your saved name.")
    async def remove(self, interaction: discord.Interaction) -> None:
        await self.bot.db.set_nameday(interaction.guild_id, interaction.user.id, None)
        await self.reply(interaction, TEXT(await self.bot.db.get_language(interaction.guild_id), "removed"), True)

    @nameday.command(name="setup", description="Daily name day message on this server (Manage Server).")
    @app_commands.describe(channel="Where should it be posted?", hour="At which hour? (0-23)", calendar="Which country's calendar?", enabled="On or off")
    @app_commands.choices(calendar=[app_commands.Choice(name=n, value=v) for v, n in nd.CALENDARS.items()])
    async def setup_command(self, interaction: discord.Interaction, channel: discord.TextChannel, hour: app_commands.Range[int, 0, 23] = 8, calendar: app_commands.Choice[str] | None = None, enabled: bool = True) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        if not interaction.user.guild_permissions.manage_guild:
            await self.reply(interaction, "❌ " + TEXT(lang, "manage"), True)
            return
        await self.bot.db.update_extras(interaction.guild_id, nameday_enabled=int(enabled), nameday_channel_id=channel.id, nameday_hour=hour, **({"nameday_calendar": calendar.value} if calendar else {}))
        await self.reply(interaction, TEXT(lang, "set", channel=channel.mention, hour=hour) if enabled else TEXT(lang, "off"), True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(NamedaysCog(bot))
