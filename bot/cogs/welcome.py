"""
Welcome and Goodbye cog with templated placeholders, auto-roles for users and bots.
"""

from __future__ import annotations

import json
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

import logging

from bot.core.bot import CommunityBot
from bot.core.utils import create_embed, error_embed, info_embed, success_embed
from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services import cards, extras
from bot.services.welcome_text import GOODBYE, WELCOME, localized_template

logger = logging.getLogger("bot.welcome")


OLD_WELCOME, NEW_WELCOME, OLD_GOODBYE, NEW_GOODBYE = WELCOME["hu"], WELCOME["en"], GOODBYE["hu"], GOODBYE["en"]
TEXT = speaker({
    "hello": ("👋 Welcome to the server, {name}!", "👋 Üdv a szerveren, {name}!", "👋 Willkommen auf dem Server, {name}!", "👋 {name} さん、ようこそ！"),
    "number": ("Member #{n}", "Tag #{n}", "Mitglied #{n}", "メンバー #{n}"),
    "bye": ("👋 Goodbye!", "👋 Viszlát!", "👋 Auf Wiedersehen!", "👋 さようなら！"),
    "left": ("Current members: {n}", "Jelenlegi létszám: {n}", "Aktuelle Mitglieder: {n}", "現在のメンバー数：{n}"),
})


MAX_AUTOROLES = 15


