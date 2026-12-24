"""
Full-featured, secure moderation system with role hierarchy enforcement,
case numbering, warnings management, and audit logging.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.checks import can_moderate
from bot.core.features import running
from bot.core.utils import (
    change_rules,
    create_embed,
    error_embed,
    info_embed,
    parse_duration,
    success_embed,
    warning_embed,
)
from bot.services import extras
from bot.views.confirmation_views import ConfirmationView
from bot.views.moderation_views import WarningsListView

logger = logging.getLogger("bot.moderation")

MUTED_ROLE_NAME = "Muted"
MUTED_NAMES = {"muted", "mute", "némított", "némítva", "némító", "némítás", "stumm", "stummgeschaltet", "silenced", "silenciado", "ミュート"}
MUTED_OVERWRITE = discord.PermissionOverwrite(
    send_messages=False,
    send_messages_in_threads=False,
    create_public_threads=False,
    create_private_threads=False,
    add_reactions=False,
    speak=False,
    stream=False,
)


def find_mute_role(guild: discord.Guild) -> discord.Role | None:
    """A role that a server already uses for muting, if the bot can hand it out."""
    top = guild.me.top_role if guild.me else None
    return next((r for r in guild.roles if r.name.strip().casefold() in MUTED_NAMES and not r.managed and not r.is_default() and (top is None or r < top)), None)


class ModerationCog(commands.Cog, name="Moderáció"):
    """Moderációs parancsok a szerver védelmére és rendfenntartására."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.expire_mutes.start()
        self.mute_roles.start()

    async def cog_unload(self) -> None:
        self.expire_mutes.cancel()
        self.mute_roles.cancel()

    async def _log_mod_action(
        self,
        guild: discord.Guild,
        case_id: int,
        action: str,
        target: discord.User | discord.Member,
        moderator: discord.User | discord.Member,
        reason: str,
        duration: str | None = None,
    ) -> None:
        """Send embed to configured logging channel."""
        from bot.cogs.logging import log_destination  # per-event routing

        channel = await log_destination(self.bot, guild, "mod_case")
        if channel is None:
            return

        embed = create_embed(
            title=f"🛡️ Moderációs Esemény | Case #{case_id}",
            color=0xE74C3C if action in ("Ban", "Kick") else 0xF1C40F,
            footer=f"Case #{case_id} • Célpont ID: {target.id}",
        )
        embed.add_field(name="Művelet", value=f"**{action}**", inline=True)
        embed.add_field(name="Célszemély", value=f"{target.mention} (`{target}`)", inline=True)
        embed.add_field(name="Moderátor", value=f"{moderator.mention} (`{moderator}`)", inline=True)
        if duration:
            embed.add_field(name="Időtartam", value=duration, inline=True)
        embed.add_field(name="Indoklás", value=reason, inline=False)

        try:
            await channel.send(embed=embed)
        except Exception:
            pass

    # =========================================================================
    # BAN & UNBAN
    # =========================================================================

    @app_commands.command(name="ban", description="Felhasználó kitiltása a szerverről.")
    @app_commands.describe(
        member="A kitiltandó tag",
        reason="A kitiltás indoka",
        delete_messages_days="Üzenetek törlése az elmúlt napokból (0-7 nap)",
    )
    @app_commands.default_permissions(ban_members=True)
    async def ban(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str = "Nincs megadva indoklás.",
        delete_messages_days: app_commands.Range[int, 0, 7] = 0,
    ) -> None:
        if not interaction.guild:
            return

        allowed, err_msg = can_moderate(interaction, member)
        if not allowed:
            await interaction.response.send_message(embed=error_embed("Hiba", err_msg), ephemeral=True)
            return

        # Confirmation dialog
        confirm_view = ConfirmationView(author_id=interaction.user.id)
        await interaction.response.send_message(
            embed=warning_embed(
                "Megerősítés Szükséges",
                f"Biztosan ki szeretnéd tiltani a következő tagot: {member.mention} (`{member}`)?\n**Indok:** {reason}",
            ),
            view=confirm_view,
            ephemeral=True,
        )

        await confirm_view.wait()
        if not confirm_view.value:
            await interaction.edit_original_response(
                embed=info_embed("Megszakítva", "A kitiltási művelet meg lett szakítva."),
                view=None,
            )
            return

        # Attempt to DM user prior to ban
        try:
            dm_embed = error_embed(
                f"Ki lettél tiltva a(z) {interaction.guild.name} szerverről",
                f"**Indok:** {reason}\n**Moderátor:** {interaction.user}",
            )
            await member.send(embed=dm_embed)
        except Exception:
            pass

        try:
            await member.ban(
                reason=f"{interaction.user}: {reason}",
                delete_message_seconds=delete_messages_days * 86400,
            )
        except discord.HTTPException as exc:
            logger.warning("Ban sikertelen (guild %s, user %s): %s", interaction.guild.id, member.id, exc)
            await interaction.edit_original_response(
                embed=error_embed("Sikertelen Kitiltás", f"Nem sikerült kitiltani {member.mention} tagot: `{exc.text or exc}`"),
                view=None,
            )
            return

        case_id = await self.bot.db.create_mod_case(
            guild_id=interaction.guild.id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            action="Ban",
            reason=reason,
        )

        await self._log_mod_action(interaction.guild, case_id, "Ban", member, interaction.user, reason)
        await interaction.edit_original_response(
            embed=success_embed("Sikeres Kitiltás", f"{member.mention} sikeresen ki lett tiltva. (Case #{case_id})"),
            view=None,
        )

    @app_commands.command(name="unban", description="Korábban kitiltott felhasználó feloldása.")
    @app_commands.describe(user_id="A feloldandó felhasználó azonosítója (ID)", reason="A feloldás indoka")
    @app_commands.default_permissions(ban_members=True)
    async def unban(
        self,
        interaction: discord.Interaction,
        user_id: str,
        reason: str = "Nincs megadva indoklás.",
    ) -> None:
        if not interaction.guild:
            return

        try:
            target_id = int(user_id.strip())
            user = await self.bot.fetch_user(target_id)
        except Exception:
            await interaction.response.send_message(
                embed=error_embed("Hiba", "Kérlek egy érvényes numerikus Discord User ID-t adj meg!"),
                ephemeral=True,
            )
            return

        try:
            await interaction.guild.unban(user, reason=f"{interaction.user}: {reason}")
        except discord.NotFound:
            await interaction.response.send_message(
                embed=error_embed("Hiba", "Ez a felhasználó nincs a kitiltottak listáján ezen a szerveren!"),
                ephemeral=True,
            )
            return

        case_id = await self.bot.db.create_mod_case(
            guild_id=interaction.guild.id,
            user_id=user.id,
            moderator_id=interaction.user.id,
            action="Unban",
            reason=reason,
        )

        await self._log_mod_action(interaction.guild, case_id, "Unban", user, interaction.user, reason)
        await interaction.response.send_message(
            embed=success_embed("Kitiltás Feloldva", f"{user.mention} (`{user}`) kitiltása feloldva. (Case #{case_id})")
        )

    # =========================================================================
    # KICK
    # =========================================================================

    @app_commands.command(name="kick", description="Tag kirúgása a szerverről.")
    @app_commands.describe(member="A kirúgandó tag", reason="A kirúgás indoka")
    @app_commands.default_permissions(kick_members=True)
    async def kick(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str = "Nincs megadva indoklás.",
    ) -> None:
        if not interaction.guild:
            return

        allowed, err_msg = can_moderate(interaction, member)
        if not allowed:
            await interaction.response.send_message(embed=error_embed("Hiba", err_msg), ephemeral=True)
            return

        try:
            await member.send(
                embed=warning_embed(
                    f"Ki lettél rúgva a(z) {interaction.guild.name} szerverről",
                    f"**Indok:** {reason}\n**Moderátor:** {interaction.user}",
                )
            )
        except Exception:
            pass

        await member.kick(reason=f"{interaction.user}: {reason}")

        case_id = await self.bot.db.create_mod_case(
            guild_id=interaction.guild.id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            action="Kick",
            reason=reason,
        )

        await self._log_mod_action(interaction.guild, case_id, "Kick", member, interaction.user, reason)
        await interaction.response.send_message(
            embed=success_embed("Sikeres Kirúgás", f"{member.mention} sikeresen ki lett rúgva. (Case #{case_id})")
        )

    # =========================================================================
    # TIMEOUT & UNTIMEOUT
    # =========================================================================

    @app_commands.command(name="timeout", description="Tag némítása / időtúllépésbe helyezése.")
    @app_commands.describe(
        member="A némítandó tag",
        duration="Időtartam (pl. 30s, 10m, 2h, 1d, 7d)",
        reason="A némítás indoka",
    )
    @app_commands.default_permissions(moderate_members=True)
    async def timeout(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        duration: str,
        reason: str = "Nincs megadva indoklás.",
    ) -> None:
        if not interaction.guild:
            return

        allowed, err_msg = can_moderate(interaction, member)
        if not allowed:
            await interaction.response.send_message(embed=error_embed("Hiba", err_msg), ephemeral=True)
            return

        seconds = parse_duration(duration)
        if not seconds or seconds < 10 or seconds > 28 * 86400:
            await interaction.response.send_message(
                embed=error_embed(
                    "Érvénytelen Időtartam",
                    "A megadott időtartam formátuma érvénytelen! Használj pl: `10m`, `2h`, `1d`. Minimum 10 másodperc, maximum 28 nap.",
                ),
                ephemeral=True,
            )
            return

        until = discord.utils.utcnow() + datetime.timedelta(seconds=seconds)
        await member.timeout(until, reason=f"{interaction.user}: {reason}")

        case_id = await self.bot.db.create_mod_case(
            guild_id=interaction.guild.id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            action="Timeout",
            reason=reason,
            duration=seconds,
        )

        await self._log_mod_action(
            interaction.guild, case_id, "Timeout", member, interaction.user, reason, duration=duration
        )
        await interaction.response.send_message(
            embed=success_embed(
                "Némítás Sikeres",
                f"{member.mention} némítva lett **{duration}** időtartamra. (Case #{case_id})",
            )
        )

    @app_commands.command(name="untimeout", description="Tag némításának korai feloldása.")
    @app_commands.describe(member="A feloldandó tag", reason="A feloldás indoka")
    @app_commands.default_permissions(moderate_members=True)
    async def untimeout(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str = "Nincs megadva indoklás.",
    ) -> None:
        if not interaction.guild:
            return

        allowed, err_msg = can_moderate(interaction, member)
        if not allowed:
            await interaction.response.send_message(embed=error_embed("Hiba", err_msg), ephemeral=True)
            return

        await member.timeout(None, reason=f"{interaction.user}: {reason}")

        case_id = await self.bot.db.create_mod_case(
            guild_id=interaction.guild.id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            action="Untimeout",
            reason=reason,
        )

        await self._log_mod_action(interaction.guild, case_id, "Untimeout", member, interaction.user, reason)
        await interaction.response.send_message(
            embed=success_embed("Némítás Feloldva", f"{member.mention} némítása feloldva. (Case #{case_id})")
        )

    # =========================================================================
    # MUTE & UNMUTE (role based, optional duration)
    # =========================================================================

    async def _get_or_create_mute_role(self, guild: discord.Guild) -> discord.Role:
        settings = await self.bot.db.get_guild_settings(guild.id)
        role = guild.get_role(settings.get("mute_role_id") or 0)
        if role is not None:
            return role
        role = find_mute_role(guild)
        if role is None:
            role = await guild.create_role(
                name=MUTED_ROLE_NAME,
                permissions=discord.Permissions.none(),
                reason="Mute rang automatikus létrehozása",
            )
        await self.bot.db.update_guild_settings(guild.id, mute_role_id=role.id)
        for channel in guild.channels:
            if isinstance(channel, (discord.CategoryChannel, discord.TextChannel, discord.VoiceChannel,
                                    discord.StageChannel, discord.ForumChannel)) and role not in channel.overwrites:
                try:
                    await channel.set_permissions(role, overwrite=MUTED_OVERWRITE, reason="Mute rang beállítása")
                except discord.HTTPException:
                    logger.debug("Mute overwrite sikertelen: #%s", channel.name, exc_info=True)
        return role

    async def ensure_mute_role(self, guild: discord.Guild) -> None:
        """Every server gets its Muted role by itself, once. Somebody who deletes it later doesn't get it back until /mute is used."""
        cfg = await extras.load(self.bot.db, guild.id)
        me = guild.me
        if cfg["mute_role_made"] or me is None or not me.guild_permissions.manage_roles or not running(self.bot, "moderation"):
            return
        try:
            await self._get_or_create_mute_role(guild)
        except discord.HTTPException as exc:   # for example 250 roles already
            logger.info("Muted rang nem hozható létre (guild=%s): %s", guild.id, exc)
            return
        await self.bot.db.update_extras(guild.id, mute_role_made=1)

    @commands.Cog.listener("on_guild_join")
    async def mute_role_on_join(self, guild: discord.Guild) -> None:
        await self.ensure_mute_role(guild)

    @tasks.loop(count=1)
    async def mute_roles(self) -> None:
        """After an update: the servers that don't have the role yet, slowly, one after the other."""
        for guild in list(self.bot.guilds):
            if guild.unavailable or (await extras.load(self.bot.db, guild.id))["mute_role_made"]:
                continue
            await self.ensure_mute_role(guild)
            await asyncio.sleep(5)

    @mute_roles.before_loop
    async def _before_mute_roles(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        settings = await self.bot.db.get_guild_settings(channel.guild.id)
        role = channel.guild.get_role(settings.get("mute_role_id") or 0)
        if role is None:
            return
        try:
            await channel.set_permissions(role, overwrite=MUTED_OVERWRITE, reason="Mute rang beállítása")
        except Exception:
            pass

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Re-apply an active mute when a muted member rejoins (mute evasion)."""
        row = await self.bot.db.get_mute(member.guild.id, member.id)
        if not row or (row["until"] and row["until"] <= int(time.time())):
            return
        settings = await self.bot.db.get_guild_settings(member.guild.id)
        role = member.guild.get_role(settings.get("mute_role_id") or 0)
        if role is not None:
            try:
                await member.add_roles(role, reason="Aktív némítás újra alkalmazva")
            except discord.HTTPException:
                pass

    @tasks.loop(seconds=30.0)
    async def expire_mutes(self) -> None:
        for row in await self.bot.db.get_expired_mutes(int(time.time())):
            await self.bot.db.remove_mute(row["guild_id"], row["user_id"])
            guild = self.bot.get_guild(row["guild_id"])
            if guild is None:
                continue
            settings = await self.bot.db.get_guild_settings(guild.id)
            role = guild.get_role(settings.get("mute_role_id") or 0)
            member = guild.get_member(row["user_id"])
            if role is None or member is None or role not in member.roles:
                continue
            try:
                await member.remove_roles(role, reason="Némítás lejárt")
            except discord.HTTPException:
                logger.warning("Lejárt némítás feloldása sikertelen (guild %s, user %s)", guild.id, member.id)

    @expire_mutes.before_loop
    async def _before_expire_mutes(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    @app_commands.command(name="mute", description="Tag némítása a Muted ranggal (opcionális időtartammal).")
    @app_commands.describe(
        member="A némítandó tag",
        duration="Időtartam (pl. 10m, 2h, 1d) - üresen hagyva végleges, amíg /unmute nem jön",
        reason="A némítás indoka",
    )
    @app_commands.default_permissions(moderate_members=True)
    async def mute(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        duration: str | None = None,
        reason: str = "Nincs megadva indoklás.",
    ) -> None:
        if not interaction.guild:
            return

        allowed, err_msg = can_moderate(interaction, member)
        if not allowed:
            await interaction.response.send_message(embed=error_embed("Hiba", err_msg), ephemeral=True)
            return

        seconds: int | None = None
        if duration:
            seconds = parse_duration(duration)
            if not seconds or seconds < 10:
                await interaction.response.send_message(
                    embed=error_embed("Érvénytelen Időtartam", "Használj pl: `10m`, `2h`, `1d` (minimum 10 másodperc)."),
                    ephemeral=True,
                )
                return

        await interaction.response.defer()
        try:
            role = await self._get_or_create_mute_role(interaction.guild)
            if role in member.roles:
                await interaction.followup.send(embed=info_embed("Már Némítva", f"{member.mention} már némítva van."))
                return
            await member.add_roles(role, reason=f"{interaction.user}: {reason}")
        except discord.HTTPException as exc:
            await interaction.followup.send(embed=error_embed(
                "Sikertelen Némítás",
                f"Nem sikerült a némítás: `{exc.text or exc}`\nEllenőrizd, hogy a bot rangja a Muted rang felett van és van Rangok kezelése joga.",
            ))
            return

        until = int(time.time()) + seconds if seconds else None
        await self.bot.db.set_mute(interaction.guild.id, member.id, until)

        case_id = await self.bot.db.create_mod_case(
            guild_id=interaction.guild.id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            action="Mute",
            reason=reason,
            duration=seconds,
        )
        duration_text = duration if seconds else "végleges"
        try:
            await member.send(embed=warning_embed(
                f"Némítva lettél a(z) {interaction.guild.name} szerveren",
                f"**Időtartam:** {duration_text}\n**Indok:** {reason}\n**Moderátor:** {interaction.user}",
            ))
        except Exception:
            pass
        await self._log_mod_action(interaction.guild, case_id, "Mute", member, interaction.user, reason, duration=duration_text)
        await interaction.followup.send(embed=success_embed(
            "Némítás Sikeres",
            f"{member.mention} némítva lett ({duration_text}"
            + (f", lejár: <t:{until}:R>" if until else "") + f"). (Case #{case_id})",
        ))

    @app_commands.command(name="unmute", description="Némított tag (Muted rang) feloldása.")
    @app_commands.describe(member="A feloldandó tag", reason="A feloldás indoka")
    @app_commands.default_permissions(moderate_members=True)
    async def unmute(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str = "Nincs megadva indoklás.",
    ) -> None:
        if not interaction.guild:
            return
        settings = await self.bot.db.get_guild_settings(interaction.guild.id)
        role = interaction.guild.get_role(settings.get("mute_role_id") or 0)
        await self.bot.db.remove_mute(interaction.guild.id, member.id)
        if role is None or role not in member.roles:
            await interaction.response.send_message(
                embed=info_embed("Nincs Némítva", f"{member.mention} jelenleg nincs némítva."), ephemeral=True)
            return
        try:
            await member.remove_roles(role, reason=f"{interaction.user}: {reason}")
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                embed=error_embed("Hiba", f"Nem sikerült feloldani a némítást: `{exc.text or exc}`"), ephemeral=True)
            return
        case_id = await self.bot.db.create_mod_case(
            guild_id=interaction.guild.id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            action="Unmute",
            reason=reason,
        )
        await self._log_mod_action(interaction.guild, case_id, "Unmute", member, interaction.user, reason)
        await interaction.response.send_message(
            embed=success_embed("Némítás Feloldva", f"{member.mention} némítása feloldva. (Case #{case_id})"))

    # =========================================================================
    # WARNINGS SYSTEM
    # =========================================================================

    warn_group = app_commands.Group(name="warn", description="Figyelmeztetések kezelése", default_permissions=discord.Permissions(moderate_members=True))
    case_group = app_commands.Group(name="case", description="Moderációs esetek", default_permissions=discord.Permissions(moderate_members=True))

    @warn_group.command(name="add", description="Figyelmeztetés kiosztása egy tagnak.")
    @app_commands.describe(member="A figyelmeztetendő tag", reason="A figyelmeztetés oka")
    async def warn(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: str,
    ) -> None:
        if not interaction.guild:
            return

        allowed, err_msg = can_moderate(interaction, member)
        if not allowed:
            await interaction.response.send_message(embed=error_embed("Hiba", err_msg), ephemeral=True)
            return

        import time

        ts = int(time.time())

        case_id = await self.bot.db.create_mod_case(
            guild_id=interaction.guild.id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            action="Warn",
            reason=reason,
            timestamp=ts,
        )

        await self.bot.db.add_warning(
            guild_id=interaction.guild.id,
            case_id=case_id,
            user_id=member.id,
            moderator_id=interaction.user.id,
            reason=reason,
            timestamp=ts,
        )

        # Notify target
        try:
            await member.send(
                embed=warning_embed(
                    f"Figyelmeztetést kaptál a(z) {interaction.guild.name} szerveren",
                    f"**Indok:** {reason}\n**Moderátor:** {interaction.user}\n**Case:** #{case_id}",
                )
            )
        except Exception:
            pass

        await self._log_mod_action(interaction.guild, case_id, "Warn", member, interaction.user, reason)
        await interaction.response.send_message(
            embed=success_embed(
                "Figyelmeztetés Rögzítve",
                f"{member.mention} figyelmeztetve lett. (Case #{case_id})\n**Indok:** {reason}",
            )
        )

    @warn_group.command(name="list", description="Egy tag figyelmeztetéseinek megtekintése.")
    @app_commands.describe(member="A vizsgálandó tag")
    async def warnings(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
    ) -> None:
        if not interaction.guild:
            return

        warns = await self.bot.db.get_warnings(interaction.guild.id, member.id)
        if not warns:
            await interaction.response.send_message(
                embed=info_embed("Nincs Figyelmeztetés", f"{member.mention} még nem kapott figyelmeztetést ezen a szerveren.")
            )
            return

        lines = []
        for w in warns:
            lines.append(
                f"**Warn #{w['id']}** (Case #{w['case_id']}) • <t:{w['timestamp']}:d>\n"
                f"Moderátor: <@{w['moderator_id']}>\n"
                f"Indok: *{w['reason']}*\n"
            )

        embed = create_embed(
            title=f"⚠️ {member.display_name} Figyelmeztetései ({len(warns)} db)",
            description="\n".join(lines[:10]),
            author=member,
        )
        view = WarningsListView(warns, member.id)
        await interaction.response.send_message(embed=embed, view=view)

    @warn_group.command(name="remove", description="Egy figyelmeztetés törlése azonosító alapján.")
    @app_commands.describe(warn_id="A figyelmeztetés száma (Warn ID)")
    async def delwarn(
        self,
        interaction: discord.Interaction,
        warn_id: int,
    ) -> None:
        if not interaction.guild:
            return

        deleted = await self.bot.db.delete_warning(interaction.guild.id, warn_id)
        if deleted:
            await interaction.response.send_message(
                embed=success_embed("Törölve", f"A(z) #{warn_id} azonosítójú figyelmeztetés sikeresen törölve lett.")
            )
        else:
            await interaction.response.send_message(
                embed=error_embed("Nem Található", f"Nem található #{warn_id} azonosítójú figyelmeztetés ezen a szerveren."),
                ephemeral=True,
            )

    @warn_group.command(name="clear", description="Egy tag összes figyelmeztetésének törlése.")
    @app_commands.describe(member="A tag, akinek a figyelmeztetéseit törölni szeretnéd")
    @app_commands.checks.has_permissions(administrator=True)
    async def clearwarnings(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
    ) -> None:
        if not interaction.guild:
            return

        count = await self.bot.db.clear_warnings(interaction.guild.id, member.id)
        await interaction.response.send_message(
            embed=success_embed("Figyelmeztetések Törölve", f"Sikeresen törölve lett **{count}** db figyelmeztetés {member.mention} profiljáról.")
        )

    # =========================================================================
    # CHANNEL MANAGEMENT: PURGE, SLOWMODE, LOCK, UNLOCK
    # =========================================================================

    @app_commands.command(name="purge", description="Több üzenet tömeges törlése a csatornából.")
    @app_commands.describe(
        amount="Törlendő üzenetek száma (1-100)",
        user="Csak ettől a felhasználótól származó üzenetek törlése (opcionális)",
    )
    @app_commands.default_permissions(manage_messages=True)
    async def purge(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, 1, 100],
        user: discord.Member | None = None,
    ) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Csak szöveges csatornában használható!", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        def check(m: discord.Message) -> bool:
            return user is None or m.author.id == user.id

        deleted = await channel.purge(limit=amount, check=check)
        await interaction.followup.send(
            embed=success_embed("Üzenetek Törölve", f"Sikeresen törölve lett **{len(deleted)}** üzenet!"),
            ephemeral=True,
        )

    @app_commands.command(name="slowmode", description="Csatorna lassított módjának beállítása.")
    @app_commands.describe(seconds="Két üzenet közötti várakozási idő másodpercben (0 = kikapcsolás, max 21600 mp)")
    @app_commands.default_permissions(manage_channels=True)
    async def slowmode(
        self,
        interaction: discord.Interaction,
        seconds: app_commands.Range[int, 0, 21600],
    ) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            return

        await channel.edit(slowmode_delay=seconds)
        if seconds == 0:
            await interaction.response.send_message(embed=success_embed("Lassítás Kikapcsolva", "A csatorna lassított módja kikapcsolva."))
        else:
            await interaction.response.send_message(
                embed=success_embed("Lassítás Beállítva", f"A csatorna lassítása mostantól: **{seconds} másodperc**.")
            )

    @app_commands.command(name="lock", description="Csatorna lezárása a tagok elől.")
    @app_commands.describe(reason="Lezárás indoka")
    @app_commands.default_permissions(manage_channels=True)
    async def lock(
        self,
        interaction: discord.Interaction,
        reason: str = "Nincs megadva indoklás.",
    ) -> None:
        channel = interaction.channel
        guild = interaction.guild
        if not isinstance(channel, discord.TextChannel) or not guild:
            return

        # Only Send Messages changes. What it was before is kept for /channel unlock.
        state, before = f"lock:{channel.id}", channel.overwrites_for(guild.default_role).send_messages
        await change_rules(channel, guild.default_role, f"{interaction.user}: {reason}", send_messages=False)
        if before is not False:
            await self.bot.db.set_state(state, {"send_messages": before})
        await interaction.response.send_message(
            embed=warning_embed("🔒 Csatorna Lezárva", f"Ez a csatorna zárolásra került.\n**Indok:** {reason}")
        )

    @app_commands.command(name="unlock", description="Lezárt csatorna feloldása.")
    @app_commands.default_permissions(manage_channels=True)
    async def unlock(self, interaction: discord.Interaction) -> None:
        channel = interaction.channel
        guild = interaction.guild
        if not isinstance(channel, discord.TextChannel) or not guild:
            return

        state = f"lock:{channel.id}"
        before = (await self.bot.db.get_state(state) or {}).get("send_messages")
        if channel.overwrites_for(guild.default_role).send_messages is False:
            await change_rules(channel, guild.default_role, str(interaction.user), send_messages=before)
        await self.bot.db.set_state(state, {})
        await interaction.response.send_message(
            embed=success_embed("🔓 Csatorna Feloldva", "A csatorna zárolása fel lett oldva, újra lehet írni.")
        )

    # =========================================================================
    # NICK & ROLE MANAGEMENT
    # =========================================================================

    @app_commands.command(name="nick", description="Tag becenevének módosítása a szerveren.")
    @app_commands.describe(member="A tag", nick="Új becenév (hagyd üresen a visszaállításhoz)")
    @app_commands.default_permissions(manage_nicknames=True)
    async def nick(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        nick: str | None = None,
    ) -> None:
        allowed, err_msg = can_moderate(interaction, member)
        if not allowed:
            await interaction.response.send_message(embed=error_embed("Hiba", err_msg), ephemeral=True)
            return

        await member.edit(nick=nick)
        txt = f"`{nick}`" if nick else "alapértelmezett név visszaállítva"
        await interaction.response.send_message(
            embed=success_embed("Becenév Módosítva", f"{member.mention} új neve: {txt}")
        )

    # =========================================================================
    # CASE & MODHISTORY
    # =========================================================================

    @case_group.command(name="view", description="Egy adott moderációs eset (Case) megtekintése.")
    @app_commands.describe(case_id="Az eset azonosítója (Case ID)")
    async def view_case(
        self,
        interaction: discord.Interaction,
        case_id: int,
    ) -> None:
        if not interaction.guild:
            return

        c = await self.bot.db.get_mod_case(interaction.guild.id, case_id)
        if not c:
            await interaction.response.send_message(
                embed=error_embed("Nem Található", f"A(z) #{case_id} eset nem található ezen a szerveren!"),
                ephemeral=True,
            )
            return

        embed = create_embed(
            title=f"📋 Moderációs Eset: #{c['case_id']}",
            description=f"**Művelet:** `{c['action']}`\n**Célpont:** <@{c['user_id']}> (`{c['user_id']}`)\n**Moderátor:** <@{c['moderator_id']}>\n**Időpont:** <t:{c['timestamp']}:F>",
            color=0x3498DB,
        )
        embed.add_field(name="Indoklás", value=c["reason"] or "Nincs megadva.", inline=False)
        if c["duration"]:
            embed.add_field(name="Időtartam", value=f"{c['duration']} másodperc", inline=True)

        await interaction.response.send_message(embed=embed)

    @case_group.command(name="history", description="Egy tag teljes moderációs előzményének megtekintése.")
    @app_commands.describe(member="A tag")
    async def modhistory(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
    ) -> None:
        if not interaction.guild:
            return

        cases = await self.bot.db.get_user_mod_history(interaction.guild.id, member.id)
        if not cases:
            await interaction.response.send_message(
                embed=info_embed("Tiszta Múlt", f"{member.mention} még nem rendelkezik semmilyen moderációs bejegyzéssel ezen a szerveren.")
            )
            return

        lines = []
        for c in cases[:15]:
            lines.append(
                f"**Case #{c['case_id']}** • `{c['action']}` • <t:{c['timestamp']}:d>\n"
                f"Moderátor: <@{c['moderator_id']}> | Indok: *{c['reason']}*\n"
            )

        embed = create_embed(
            title=f"📜 {member.display_name} Moderációs Előzményei ({len(cases)} db)",
            description="\n".join(lines),
            author=member,
        )
        await interaction.response.send_message(embed=embed)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(ModerationCog(bot))
