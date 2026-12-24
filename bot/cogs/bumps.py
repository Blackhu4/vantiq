"""
DISBOARD Bump Tracker Cog.
Monitors DISBOARD /bump executions, tracks bump streaks with configurable grace periods,
records comprehensive history and statistics, and sends restart-safe reminders.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Literal
import discord
from discord import app_commands
from discord.ext import commands, tasks

from bot.core.bot import CommunityBot
from bot.core.features import running
from bot.core.utils import create_embed, success_embed, warning_embed
from bot.views.confirmation_views import ConfirmationView
from config import Config

logger = logging.getLogger("bot.bumps")


def extract_bumper(message: discord.Message) -> discord.User | discord.Member | None:
    """Extract the user who initiated the DISBOARD /bump command using all available metadata."""
    # 1. Modern discord.py interaction metadata
    metadata = getattr(message, "interaction_metadata", None)
    if metadata and getattr(metadata, "user", None):
        return metadata.user

    # 2. Legacy interaction object
    interaction = getattr(message, "interaction", None)
    if interaction and getattr(interaction, "user", None):
        return interaction.user

    # 3. Message reference (if replied to a user message)
    if message.reference and message.reference.resolved:
        ref = message.reference.resolved
        if isinstance(ref, discord.Message) and not ref.author.bot:
            return ref.author

    # 4. Message mentions
    if message.mentions:
        for m in message.mentions:
            if not m.bot:
                return m

    # 5. Regex search in embeds for user mention (<@123456789...>)
    if message.guild:
        for emb in message.embeds:
            search_text = f"{emb.title or ''} {emb.description or ''}"
            match = re.search(r"<@!?(\d+)>", search_text)
            if match:
                uid = int(match.group(1))
                member = message.guild.get_member(uid)
                if member and not member.bot:
                    return member

    return None


def is_disboard_bump_success(message: discord.Message) -> bool:
    """
    Determine if a message from DISBOARD represents a successful bump,
    avoiding false positives from cooldown notifications or errors.
    """
    if message.author.id != Config.DISBOARD_BOT_ID:
        return False

    text_parts: list[str] = [message.content or ""]
    embed_images: list[str] = []

    for emb in message.embeds:
        if emb.title:
            text_parts.append(emb.title)
        if emb.description:
            text_parts.append(emb.description)
        for field in emb.fields:
            text_parts.append(field.name)
            text_parts.append(field.value)
        if emb.image and emb.image.url:
            embed_images.append(emb.image.url)

    combined_text = " ".join(text_parts).lower()

    # 1. Cooldown / Error / Waiting signals (disqualifiers)
    cooldown_indicators = [
        "please wait",
        "wait another",
        "cooldown",
        "várj még",
        "perc múlva",
        "until the bump",
        "has already been bumped",
        "check back in",
    ]
    if any(ind in combined_text for ind in cooldown_indicators):
        return False

    # 2. Success signals
    success_indicators = [
        "bump done",
        "check it on disboard",
        "https://disboard.org",
        ":thumbsup:",
        "👍",
        "sikeres",
        "megtörtént",
    ]
    has_success_text = any(ind in combined_text for ind in success_indicators)
    has_bump_image = any("bump" in img.lower() for img in embed_images)

    return has_success_text or has_bump_image



def reminder_embed(item: dict) -> discord.Embed:
    embed = create_embed(
        title="🔔 Ideje újra bumpolni!",
        description="A szerver ismét bumpolható a DISBOARD-on.\n\n**Használd:**\n`/bump`",
        color=Config.COLOR_PRIMARY,
        footer="Vantiq • Automata Bump",
    )
    embed.add_field(name="🔥 Jelenlegi sorozat", value=f"**{item['current_streak']}**", inline=True)
    embed.add_field(name="🏆 Legjobb sorozat", value=f"**{item['best_streak']}**", inline=True)
    embed.add_field(name="📊 Összes bump", value=f"**{item['total_bumps']}**", inline=True)
    return embed


async def bump_stats_embed(db, guild_id: int) -> discord.Embed:
    """Public bump statistics embed (shown by /stats bump)."""
    stats = await db.get_bump_stats(guild_id)
    settings = await db.get_bump_settings(guild_id)

    last_bumper_str = f"<@{stats['last_bumper_id']}>" if stats.get("last_bumper_id") else "*Nincs adat*"
    last_bump_str = f"<t:{stats['last_bump_at']}:R>" if stats.get("last_bump_at") else "*Nincs adat*"

    now = int(time.time())
    next_bump = stats.get("next_bump_at")
    if not next_bump:
        next_bump_str = "Most bumpolható! (`/bump`)"
    elif next_bump <= now:
        next_bump_str = f"**Most bumpolható!** (Lejárt: <t:{next_bump}:R>)"
    else:
        next_bump_str = f"<t:{next_bump}:R> (<t:{next_bump}:t>)"

    status_str = "✅ Bekapcsolva" if settings.get("enabled") else "❌ Kikapcsolva"

    embed = create_embed(
        title="📊 Bump statisztika",
        description=f"A szerver aktuális DISBOARD bump aktivitása és rekordjai.\n**Állapot:** {status_str}",
        color=Config.COLOR_PRIMARY,
        footer="Vantiq • Automata Bump",
    )
    embed.add_field(name="🔥 Jelenlegi sorozat", value=f"**{stats.get('current_streak', 0)}**", inline=True)
    embed.add_field(name="🏆 Legjobb sorozat", value=f"**{stats.get('best_streak', 0)}**", inline=True)
    embed.add_field(name="📊 Összes bump", value=f"**{stats.get('total_bumps', 0)}**", inline=True)
    embed.add_field(name="👤 Utolsó bumpoló", value=last_bumper_str, inline=True)
    embed.add_field(name="🕒 Utolsó bump", value=last_bump_str, inline=True)
    embed.add_field(name="⏰ Következő bump", value=next_bump_str, inline=True)

    return embed


class BumpsCog(commands.Cog, name="Automatic Bump"):
    """Automata Bump rendszer, streak számláló és automatikus emlékeztető."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.check_bump_reminders.start()
        logger.info("Automata Bump háttérellenőrző feladat elindítva.")

    async def cog_unload(self) -> None:
        self.check_bump_reminders.cancel()
        logger.info("Automata Bump háttérellenőrző feladat leállítva.")

    # =========================================================================
    # RESTART-SAFE BACKGROUND REMINDER TASK
    # =========================================================================

    @tasks.loop(seconds=20.0)
    async def check_bump_reminders(self) -> None:
        """Poll the database for due bump reminders and dispatch alerts."""
        now = int(time.time())
        try:
            pending = await self.bot.db.get_pending_bump_reminders(now)
        except Exception as e:
            logger.error("Hiba a függőben lévő bump emlékeztetők lekérdezésekor: %s", e)
            return

        for item in pending:
            guild_id = item["guild_id"]
            if not running(self.bot, "bumps"):
                continue
            # Atomically mark as sent to avoid race conditions or multiple sends
            await self.bot.db.mark_bump_reminder_sent(guild_id)

            guild = self.bot.get_guild(guild_id)
            if not guild:
                continue

            channel_id = item.get("channel_id")
            channel = guild.get_channel(channel_id) if channel_id else None

            # Fallback to system channel if configured channel not found
            if not isinstance(channel, discord.TextChannel):
                if isinstance(guild.system_channel, discord.TextChannel):
                    channel = guild.system_channel
                else:
                    logger.warning(
                        "Bump reminder elküldése sikertelen a(z) %s (%s) szerveren: nem található érvényes csatorna.",
                        guild.name,
                        guild_id,
                    )
                    continue

            # Verify permissions
            perms = channel.permissions_for(guild.me)
            if not perms.send_messages or not perms.embed_links:
                logger.warning(
                    "Hiányzó jogosultság a bump reminder elküldéséhez itt: %s (#%s) a(z) %s szerveren.",
                    channel.id,
                    channel.name,
                    guild.name,
                )
                continue

            # Build reminder embed
            embed = reminder_embed(item)

            ping_role_id = item.get("ping_role_id")
            content: str | None = None
            if ping_role_id:
                role = guild.get_role(ping_role_id)
                if role:
                    content = role.mention

            try:
                await channel.send(
                    content=content,
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions(roles=True, users=False, everyone=False),
                )
                logger.info(
                    "Bump reminder sikeresen elküldve a(z) %s (#%s) csatornába.",
                    guild.name,
                    channel.name,
                )
            except Exception as e:
                logger.error("Hiba a bump reminder elküldésekor a(z) %s szerveren: %s", guild.name, e)

    @check_bump_reminders.before_loop
    async def before_check_bump_reminders(self) -> None:
        try:
            await self.bot.wait_until_ready()
        except RuntimeError:
            pass

    # =========================================================================
    # DISBOARD MESSAGE LISTENERS
    # =========================================================================

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Listen for new DISBOARD bump messages."""
        await self._process_disboard_message(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        """Listen for edited DISBOARD bump messages (e.g. deferred responses)."""
        await self._process_disboard_message(after)

    async def _process_disboard_message(self, message: discord.Message) -> None:
        """Core processor for DISBOARD bump events with full verification and deduplication."""
        if not message.guild or message.guild.id is None:
            return

        if message.author.id != Config.DISBOARD_BOT_ID:
            return

        # Deduplication check
        if await self.bot.db.is_bump_message_processed(message.id):
            return

        # Check if Bump Tracker is enabled for this guild
        settings = await self.bot.db.get_bump_settings(message.guild.id)
        if not settings.get("enabled"):
            return

        # Verify that this is a confirmed, successful bump
        if not is_disboard_bump_success(message):
            return

        # Mark message processed immediately to prevent duplicate runs
        await self.bot.db.mark_bump_message_processed(message.id)

        # Identify bumper user
        bumper = extract_bumper(message)
        user_id = bumper.id if bumper else None

        now = int(time.time())
        grace_minutes = settings.get("grace_minutes", Config.DEFAULT_BUMP_GRACE_MINUTES)

        # Record in DB
        result = await self.bot.db.record_bump(
            guild_id=message.guild.id,
            user_id=user_id,
            bumped_at=now,
            grace_minutes=grace_minutes,
        )

        # Logging
        if result.get("streak_broken"):
            logger.info(
                "Bump streak megszakadt a(z) %s szerveren (Előző: %d). Új streak: 1.",
                message.guild.name,
                result["prev_streak"],
            )

        logger.info(
            "Sikeres DISBOARD bump rögzítve: Szerver=%s, Bumper=%s (%s), Streak=%d, Best=%d, Total=%d",
            message.guild.name,
            bumper or "Ismeretlen",
            user_id or "N/A",
            result["current_streak"],
            result["best_streak"],
            result["total_bumps"],
        )

        # Construct Vantiq response embed
        if bumper:
            desc = f"Köszönjük {bumper.mention}, hogy bumpoltad a szervert! 💜"
        else:
            desc = "🚀 A szerver sikeresen bumpolva!"

        embed = create_embed(
            title="🚀 Szerver bumpolva!",
            description=desc,
            color=Config.COLOR_SUCCESS,
            footer="Vantiq • Automata Bump",
        )
        embed.add_field(name="🔥 Sorozat", value=f"**{result['current_streak']}**", inline=True)
        embed.add_field(name="🏆 Legjobb sorozat", value=f"**{result['best_streak']}**", inline=True)
        embed.add_field(name="📊 Összes bump", value=f"**{result['total_bumps']}**", inline=True)
        embed.add_field(
            name="⏰ Következő bump",
            value=f"<t:{result['next_bump_at']}:R> (<t:{result['next_bump_at']}:t>)",
            inline=False,
        )

        # Send response in current channel (or bump channel fallback)
        try:
            await message.channel.send(embed=embed)
        except Exception:
            cfg_chan_id = settings.get("channel_id")
            if cfg_chan_id and cfg_chan_id != message.channel.id:
                chan = message.guild.get_channel(cfg_chan_id)
                if isinstance(chan, discord.TextChannel):
                    try:
                        await chan.send(embed=embed)
                    except Exception as e:
                        logger.error("Nem sikerült elküldeni a bump visszajelző embedet: %s", e)

    # =========================================================================
    # SLASH COMMANDS
    # =========================================================================


    # -------------------------------------------------------------------------
    # ADMIN COMMAND GROUP: /bump
    # -------------------------------------------------------------------------

    bump_group = app_commands.Group(
        name="bump",
        description="Automata Bump konfigurációs és kezelő parancsok",
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @bump_group.command(name="setup", description="Az Automata Bump aktuális beállításainak áttekintése.")
    async def bump_setup(self, interaction: discord.Interaction) -> None:
        """Display configuration overview and instructions."""
        if not interaction.guild:
            return

        settings = await self.bot.db.get_bump_settings(interaction.guild.id)
        stats = await self.bot.db.get_bump_stats(interaction.guild.id)

        chan = interaction.guild.get_channel(settings.get("channel_id") or 0)
        role = interaction.guild.get_role(settings.get("ping_role_id") or 0)
        status = "✅ Bekapcsolva" if settings.get("enabled") else "❌ Kikapcsolva"

        embed = create_embed(
            title="🚀 Automata Bump Beállítások",
            description=(
                f"**Rendszer Státusz:** {status}\n"
                f"**Bump Értesítő Csatorna:** {chan.mention if chan else '`Nincs beállítva`'}\n"
                f"**Értesítendő Szerepkör:** {role.mention if role else '`Nincs beállítva`'}\n"
                f"**Türelmi Idő (Grace Period):** **{settings.get('grace_minutes', 15)} perc**\n\n"
                "**Parancsok a konfiguráláshoz:**\n"
                "• `/bump enable` / `/bump disable` - Bekapcsolás / Kikapcsolás\n"
                "• `/bump channel <csatorna>` - Értesítési csatorna beállítása\n"
                "• `/bump role [szerepkör]` - Pingelendő rang megadása vagy törlése\n"
                "• `/bump grace <percek>` - Türelmi idő megadása a streakhez (0-120 perc)\n"
                "• `/bump reset <típus>` - Statisztikák törlése megerősítéssel\n"
                "• `/setup` - Interaktív beállítás"
            ),
            color=Config.COLOR_PRIMARY,
            footer="Vantiq • Automata Bump",
        )
        embed.add_field(name="🔥 Aktuális Streak", value=f"{stats.get('current_streak', 0)}", inline=True)
        embed.add_field(name="🏆 Rekord Streak", value=f"{stats.get('best_streak', 0)}", inline=True)
        embed.add_field(name="📊 Összes Bump", value=f"{stats.get('total_bumps', 0)}", inline=True)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @bump_group.command(name="channel", description="Bump emlékeztető és visszajelző csatorna beállítása.")
    @app_commands.describe(channel="A kívánt szöveges csatorna")
    async def bump_channel(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        if not interaction.guild:
            return

        await self.bot.db.update_bump_settings(interaction.guild.id, channel_id=channel.id)
        logger.info(
            "Bump csatorna módosítva a(z) %s szerveren: #%s (%s) felhasználó: %s",
            interaction.guild.name,
            channel.name,
            channel.id,
            interaction.user,
        )
        await interaction.response.send_message(
            embed=success_embed(
                "Csatorna Beállítva",
                f"A DISBOARD bump emlékeztetők csatornája sikeresen beállítva: {channel.mention}",
            ),
            ephemeral=True,
        )

    @bump_group.command(name="role", description="Bump emlékeztető ping szerepkör beállítása vagy törlése.")
    @app_commands.describe(role="A megjelölendő szerepkör (hagyd üresen a törléshez)")
    async def bump_role(self, interaction: discord.Interaction, role: discord.Role | None = None) -> None:
        if not interaction.guild:
            return

        role_id = role.id if role else None
        await self.bot.db.update_bump_settings(interaction.guild.id, ping_role_id=role_id)

        if role:
            msg = f"A bump értesítő szerepkör beállítva: {role.mention}"
            logger.info("Bump ping role beállítva: @%s (%s) a(z) %s szerveren.", role.name, role.id, interaction.guild.name)
        else:
            msg = "A bump értesítő szerepkör törölve. A bot nem fog senkit pingelni az emlékeztetőkor."
            logger.info("Bump ping role törölve a(z) %s szerveren.", interaction.guild.name)

        await interaction.response.send_message(
            embed=success_embed("Szerepkör Beállítás", msg),
            ephemeral=True,
        )

    @bump_group.command(name="grace", description="Streak türelmi idő (grace period) beállítása percekben.")
    @app_commands.describe(minutes="Türelmi idő percekben (0 - 120 perc, alapértelmezett: 15)")
    async def bump_grace(
        self,
        interaction: discord.Interaction,
        minutes: app_commands.Range[int, 0, 120],
    ) -> None:
        if not interaction.guild:
            return

        await self.bot.db.update_bump_settings(interaction.guild.id, grace_minutes=minutes)
        logger.info(
            "Bump grace period módosítva a(z) %s szerveren: %d perc. Módosította: %s",
            interaction.guild.name,
            minutes,
            interaction.user,
        )
        await interaction.response.send_message(
            embed=success_embed(
                "Türelmi Idő Beállítva",
                f"A bump streak türelmi idő (grace period) sikeresen beállítva: **{minutes} perc**.\n"
                f"Így a streak megmarad, ha az előző bump után legkésőbb **2 óra {minutes} percen belül** megtörténik a következő bump.",
            ),
            ephemeral=True,
        )

    @bump_group.command(name="enable", description="Automata Bump bekapcsolása.")
    async def bump_enable(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return

        await self.bot.db.update_bump_settings(interaction.guild.id, enabled=1)
        logger.info("Bump tracker BEKAPCSOLVA a(z) %s szerveren. Végrehajtó: %s", interaction.guild.name, interaction.user)
        await interaction.response.send_message(
            embed=success_embed(
                "Automata Bump Bekapcsolva",
                "Az Automata Bump sikeresen aktiválva! Mostantól a bot automatikusan figyeli a sikeres `/bump` parancsokat és 2 óra múlva emlékeztetőt küld.",
            ),
            ephemeral=True,
        )

    @bump_group.command(name="disable", description="Automata Bump kikapcsolása.")
    async def bump_disable(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return

        await self.bot.db.update_bump_settings(interaction.guild.id, enabled=0)
        logger.info("Bump tracker KIKAPCSOLVA a(z) %s szerveren. Végrehajtó: %s", interaction.guild.name, interaction.user)
        await interaction.response.send_message(
            embed=warning_embed(
                "Automata Bump Kikapcsolva",
                "Az Automata Bump kikapcsolásra került. A bot nem fogja naplózni a bumpokat és nem küld emlékeztetőt.",
            ),
            ephemeral=True,
        )

    @bump_group.command(name="stats", description="Adminisztrátori bump statisztika és állapot.")
    async def bump_stats_admin(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return

        stats = await self.bot.db.get_bump_stats(interaction.guild.id)
        settings = await self.bot.db.get_bump_settings(interaction.guild.id)
        chan = interaction.guild.get_channel(settings.get("channel_id") or 0)
        role = interaction.guild.get_role(settings.get("ping_role_id") or 0)

        last_bumper_val = f"<@{stats['last_bumper_id']}>" if stats.get("last_bumper_id") else "Nincs"
        last_bump_val = f"<t:{stats['last_bump_at']}:R>" if stats.get("last_bump_at") else "Nincs"
        next_bump_val = f"<t:{stats['next_bump_at']}:R>" if stats.get("next_bump_at") else "Nincs"

        embed = create_embed(
            title="📊 Automata Bump Állapot",
            description=(
                f"**Tracker Státusz:** {'✅ Bekapcsolva' if settings.get('enabled') else '❌ Kikapcsolva'}\n"
                f"**Értesítő csatorna:** {chan.mention if chan else 'Nincs megadva'}\n"
                f"**Ping szerepkör:** {role.mention if role else 'Nincs megadva'}\n"
                f"**Grace period:** {settings.get('grace_minutes', 15)} perc\n\n"
                f"🔥 **Jelenlegi streak:** {stats.get('current_streak', 0)}\n"
                f"🏆 **Legjobb streak:** {stats.get('best_streak', 0)}\n"
                f"📊 **Összesített bumpok:** {stats.get('total_bumps', 0)}\n"
                f"👤 **Utolsó bumper:** {last_bumper_val}\n"
                f"🕒 **Utolsó bump:** {last_bump_val}\n"
                f"⏰ **Következő bump:** {next_bump_val}"
            ),
            color=Config.COLOR_PRIMARY,
            footer="Vantiq • Automata Bump",
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @bump_group.command(name="reset", description="Bump statisztikák törlése megerősítéssel.")
    @app_commands.describe(reset_type="A törölni kívánt statisztika típusa")
    async def bump_reset(
        self,
        interaction: discord.Interaction,
        reset_type: Literal["current_streak", "all_stats"],
    ) -> None:
        if not interaction.guild:
            return

        if reset_type == "current_streak":
            confirm_msg = "⚠️ **Biztosan nullázni szeretnéd az aktuális bump streaket?**"
        else:
            confirm_msg = (
                "⚠️ **FIGYELEM! Biztosan törölni szeretnéd az ÖSSZES bump statisztikát?**\n"
                "Ez törli az aktuális streaket, a rekord (best) streaket és az összesített bump számlálót is!"
            )

        view = ConfirmationView(author_id=interaction.user.id, timeout=60.0)
        await interaction.response.send_message(content=confirm_msg, view=view, ephemeral=True)
        await view.wait()

        if view.value is True:
            await self.bot.db.reset_bump_stats(interaction.guild.id, reset_type)
            logger.info(
                "Bump statisztikák visszaállítva (%s) a(z) %s szerveren. Végrehajtó: %s",
                reset_type,
                interaction.guild.name,
                interaction.user,
            )
            done_desc = (
                "Az aktuális streak sikeresen nullázva."
                if reset_type == "current_streak"
                else "Az összes bump statisztika sikeresen visszaállítva az alapértékekre."
            )
            await interaction.edit_original_response(
                content=None,
                embed=success_embed("Statisztikák Visszaállítva", done_desc),
                view=None,
            )
        else:
            await interaction.edit_original_response(
                content="Művelet megszakítva. A statisztikák változatlanok maradtak.",
                view=None,
            )


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(BumpsCog(bot))
