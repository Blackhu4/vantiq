"""The join button under a giveaway."""
from __future__ import annotations

import discord

from bot.core.reply_language import literal
from bot.services import giveaways


class GiveawayView(discord.ui.View):
    """Works after a restart too: the giveaway is found by its message."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Jelentkezés", style=discord.ButtonStyle.primary, emoji="🎉", custom_id="giveaway:join_default")
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        bot = interaction.client
        if interaction.message is None or not isinstance(interaction.user, discord.Member):
            return
        lang = await bot.db.get_language(interaction.guild_id)  # type: ignore[attr-defined]
        answer, ga = await giveaways.toggle(bot, interaction.user, interaction.message.id, lang)
        with literal():
            if ga is None:
                await interaction.response.send_message(answer, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                return
            await interaction.response.edit_message(view=giveaways.view(ga, lang))
            await interaction.followup.send(answer, ephemeral=True)
