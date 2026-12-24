"""
Temporary voice channels ("Join to Create") with automated creation,
deletion upon empty, and complete channel owner controls (lock, unlock, limit, rename, permit, reject).
"""

from __future__ import annotations

import time
import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.utils import change_rules, info_embed, success_embed
from bot.views.tempvoice_views import TempVoiceControlView


class TempVoiceCog(commands.Cog, name="Temp Voice"):
    """Dinamikus, ideiglenes privát hangszobák kezelése."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        """Handle automatic creation and deletion of temporary voice rooms."""
        guild = member.guild
        settings = await self.bot.db.get_guild_settings(guild.id)
        generator_id = settings.get("tempvoice_channel_id")

        # 1. User joins the 'Join to Create' channel
        if after.channel and after.channel.id == generator_id:
            category = after.channel.category
            new_channel_name = f"🔊 {member.display_name} szobája"

            overwrites = {
                guild.default_role: discord.PermissionOverwrite(connect=True),
                member: discord.PermissionOverwrite(
                    connect=True, manage_channels=True, move_members=True
                ),
            }

            try:
                new_channel = await guild.create_voice_channel(
                    name=new_channel_name,
                    category=category,
                    overwrites=overwrites,
                    reason=f"Temp voice létrehozva: {member}",
                )

                # Move user to the created room
                await member.move_to(new_channel)

                # Record in database
                await self.bot.db.execute(
                    "INSERT INTO temp_voice (channel_id, guild_id, owner_id, created_at) VALUES (?, ?, ?, ?)",
                    (new_channel.id, guild.id, member.id, int(time.time())),
                )

                # Send control view to the channel's text chat
                embed = info_embed(
                    f"Üdv a saját szobádban, {member.display_name}!",
                    "Te vagy a szoba tulajdonosa. Az alábbi gombokkal vagy a `/voice` parancsokkal testreszabhatod a szobádat.",
                )
                view = TempVoiceControlView(owner_id=member.id, voice_channel=new_channel)
                await new_channel.send(embed=embed, view=view)

            except Exception:
                pass

        # 2. Cleanup empty temporary channels
        if before.channel:
            row = await self.bot.db.fetch_one(
                "SELECT * FROM temp_voice WHERE channel_id = ?", (before.channel.id,)
            )
            if row and len(before.channel.members) == 0:
                try:
                    await before.channel.delete(reason="Temp voice kiürült, automatikus törlés.")
                    await self.bot.db.execute(
                        "DELETE FROM temp_voice WHERE channel_id = ?", (before.channel.id,)
                    )
                except Exception:
                    pass

    # =========================================================================
    # SLASH COMMANDS FOR TEMP VOICE
    # =========================================================================

    voice_group = app_commands.Group(name="voice", description="Saját hangszoba kezelése")

    async def _get_owned_voice(
        self, interaction: discord.Interaction
    ) -> discord.VoiceChannel | None:
        """Helper to ensure user is inside their own temp voice channel."""
        if not isinstance(interaction.user, discord.Member) or not interaction.user.voice:
            await interaction.response.send_message("Nem vagy bent egyetlen hangszobában sem!", ephemeral=True)
            return None

        channel = interaction.user.voice.channel
        if not isinstance(channel, discord.VoiceChannel):
            return None

        row = await self.bot.db.fetch_one(
            "SELECT * FROM temp_voice WHERE channel_id = ?", (channel.id,)
        )
        if not row or (row["owner_id"] != interaction.user.id and not interaction.permissions.administrator):
            await interaction.response.send_message(
                "❌ Nem te vagy ennek a hangszobának a tulajdonosa!", ephemeral=True
            )
            return None

        return channel

    @voice_group.command(name="lock", description="Szoba lezárása (csak engedéllyel lehet belépni).")
    async def voice_lock(self, interaction: discord.Interaction) -> None:
        chan = await self._get_owned_voice(interaction)
        if not chan or not interaction.guild:
            return

        await change_rules(chan, interaction.guild.default_role, connect=False)
        await interaction.response.send_message(
            embed=success_embed("Szoba Lezárva", "A szobádat sikeresen zároltad!"), ephemeral=True
        )

    @voice_group.command(name="unlock", description="Szoba megnyitása mindenki számára.")
    async def voice_unlock(self, interaction: discord.Interaction) -> None:
        chan = await self._get_owned_voice(interaction)
        if not chan or not interaction.guild:
            return

        await change_rules(chan, interaction.guild.default_role, connect=True)
        await interaction.response.send_message(
            embed=success_embed("Szoba Feloldva", "A szobád mostantól nyitott mindenki számára."),
            ephemeral=True,
        )

    @voice_group.command(name="permit", description="Belépési engedély adása egy felhasználónak.")
    @app_commands.describe(member="Az engedélyezendő felhasználó")
    async def voice_permit(self, interaction: discord.Interaction, member: discord.Member) -> None:
        chan = await self._get_owned_voice(interaction)
        if not chan:
            return

        await change_rules(chan, member, connect=True)
        await interaction.response.send_message(
            embed=success_embed("Engedélyezve", f"{member.mention} mostantól beléphet a szobádba!"),
            ephemeral=True,
        )

    @voice_group.command(name="reject", description="Felhasználó kitiltása a szobádból és kidobása.")
    @app_commands.describe(member="A kitiltandó felhasználó")
    async def voice_reject(self, interaction: discord.Interaction, member: discord.Member) -> None:
        chan = await self._get_owned_voice(interaction)
        if not chan:
            return

        await change_rules(chan, member, connect=False)
        if member.voice and member.voice.channel == chan:
            try:
                await member.move_to(None)  # Disconnect
            except Exception:
                pass

        await interaction.response.send_message(
            embed=success_embed("Kitiltva", f"{member.mention} ki lett tiltva a szobádból."),
            ephemeral=True,
        )


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(TempVoiceCog(bot))
