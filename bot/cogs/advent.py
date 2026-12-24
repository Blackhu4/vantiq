"""
Advent calendar in Discord: /advent and the calendar message with its button. Every member gets a private calendar
with numbered doors to click; the rewards of each day are set on the dashboard (bot/services/advent.py).
"""

from __future__ import annotations

import io
import logging
import time
from datetime import datetime
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.reply_language import literal
from bot.services import advent as ad, extras
from config import Config

logger = logging.getLogger("bot.advent")
REMIND_HOUR = 9
COLOR = 0xE11D48

TEXT: dict[str, tuple[str, str, str, str]] = {   # en, hu, de, ja
    "title": ("Advent calendar", "Adventi naptár", "Adventskalender", "アドベントカレンダー"),
    "open_calendar": ("Open my calendar", "Naptáram megnyitása", "Meinen Kalender öffnen", "カレンダーを開く"),
    "website": ("On the website", "A weboldalon", "Auf der Website", "ウェブサイトで開く"),
    "intro": ("Press the button: you get your own calendar and choose the door yourself. A new door opens every day!",
              "Nyomd meg a gombot: kapsz egy saját naptárat, és te választod ki az ablakot. Minden nap új ablak nyílik!",
              "Drücke den Knopf: Du bekommst deinen eigenen Kalender und wählst das Türchen selbst. Jeden Tag öffnet sich ein neues!",
              "ボタンを押すと自分専用のカレンダーが届き、扉を自分で選べます。毎日新しい扉が開きます！"),
    "from": ("First door", "Első ablak", "Erstes Türchen", "最初の扉"),
    "last": ("Last door", "Utolsó ablak", "Letztes Türchen", "最後の扉"),
    "today": ("Today is door **{n}**. Good luck!", "Ma a(z) **{n}.** ablak nyílik. Sok szerencsét!", "Heute ist Türchen **{n}** dran. Viel Glück!", "今日は **{n}** 番の扉です。お楽しみに！"),
    "progress": ("You opened {a} of {b} doors", "{b} ablakból {a} nyitva", "{a} von {b} Türchen geöffnet", "{b} 枚中 {a} 枚を開きました"),
    "pick": ("Choose a door", "Válassz egy ablakot", "Wähle ein Türchen", "扉を選んでください"),
    "nothing": ("There is no door to open right now. Come back tomorrow!", "Most nincs nyitható ablak. Gyere vissza holnap!",
                "Gerade gibt es kein Türchen zum Öffnen. Komm morgen wieder!", "今開けられる扉はありません。また明日！"),
    "door": ("Door {n}", "{n}. ablak", "Türchen {n}", "{n} 番の扉"),
    "role": ("Role", "Rang", "Rolle", "ロール"),
    "role_failed": ("I couldn't give you this role. Please ask an admin.", "Ezt a rangot nem tudtam kiadni. Szólj egy adminnak.",
                    "Diese Rolle konnte ich nicht vergeben. Bitte frag einen Admin.", "このロールを付与できませんでした。管理者に連絡してください。"),
    "not_member": ("You are not a member of this server.", "Nem vagy tagja ennek a szervernek.", "Du bist kein Mitglied dieses Servers.", "このサーバーのメンバーではありません。"),
    "disabled": ("This server has no advent calendar right now.", "Ezen a szerveren most nincs adventi naptár.", "Auf diesem Server gibt es gerade keinen Adventskalender.",
                 "このサーバーには現在アドベントカレンダーがありません。"),
    "no_door": ("This door doesn't exist.", "Ez az ablak nem létezik.", "Dieses Türchen gibt es nicht.", "その扉は存在しません。"),
    "locked": ("This door can't be opened yet.", "Ez az ablak még nem nyitható ki.", "Dieses Türchen kann noch nicht geöffnet werden.", "この扉はまだ開けられません。"),
    "missed": ("This door has already closed.", "Ez az ablak már bezárult.", "Dieses Türchen ist schon geschlossen.", "この扉はもう閉まりました。"),
    "already": ("You have already opened this door.", "Ezt az ablakot már kinyitottad.", "Dieses Türchen hast du schon geöffnet.", "この扉はもう開けました。"),
    "not_yours": ("Open your own calendar with /advent.", "Nyisd meg a saját naptáradat a /advent paranccsal.", "Öffne deinen eigenen Kalender mit /advent.",
                  "/advent で自分のカレンダーを開いてください。"),
}


def say(lang: str, key: str, **values: Any) -> str:
    return TEXT[key][{"hu": 1, "de": 2, "ja": 3}.get(lang, 0)].format(**values)


def website(guild_id: int) -> str | None:
    return f"{Config.DASHBOARD_URL}/advent?server={guild_id}" if Config.DASHBOARD_URL.startswith("https://") else None


