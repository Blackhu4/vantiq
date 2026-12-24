"""
Polls cog allowing interactive single-choice voting with progress bar charts.
"""

from __future__ import annotations

import datetime

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.utils import parse_duration
from bot.views.poll_views import PollView


class PollsCog(commands.Cog, name="Szavazás"):
    """Interaktív szavazások indítása és kezelése."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    @app_commands.command(name="poll", description="Új interaktív szavazás indítása.")
    @app_commands.describe(
        question="A szavazás kérdése",
        option1="1. Válaszlehetőség",
        option2="2. Válaszlehetőség",
        option3="3. Válaszlehetőség (opcionális)",
        option4="4. Válaszlehetőség (opcionális)",
        duration="Szavazás hossza (pl. 10m, 1h, 1d) - alapértelmezett: 24h",
    )
    async def poll(
        self,
        interaction: discord.Interaction,
        question: str,
        option1: str,
        option2: str,
        option3: str | None = None,
        option4: str | None = None,
        duration: str = "24h",
    ) -> None:
        if interaction.guild is None:   # the bot can't edit a message there later, so Discord's own poll counts the votes
            hours = min(768, max(1, round((parse_duration(duration) or 86400) / 3600)))
            poll = discord.Poll(question[:300], datetime.timedelta(hours=hours))
            for option in filter(None, (option1, option2, option3, option4)):
                poll.add_answer(text=option[:55])
            await interaction.response.send_message(poll=poll)
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Csak szöveges csatornában indítható!", ephemeral=True)
            return

        options = [option1, option2]
        if option3:
            options.append(option3)
        if option4:
            options.append(option4)

        seconds = parse_duration(duration) or 86400

        view = PollView(
            question=question,
            options=options,
            author=interaction.user,
            timeout=float(seconds),
        )
        embed = view.render_embed()

        await interaction.response.send_message("Szavazás közzététele...", ephemeral=True)
        msg = await channel.send(embed=embed, view=view)
        view.message = msg


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(PollsCog(bot))
