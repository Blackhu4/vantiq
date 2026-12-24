"""
Interactive confirmation views with Confirm and Cancel buttons.
Enforces that only the originating user can respond.
"""

from __future__ import annotations

import discord


class ConfirmationView(discord.ui.View):
    """Two-button confirmation dialog."""

    def __init__(
        self,
        author_id: int,
        timeout: float = 60.0,
        confirm_label: str = "Megerősítés",
        cancel_label: str = "Mégse",
    ) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.value: bool | None = None

        # Update button labels
        self.confirm_button.label = confirm_label
        self.cancel_button.label = cancel_label

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "❌ Ezt a megerősítést csak a parancsot kezdeményező felhasználó használhatja!",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Megerősítés", style=discord.ButtonStyle.danger, emoji="⚠️")
    async def confirm_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self.value = True
        self.stop()
        await interaction.response.defer()

    @discord.ui.button(label="Mégse", style=discord.ButtonStyle.secondary, emoji="✖️")
    async def cancel_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        self.value = False
        self.stop()
        await interaction.response.defer()
