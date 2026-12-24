"""
Suggestions cog providing modal entry and staff approval flows.
"""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.views.suggestion_views import SuggestionSubmitModal


class SuggestionsCog(commands.Cog, name="Javaslatok"):
    """Közösségi ötletek, javaslatok beküldése és szavaztatása."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    @app_commands.command(name="suggest", description="Új közösségi javaslat beküldése.")
    async def suggest(self, interaction: discord.Interaction) -> None:
        """Opens interactive modal for proposal submission."""
        await interaction.response.send_modal(SuggestionSubmitModal())

    # /suggestionchannel was removed (100 command limit): the channel is set in /setup.


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(SuggestionsCog(bot))