class WelcomeCog(commands.Cog, name="Üdvözlés"):
    """Új tagok és távozók kezelése, automatikus rangok (Auto-Role)."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    def _format_message(self, template: str, member: discord.Member) -> str:
        """Replace placeholders with member and guild details."""
        return (
            template.replace("{user}", str(member))
            .replace("{username}", member.name)
            .replace("{mention}", member.mention)
            .replace("{server}", member.guild.name)
            .replace("{membercount}", str(member.guild.member_count))
        )

    async def compose(self, member: discord.Member, settings: dict, cfg: dict, language: str, goodbye: bool = False) -> dict:
        """The finished welcome or goodbye message."""
        kind = "goodbye" if goodbye else "welcome"
        embed = create_embed(
            title=TEXT(language, "bye") if goodbye else TEXT(language, "hello", name=member.display_name),
            description=self._format_message(localized_template(settings.get(f"{kind}_message"), language, goodbye=goodbye), member),
            color=0x95A5A6 if goodbye else 0x2ECC71,
            author=member,
            thumbnail=member.display_avatar.url,
            footer=TEXT(language, "left" if goodbye else "number", n=member.guild.member_count),
        )
        return await cards.build(cfg, cfg[f"{kind}_format"], embed, member, member.guild, "" if goodbye else member.mention, self.bot.db, kind)

    async def _apply_autorole(self, member: discord.Member, settings: dict) -> None:
        """Give the configured auto-role (separate role for bots). Never blocks the welcome message."""
        guild = member.guild
        cfg = await extras.load(self.bot.db, guild.id)
        me, roles = guild.me, []
        for role_id in extras.autoroles(settings, cfg, member.bot):
            role = guild.get_role(role_id)
            if role is None:
                logger.warning("Autorole: a(z) %s rang nem létezik (guild %s)", role_id, guild.id)
            elif me is not None and role >= me.top_role:
                logger.warning("Autorole: @%s a bot rangja felett van (guild %s)", role.name, guild.id)
            else:
                roles.append(role)
        if not roles:
            return
        try:   # one request for all of them; one bad role is already filtered out above
            await member.add_roles(*roles, reason="Auto-Role kiosztva" if not member.bot else "Bot Auto-Role kiosztva")
        except discord.HTTPException as exc:
            logger.warning("Autorole kiosztás sikertelen (guild %s, user %s): %s", guild.id, member.id, exc)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Deliver welcome message and grant auto-role."""
        guild = member.guild
        settings = await self.bot.db.get_guild_settings(guild.id)

        # 1. Assign Auto-Roles
        await self._apply_autorole(member, settings)

        # 2. Welcome Channel Announcement
        if not settings.get("welcome_enabled"):
            return

        channel_id = settings.get("welcome_channel_id")
        if not channel_id:
            return

        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return

        try:
            message = await self.compose(member, settings, await extras.load(self.bot.db, guild.id), await self.bot.db.get_language(guild.id, channel.id))
            with literal():   # the server's own text goes out as it was written
                await channel.send(**message)
        except discord.HTTPException as exc:
            logger.warning("Az üdvözlő üzenet nem ment ki (guild %s): %s", guild.id, exc)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        """Deliver goodbye announcement."""
        guild = member.guild
        settings = await self.bot.db.get_guild_settings(guild.id)

        if not settings.get("goodbye_enabled"):
            return

        channel_id = settings.get("goodbye_channel_id")
        if not channel_id:
            return

        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return

        try:
            message = await self.compose(member, settings, await extras.load(self.bot.db, guild.id), await self.bot.db.get_language(guild.id, channel.id), goodbye=True)
            with literal():
                await channel.send(**message, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.warning("A búcsúüzenet nem ment ki (guild %s): %s", guild.id, exc)

    welcome_group = app_commands.Group(
        name="welcome",
        description="Üdvözlő rendszer kezelése",
        default_permissions=discord.Permissions(administrator=True),
    )

    @welcome_group.command(name="channel", description="Üdvözlő csatorna beállítása.")
    async def set_welcome_channel(
        self, interaction: discord.Interaction, channel: discord.TextChannel
    ) -> None:
        if not interaction.guild:
            return
        await self.bot.db.update_guild_settings(
            interaction.guild.id, welcome_channel_id=channel.id, welcome_enabled=1
        )
        await interaction.response.send_message(
            embed=success_embed("Mentve", f"Az üdvözlő csatorna beállítva: {channel.mention}")
        )

    @welcome_group.command(name="message", description="Üdvözlő üzenet sablonjának testreszabása.")
    @app_commands.describe(
        template="Támogatott: {mention}, {username}, {user}, {server}, {membercount}"
    )
    async def set_welcome_msg(self, interaction: discord.Interaction, template: str) -> None:
        if not interaction.guild:
            return
        await self.bot.db.update_guild_settings(interaction.guild.id, welcome_message=template)
        await interaction.response.send_message(
            embed=success_embed(
                "Sablon Mentve",
                f"Az új üdvözlő sablon:\n```{template}```\nElőnézetként egy teszt:",
            )
        )


    # =========================================================================
    # AUTOROLE
    # =========================================================================

    autorole_group = app_commands.Group(
        name="autorole",
        description="Automatikus rang belépéskor",
        default_permissions=discord.Permissions(manage_roles=True),
        guild_only=True,
    )

    async def _check_assignable(self, interaction: discord.Interaction, role: discord.Role) -> str | None:
        guild = interaction.guild
        if role.is_default() or role.managed:
            return "Ezt a rangot nem lehet automatikusan kiosztani (@everyone vagy integrációs rang)."
        me = guild.me if guild else None
        user = interaction.user
        if guild and guild.owner_id != user.id and isinstance(user, discord.Member) and role >= user.top_role:
            return "Ez a rang nem alacsonyabb a te legmagasabb rangodnál, ezért nem kezelheted."
        if me is not None and role >= me.top_role:
            return f"A {role.mention} rang a bot legmagasabb rangja felett van - húzd a bot rangját fölé a szerverbeállításokban!"
        return None

    async def _change(self, guild_id: int, bots: bool, *, add: int | None = None, remove: int | None = None, clear: bool = False) -> list[int]:
        settings, cfg = await self.bot.db.get_guild_settings(guild_id), await extras.load(self.bot.db, guild_id)
        ids = [] if clear else [i for i in extras.autoroles(settings, cfg, bots) if i != remove]
        if add and add not in ids:
            ids.append(add)
        await self.bot.db.update_extras(guild_id, **{"autoroles_bots" if bots else "autoroles_members": json.dumps(ids[:MAX_AUTOROLES])})
        return ids[:MAX_AUTOROLES]

    async def _add(self, interaction: discord.Interaction, role: discord.Role, bots: bool) -> None:
        problem = await self._check_assignable(interaction, role)
        ids = [] if problem else await self._change(interaction.guild.id, bots, add=role.id)
        if not problem and role.id not in ids:
            problem = f"Legfeljebb {MAX_AUTOROLES} automatikus rang lehet."
        if problem:
            await interaction.response.send_message(embed=error_embed("Hiba", problem), ephemeral=True)
            return
        shown = " ".join(f"<@&{i}>" for i in ids)
        await interaction.response.send_message(embed=success_embed(
            "Autorole beállítva", f"A belépő botok ezeket kapják: {shown}" if bots else f"Az új tagok ezeket kapják: {shown}"))

    @autorole_group.command(name="add", description="Rang hozzáadása, amit minden új tag automatikusan megkap.")
    @app_commands.describe(role="Az új tagoknak adott rang")
    async def autorole_set(self, interaction: discord.Interaction, role: discord.Role) -> None:
        await self._add(interaction, role, bots=False)

    @autorole_group.command(name="bot", description="Rang hozzáadása, amit a belépő botok kapnak meg.")
    @app_commands.describe(role="A botoknak adott rang")
    async def autorole_bot(self, interaction: discord.Interaction, role: discord.Role) -> None:
        await self._add(interaction, role, bots=True)

    @autorole_group.command(name="remove", description="Egy vagy minden automatikus rang kikapcsolása.")
    @app_commands.describe(target="Melyik autorole-t kapcsoljuk ki", role="Csak ezt a rangot vegye ki (üresen mindet)")
    async def autorole_remove(self, interaction: discord.Interaction, target: Literal["tagok", "botok", "mindkettő"] = "mindkettő",
                              role: discord.Role | None = None) -> None:
        for bots in (False, True):
            if target in ("mindkettő", "botok" if bots else "tagok"):
                await self._change(interaction.guild.id, bots, remove=role.id if role else None, clear=role is None)
        await interaction.response.send_message(embed=success_embed(
            "Autorole kikapcsolva", f"Kivéve: {role.mention}" if role else f"Kikapcsolva: **{target}**"))

    @autorole_group.command(name="list", description="Aktuális autorole beállítások megtekintése.")
    async def autorole_show(self, interaction: discord.Interaction) -> None:
        settings, cfg = await self.bot.db.get_guild_settings(interaction.guild.id), await extras.load(self.bot.db, interaction.guild.id)
        shown = [" ".join(f"<@&{i}>" for i in extras.autoroles(settings, cfg, bots)) or "nincs beállítva" for bots in (False, True)]
        await interaction.response.send_message(embed=info_embed(
            "Autorole", f"**Tagok:** {shown[0]}\n**Botok:** {shown[1]}"), ephemeral=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(WelcomeCog(bot))
