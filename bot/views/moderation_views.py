"""
UI Views for Moderation interactions and warning revocations.
"""

from __future__ import annotations

import discord
from bot.core.utils import success_embed, error_embed


class WarnRevokeButton(discord.ui.Button):
    """Button to revoke a specific warning right from a warnings list."""

    def __init__(self, warn_id: int, user_id: int) -> None:
        super().__init__(
            label=f"Warn #{warn_id} Törlése",
            style=discord.ButtonStyle.danger,
            emoji="🗑️",
        )
        self.warn_id = warn_id
        self.target_user_id = user_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.permissions.moderate_members:
            await interaction.response.send_message(
                embed=error_embed("Nincs Jogosultságod", "Nincs moderátori jogosultságod!"),
                ephemeral=True,
            )
            return

        from bot.core.bot import CommunityBot

        bot: CommunityBot = interaction.client  # type: ignore

        if not interaction.guild:
            return

        deleted = await bot.db.delete_warning(interaction.guild.id, self.warn_id)
        if deleted:
            self.disabled = True
            await interaction.response.edit_message(view=self.view)
            await interaction.followup.send(
                embed=success_embed(
                    "Figyelmeztetés Törölve",
                    f"A(z) #{self.warn_id} azonosítójú figyelmeztetés sikeresen törölve lett!",
                ),
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                embed=error_embed("Hiba", "Ez a figyelmeztetés már nem található!"),
                ephemeral=True,
            )


class WarningsListView(discord.ui.View):
    """View attached to /warn list embed with delete buttons."""

    def __init__(self, warnings: list[dict], user_id: int) -> None:
        super().__init__(timeout=120)
        # Add up to 5 buttons for the most recent warnings
        for w in warnings[:5]:
            self.add_item(WarnRevokeButton(warn_id=w["id"], user_id=user_id))
