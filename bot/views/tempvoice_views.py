"""
Interactive control panel for temporary voice channels (lock, unlock, limit, rename).
"""

from __future__ import annotations

import discord
from discord.ui import Modal, TextInput
from bot.core.utils import change_rules, success_embed, warning_embed


class VoiceRenameModal(Modal, title="Voice Szoba Átnevezése"):
    """Modal allowing voice channel owner to change channel name."""

    channel_name = TextInput(
        label="Új szobanév",
        placeholder="pl. Chill & Játék / Zene sarok",
        min_length=2,
        max_length=40,
        required=True,
    )

    def __init__(self, voice_channel: discord.VoiceChannel) -> None:
        super().__init__()
        self.voice_channel = voice_channel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.voice_channel.edit(name=self.channel_name.value)
        await interaction.response.send_message(
            embed=success_embed("Átnevezve", f"A szobád új neve: `{self.channel_name.value}`"),
            ephemeral=True,
        )


class VoiceLimitModal(Modal, title="Felhasználói Létszámkorlát"):
    """Modal to set channel user limit."""

    limit = TextInput(
        label="Maximális létszám (0 = korlátlan, 1-99)",
        placeholder="0",
        min_length=1,
        max_length=2,
        required=True,
    )

    def __init__(self, voice_channel: discord.VoiceChannel) -> None:
        super().__init__()
        self.voice_channel = voice_channel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            val = int(self.limit.value)
            if not (0 <= val <= 99):
                raise ValueError()
        except ValueError:
            await interaction.response.send_message("❌ Kérlek 0 és 99 közötti számot adj meg!", ephemeral=True)
            return

        await self.voice_channel.edit(user_limit=val)
        txt = "korlátlan" if val == 0 else f"{val} fő"
        await interaction.response.send_message(
            embed=success_embed("Létszám Beállítva", f"A szoba létszámkorlátja: **{txt}**"),
            ephemeral=True,
        )


class TempVoiceControlView(discord.ui.View):
    """Voice Room Owner Panel."""

    def __init__(self, owner_id: int, voice_channel: discord.VoiceChannel) -> None:
        super().__init__(timeout=None)
        self.owner_id = owner_id
        self.voice_channel = voice_channel

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id and not interaction.permissions.administrator:
            await interaction.response.send_message(
                "❌ Csak a szoba tulajdonosa kezelheti ezeket a beállításokat!",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Zárolás", style=discord.ButtonStyle.danger, emoji="🔒")
    async def lock_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await change_rules(self.voice_channel, interaction.guild.default_role, connect=False)  # type: ignore[union-attr]
        await interaction.response.send_message(
            embed=warning_embed("Szoba Lezárva", "Mostantól senki sem tud csatlakozni a szobához!"),
            ephemeral=True,
        )

    @discord.ui.button(label="Feloldás", style=discord.ButtonStyle.success, emoji="🔓")
    async def unlock_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await change_rules(self.voice_channel, interaction.guild.default_role, connect=True)  # type: ignore[union-attr]
        await interaction.response.send_message(
            embed=success_embed("Szoba Feloldva", "Mostantól bárki csatlakozhat a szobához."),
            ephemeral=True,
        )

    @discord.ui.button(label="Átnevezés", style=discord.ButtonStyle.secondary, emoji="✏️")
    async def rename_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(VoiceRenameModal(self.voice_channel))

    @discord.ui.button(label="Limit", style=discord.ButtonStyle.secondary, emoji="👥")
    async def limit_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(VoiceLimitModal(self.voice_channel))