def gift_lines(gift: dict[str, Any], lang: str) -> str:
    lines = []
    if gift["coins"]:
        lines.append(f"**+{gift['coins']:,}** 🪙".replace(",", " "))
    if gift["xp"]:
        lines.append(f"**+{gift['xp']}** XP")
    if gift.get("role"):
        lines.append(f"🏷️ {say(lang, 'role')}: <@&{gift['role_id']}>" + (f"\n⚠️ {say(lang, 'role_failed')}" if gift.get("role_failed") else ""))
    if gift["text"]:
        lines.append(f"\n{gift['text']}")
    return "\n".join(lines)


class LaunchView(discord.ui.View):
    """The button under the public message. Persistent, so it also works after a restart."""

    def __init__(self, lang: str = "en", guild_id: int | None = None) -> None:
        super().__init__(timeout=None)
        self.open.label = say(lang, "open_calendar")
        link = website(guild_id) if guild_id else None
        if link:
            self.add_item(discord.ui.Button(label=say(lang, "website"), url=link, emoji="🌐"))

    @discord.ui.button(label="Open my calendar", emoji="🎁", style=discord.ButtonStyle.success, custom_id="advent:open")
    async def open(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        cog = interaction.client.get_cog("Advent")  # type: ignore[attr-defined]
        if isinstance(cog, AdventCog):
            await cog.show(interaction)


class DoorButton(discord.ui.Button):
    def __init__(self, door: dict[str, Any], row: int) -> None:
        state = door["state"]
        style = {"open": discord.ButtonStyle.success, "late": discord.ButtonStyle.primary, "opened": discord.ButtonStyle.secondary}.get(state, discord.ButtonStyle.secondary)
        emoji = {"open": "🎁", "late": "🎁", "opened": "✅", "locked": "🔒", "missed": "✖️"}[state]
        super().__init__(label=str(door["day"]), emoji=emoji, style=style, disabled=state not in ("open", "late"), row=row)
        self.day = door["day"]

    async def callback(self, interaction: discord.Interaction) -> None:
        assert isinstance(self.view, CalendarView)
        await self.view.cog.choose(interaction, self.day)


class DoorSelect(discord.ui.Select):
    """Calendars with more than 25 doors do not fit on Discord's buttons."""

    def __init__(self, doors: list[dict[str, Any]], lang: str) -> None:
        days = sorted(d["day"] for d in doors if d["state"] in ("open", "late"))[-25:]
        super().__init__(placeholder=say(lang, "pick"), options=[discord.SelectOption(label=say(lang, "door", n=d), value=str(d), emoji="🎁") for d in days])

    async def callback(self, interaction: discord.Interaction) -> None:
        assert isinstance(self.view, CalendarView)
        await self.view.cog.choose(interaction, int(self.values[0]))


class CalendarView(discord.ui.View):
    def __init__(self, cog: AdventCog, user_id: int, doors: list[dict[str, Any]], lang: str) -> None:
        super().__init__(timeout=840)   # a private message can be edited for 15 minutes
        self.cog, self.user_id, self.lang = cog, user_id, lang
        if len(doors) <= 25:
            for k, door in enumerate(doors):
                self.add_item(DoorButton(door, k // 5))
        elif any(d["state"] in ("open", "late") for d in doors):
            self.add_item(DoorSelect(doors, lang))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.user_id:
            return True
        await interaction.response.send_message(say(self.lang, "not_yours"), ephemeral=True)
        return False


class AdventCog(commands.Cog, name="Advent"):
    """Adventi naptár: a tagok maguk választják ki az ablakot, az ajándékokat az adminok állítják be."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(LaunchView())
        self.remind.start()

    async def cog_unload(self) -> None:
        self.remind.cancel()

    # ------------------------------------------------------------------ a member's own calendar
    async def _calendar(self, guild: discord.Guild, user_id: int, lang: str) -> tuple[discord.Embed, discord.File, CalendarView] | None:
        cal = ad.load(await self.bot.db.get_advent(guild.id))
        if not cal["enabled"]:
            return None
        claims = await self.bot.db.advent_claims(guild.id, user_id, cal["start"])
        doors = ad.member_view(cal, guild.id, ad.today(cal), claims)
        title, progress = cal["title"] or say(lang, "title"), say(lang, "progress", a=len(claims), b=cal["days"])
        image = await ad.picture(self.bot.db, guild.id, cal, doors, title, progress)
        hint = say(lang, "pick" if any(d["state"] in ("open", "late") for d in doors) else "nothing")
        embed = discord.Embed(title=f"🎄 {title}", description=f"**{progress}**\n{hint}", color=COLOR).set_image(url="attachment://calendar.jpg")
        return embed, discord.File(io.BytesIO(image), "calendar.jpg"), CalendarView(self, user_id, doors, lang)

    async def show(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        lang = await self.bot.db.get_language(interaction.guild.id)
        await interaction.response.defer(ephemeral=True, thinking=True)
        made = await self._calendar(interaction.guild, interaction.user.id, lang)
        if made is None:
            await interaction.followup.send(say(lang, "disabled"), ephemeral=True)
            return
        embed, file, view = made
        with literal():
            await interaction.followup.send(embed=embed, file=file, view=view, ephemeral=True)

    async def choose(self, interaction: discord.Interaction, day: int) -> None:
        """A door was clicked: pay, redraw the calendar and show what was behind it."""
        assert interaction.guild is not None
        guild, lang = interaction.guild, await self.bot.db.get_language(interaction.guild.id)
        await interaction.response.defer()
        try:
            gift = await ad.open_door(self.bot, interaction.user.id, guild.id, day)
        except ad.AdventError as exc:
            await interaction.followup.send(f"❌ {say(lang, str(exc))}", ephemeral=True)
            return
        made = await self._calendar(guild, interaction.user.id, lang)
        embeds, files = [], []
        if made is not None:
            embed, file, view = made
            embeds, files = [embed], [file]
        else:
            view = None
        reveal = discord.Embed(title=f"🎁 {say(lang, 'door', n=day)}", description=gift_lines(gift, lang), color=0xF5B841)
        media = await self.bot.db.get_media(guild.id, gift["image"]) if gift["image"] else None
        if media:
            name = f"door.{media['mime'].split('/')[1]}"
            files.append(discord.File(io.BytesIO(media["data"]), name))
            reveal.set_image(url=f"attachment://{name}")
        with literal():
            await interaction.edit_original_response(embeds=[*embeds, reveal], attachments=files, view=view)

    @app_commands.command(name="advent", description="Open your advent calendar and choose a door.")
    @app_commands.guild_only()
    async def advent(self, interaction: discord.Interaction) -> None:
        await self.show(interaction)

    # ------------------------------------------------------------------ the public message
    async def publish(self, guild: discord.Guild, channel: discord.TextChannel, ping: bool = False) -> discord.Message:
        """The calendar picture with the button. A new message replaces the previous one."""
        row = await self.bot.db.get_advent(guild.id)
        cal, lang = ad.load(row), await self.bot.db.get_language(guild.id)
        day = ad.today(cal)
        doors = ad.member_view(cal, guild.id, day, {})
        title = cal["title"] or say(lang, "title")
        image = await ad.picture(self.bot.db, guild.id, cal, doors, title, guild.name)
        current = next((d["day"] for d in doors if d["state"] == "open"), None)
        text = cal["text"] or say(lang, "intro")
        if current:
            text += f"\n\n{say(lang, 'today', n=current)}"
        elif day.isoformat() < cal["start"]:
            text += f"\n\n{say(lang, 'from')}: <t:{ad.stamp(cal)}:D> (<t:{ad.stamp(cal)}:R>)"
        embed = discord.Embed(title=f"🎄 {title}", description=text, color=COLOR).set_image(url="attachment://calendar.jpg")
        role = guild.get_role(int(cal["role_id"])) if ping and cal["role_id"] else None
        with literal():
            message = await channel.send(content=role.mention if role else None, embed=embed, file=discord.File(io.BytesIO(image), "calendar.jpg"),
                                         view=LaunchView(lang, guild.id), allowed_mentions=discord.AllowedMentions(roles=[role] if role else False, everyone=False, users=False))
        if row and row["message_id"]:
            old = guild.get_channel(row["channel_id"] or 0)
            if isinstance(old, discord.TextChannel):
                try:
                    await old.get_partial_message(row["message_id"]).delete()
                except discord.HTTPException:
                    pass
        await self.bot.db.set_advent_message(guild.id, channel.id, message.id, day.isoformat())
        return message

    @tasks.loop(minutes=10)
    async def remind(self) -> None:
        """After 9:00 in the calendar's own time zone, once a day while a door opens."""
        for row in await self.bot.db.list_advent():
            try:
                cal, guild = ad.load(row), self.bot.get_guild(row["guild_id"])
                if guild is None or not cal["enabled"] or not cal["remind"] or not cal["channel_id"] or not running(self.bot, "advent"):
                    continue
                now = datetime.now(extras.zone(cal["timezone"]))
                day = now.date()
                if now.hour < REMIND_HOUR or row["last_post"] == day.isoformat() or not cal["start"] <= day.isoformat() <= ad.last_day(cal).isoformat():
                    continue
                await self.bot.db.set_advent_message(guild.id, row["channel_id"], row["message_id"], day.isoformat())   # first, so an error can't repeat it
                channel = guild.get_channel(int(cal["channel_id"]))
                if isinstance(channel, discord.TextChannel):
                    await self.publish(guild, channel, ping=True)
            except discord.HTTPException as exc:
                logger.info("Adventi üzenet nem küldhető (guild=%s): %s", row["guild_id"], exc)
            except Exception:
                logger.exception("Adventi emlékeztető hiba (guild=%s, %s)", row["guild_id"], int(time.time()))

    @remind.before_loop
    async def _before(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(AdventCog(bot))
