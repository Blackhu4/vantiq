"""
Birthdays: members save their birthday (month + day only, never the year); on the day the bot
posts a greeting and can give a birthday role for the day.

/birthday set <month> <day>   - everyone
/birthday remove              - everyone
/birthday list                - everyone (upcoming birthdays)
/birthday setup <channel> [role] [message] - Manage Server; the rest is in /settings

The greeting goes out once a day at BIRTHDAY_HOUR in BIRTHDAY_TIMEZONE (default 8:00 Europe/Budapest).
Feb 29 birthdays are celebrated on Feb 28 in non-leap years.
"""

from __future__ import annotations

import calendar
import logging
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.utils import error_embed, info_embed, success_embed
from bot.services import cards, extras
from config import Config

logger = logging.getLogger("bot.birthdays")

MONTHS_HU = ["január", "február", "március", "április", "május", "június", "július", "augusztus",
             "szeptember", "október", "november", "december"]
MONTHS_EN = list(calendar.month_name)[1:]
DEFAULT_MESSAGE = {
    "hu": "🎉 Boldog születésnapot, {mentions}! 🎂 Az egész {server} veled ünnepel!",
    "en": "🎉 Happy birthday, {mentions}! 🎂 Everyone at {server} is celebrating with you!",
}


def zone() -> Any:
    try:
        return ZoneInfo(Config.BIRTHDAY_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        # Windows without the tzdata package: fall back to UTC instead of crashing
        return timezone.utc


def valid_day(month: int, day: int) -> bool:
    return 1 <= month <= 12 and 1 <= day <= calendar.monthrange(2024, month)[1]  # 2024: leap year, allows Feb 29


def celebrated_dates(today: date) -> list[tuple[int, int]]:
    dates = [(today.month, today.day)]
    if today.month == 2 and today.day == 28 and not calendar.isleap(today.year):
        dates.append((2, 29))
    return dates


def format_day(month: int, day: int, lang: str) -> str:
    return f"{MONTHS_HU[month - 1]} {day}." if lang == "hu" else f"{MONTHS_EN[month - 1]} {day}"


def days_until(month: int, day: int, today: date) -> int:
    year = today.year
    for y in (year, year + 1, year + 2):
        d = min(day, calendar.monthrange(y, month)[1])
        target = date(y, month, d)
        if target >= today:
            return (target - today).days
    return 366


def render_greeting(template: str | None, lang: str, mentions: list[str], server: str) -> str:
    text = (template or "").strip() or DEFAULT_MESSAGE.get(lang, DEFAULT_MESSAGE["en"])
    joined = ", ".join(mentions[:-1]) + (" és " if lang == "hu" else " and ") + mentions[-1] \
        if len(mentions) > 1 else (mentions[0] if mentions else "")
    for key, value in (("mentions", joined), ("server", server), ("count", str(len(mentions)))):
        text = text.replace("{" + key + "}", value)
    if "{mentions}" not in (template or "{mentions}") and joined not in text:
        text = f"{joined} {text}"
    return text[:2000]


class BirthdaysCog(commands.Cog, name="Születésnapok"):
    """Születésnapok mentése, köszöntés és napi születésnapos rang."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        if not self.daily.is_running():
            self.daily.start()

    async def cog_unload(self) -> None:
        self.daily.cancel()

    async def compose(self, guild: discord.Guild, members: list[discord.Member], settings: dict[str, Any], cfg: dict[str, Any], lang: str) -> dict[str, Any]:
        """The finished greeting."""
        text, mentions = render_greeting(settings.get("message"), lang, [m.mention for m in members], guild.name), " ".join(m.mention for m in members)[:2000]
        if cfg["birthday_format"] == "image":
            title = {"hu": "Boldog születésnapot!", "de": "Alles Gute zum Geburtstag!", "ja": "お誕生日おめでとう！"}.get(lang, "Happy birthday!")
            return await cards.build(cfg, "image", discord.Embed(title=title, description=text), members[0], guild, mentions, self.bot.db, "birthday")
        if cfg["birthday_format"] == "embed":
            return {"content": mentions, "embed": discord.Embed(description=text, color=discord.Color.from_str(cards.look(cfg, "birthday")["color"]))}
        return {"content": text}

    # ------------------------------------------------------------------ daily job
    async def run_guild(self, settings: dict[str, Any], today: date) -> int:
        """Greet today's birthdays in one guild and move the birthday role. Returns members greeted."""
        guild = self.bot.get_guild(int(settings["guild_id"]))
        if guild is None:
            return 0
        lang = await self.bot.db.get_language(guild.id, int(settings.get("channel_id") or 0) or None)
        rows = await self.bot.db.birthdays_on(guild.id, celebrated_dates(today))
        members = [m for m in (guild.get_member(int(r["user_id"])) for r in rows) if m is not None and not m.bot]
        await self.bot.db.update_birthday_settings(guild.id, last_run=today.isoformat())

        role = guild.get_role(int(settings["role_id"])) if settings.get("role_id") else None
        me = guild.me
        if role is not None and me is not None and me.guild_permissions.manage_roles and role < me.top_role:
            today_ids = {m.id for m in members}
            for holder in list(role.members):
                if holder.id not in today_ids:
                    try:
                        await holder.remove_roles(role, reason="Születésnap vége / birthday over")
                    except discord.HTTPException:
                        pass
            for member in members:
                if role not in member.roles:
                    try:
                        await member.add_roles(role, reason="Születésnap / birthday")
                    except discord.HTTPException:
                        pass

        if not members or not settings.get("channel_id"):
            return len(members)
        channel = guild.get_channel(int(settings["channel_id"]))
        if not isinstance(channel, discord.TextChannel):
            return len(members)
        message = await self.compose(guild, members, settings, await extras.load(self.bot.db, guild.id), lang)
        try:
            await channel.send(**message, allowed_mentions=discord.AllowedMentions(users=members, roles=False, everyone=False))
        except discord.HTTPException as exc:
            logger.warning("Születésnapi köszöntő sikertelen (guild=%s): %s", guild.id, exc)
        return len(members)

    @tasks.loop(minutes=10)
    async def daily(self) -> None:
        now = datetime.now(zone())
        if now.hour < Config.BIRTHDAY_HOUR:
            return
        today = now.date()
        try:
            for settings in await self.bot.db.list_birthday_settings():
                if settings.get("last_run") == today.isoformat() or not running(self.bot, "birthdays"):
                    continue
                try:
                    await self.run_guild(settings, today)
                except Exception:  # noqa: BLE001 - one guild must not stop the others
                    logger.exception("Születésnap hiba (guild=%s)", settings.get("guild_id"))
        except Exception:  # noqa: BLE001
            logger.exception("Születésnap ciklus hiba")

    @daily.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    # ------------------------------------------------------------------ commands
    birthday = app_commands.Group(name="birthday", description="Születésnapok", guild_only=True)

    @birthday.command(name="set", description="Add meg a születésnapodat (csak hónap és nap).")
    @app_commands.describe(month="Hónap (1-12)", day="Nap (1-31)")
    async def birthday_set(self, interaction: discord.Interaction, month: app_commands.Range[int, 1, 12],
                           day: app_commands.Range[int, 1, 31]) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        if not valid_day(month, day):
            await interaction.response.send_message(embed=error_embed(
                "Hibás dátum" if lang == "hu" else "Invalid date",
                "Ilyen nap nincs abban a hónapban." if lang == "hu" else "That month has no such day."), ephemeral=True)
            return
        await self.bot.db.set_birthday(interaction.guild_id, interaction.user.id, month, day)
        settings = await self.bot.db.get_birthday_settings(interaction.guild_id)
        note = "" if settings.get("enabled") else ("\n\nℹ️ A köszöntő még nincs bekapcsolva ezen a szerveren." if lang == "hu"
                                                   else "\n\nℹ️ Birthday greetings are not enabled on this server yet.")
        await interaction.response.send_message(embed=success_embed(
            "Elmentve 🎂" if lang == "hu" else "Saved 🎂",
            (f"Születésnapod: **{format_day(month, day, lang)}**" if lang == "hu"
             else f"Your birthday: **{format_day(month, day, lang)}**") + note), ephemeral=True)

    @birthday.command(name="remove", description="A születésnapod törlése erről a szerverről.")
    async def birthday_remove(self, interaction: discord.Interaction) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        removed = await self.bot.db.delete_birthday(interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(embed=success_embed(
            "Törölve" if lang == "hu" else "Removed",
            ("A születésnapod törölve." if lang == "hu" else "Your birthday was removed.") if removed
            else ("Nem volt elmentve születésnapod." if lang == "hu" else "You had no birthday saved.")), ephemeral=True)

    @birthday.command(name="list", description="A következő születésnapok a szerveren.")
    async def birthday_list(self, interaction: discord.Interaction) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        today = datetime.now(zone()).date()
        rows = []
        for r in await self.bot.db.list_birthdays(interaction.guild_id):
            member = interaction.guild.get_member(int(r["user_id"]))
            if member is not None:
                rows.append((days_until(r["month"], r["day"], today), r, member))
        rows.sort(key=lambda x: x[0])
        if not rows:
            await interaction.response.send_message(embed=info_embed(
                "🎂 Születésnapok" if lang == "hu" else "🎂 Birthdays",
                "Még senki nem adta meg. Használd: `/birthday set`" if lang == "hu"
                else "Nobody has added one yet. Use `/birthday set`"), ephemeral=True)
            return
        lines = []
        for days, r, member in rows[:15]:
            when = ("**ma!** 🎉" if lang == "hu" else "**today!** 🎉") if days == 0 else (
                f"{days} nap múlva" if lang == "hu" else f"in {days} days")
            lines.append(f"• {member.mention} - {format_day(r['month'], r['day'], lang)} ({when})")
        await interaction.response.send_message(embed=info_embed(
            "🎂 Következő születésnapok" if lang == "hu" else "🎂 Upcoming birthdays", "\n".join(lines)),
            allowed_mentions=discord.AllowedMentions.none())

    @birthday.command(name="setup", description="Születésnapi köszöntő beállítása (Szerver kezelése jog).")
    @app_commands.describe(channel="Ide kerül a köszöntő", role="Születésnapos rang a nap végéig (opcionális)",
                           message="Saját szöveg: {mentions} {server} {count}", enabled="Bekapcsolva (alap: igen)")
    async def birthday_setup(self, interaction: discord.Interaction, channel: discord.TextChannel,
                             role: discord.Role | None = None,
                             message: app_commands.Range[str, 1, 1000] | None = None, enabled: bool = True) -> None:
        lang = await self.bot.db.get_language(interaction.guild_id)
        perms = getattr(interaction.user, "guild_permissions", None)
        if not perms or not (perms.manage_guild or perms.administrator):
            await interaction.response.send_message(embed=error_embed(
                "Nincs jogosultság" if lang == "hu" else "Missing permission",
                "Szerver kezelése jogosultság kell." if lang == "hu" else "You need the Manage Server permission."),
                ephemeral=True)
            return
        me = interaction.guild.me
        above = role is not None and interaction.guild.owner_id != interaction.user.id and role >= getattr(interaction.user, "top_role", me.top_role)
        if role is not None and (above or role.managed or role.is_default() or role >= me.top_role):
            await interaction.response.send_message(embed=error_embed(
                "Nem használható rang" if lang == "hu" else "Unusable role",
                "A rangnak a bot és a te legmagasabb rangod alatt kell lennie." if lang == "hu"
                else "The role must be below the bot's and your own highest role."), ephemeral=True)
            return
        updates: dict[str, Any] = {"enabled": int(enabled), "channel_id": channel.id,
                                   "role_id": role.id if role else None}
        if message is not None:
            updates["message"] = message
        await self.bot.db.update_birthday_settings(interaction.guild_id, **updates)
        hour = f"{Config.BIRTHDAY_HOUR}:00 ({Config.BIRTHDAY_TIMEZONE})"
        await interaction.response.send_message(embed=success_embed(
            "Születésnapok beállítva" if lang == "hu" else "Birthdays configured",
            (f"Köszöntő: {channel.mention} · minden nap {hour}" + (f"\nRang: {role.mention}" if role else "")
             + f"\nÁllapot: **{'bekapcsolva' if enabled else 'kikapcsolva'}**") if lang == "hu" else
            (f"Greetings: {channel.mention} · daily at {hour}" + (f"\nRole: {role.mention}" if role else "")
             + f"\nStatus: **{'on' if enabled else 'off'}**")), ephemeral=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(BirthdaysCog(bot))
