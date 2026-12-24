"""
Interactive multi-option Poll view with live voting, single-vote enforcement, and ASCII charts.
"""

from __future__ import annotations

import discord
from bot.core.utils import progress_bar, create_embed


class PollOptionButton(discord.ui.Button):
    """Button for casting a vote on a specific poll option."""

    def __init__(self, option_index: int, label: str) -> None:
        super().__init__(
            label=f"{option_index + 1}. {label[:50]}",
            style=discord.ButtonStyle.secondary,
            custom_id=f"poll_opt:{option_index}",
        )
        self.option_index = option_index

    async def callback(self, interaction: discord.Interaction) -> None:
        view: PollView = self.view  # type: ignore
        user_id = interaction.user.id

        # Update vote dictionary
        previous_vote = view.votes.get(user_id)
        if previous_vote == self.option_index:
            await interaction.response.send_message(
                "Már erre az opcióra szavaztál!", ephemeral=True
            )
            return

        view.votes[user_id] = self.option_index
        await view.update_poll_message(interaction)
        await interaction.followup.send(
            f"✅ A szavazatodat rögzítettük erre az opcióra: **{view.options[self.option_index]}**",
            ephemeral=True,
        )


class PollView(discord.ui.View):
    """Interactive Poll view holding voting state and live rendering."""

    def __init__(
        self,
        question: str,
        options: list[str],
        author: discord.User | discord.Member,
        timeout: float = 86400.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.question = question
        self.options = options
        self.author = author
        # user_id -> option_index
        self.votes: dict[int, int] = {}
        self.message: discord.Message | None = None

        for idx, opt in enumerate(options):
            self.add_item(PollOptionButton(option_index=idx, label=opt))

    def render_embed(self) -> discord.Embed:
        """Render poll embed with live percentages and progress bars."""
        total_votes = len(self.votes)
        description_lines = [f"**Kérdés:** {self.question}\n"]

        # Count votes per option
        counts = [0] * len(self.options)
        for opt_idx in self.votes.values():
            if 0 <= opt_idx < len(counts):
                counts[opt_idx] += 1

        for idx, opt_name in enumerate(self.options):
            count = counts[idx]
            bar = progress_bar(count, total_votes, length=12)
            description_lines.append(
                f"**{idx + 1}. {opt_name}**\n{bar} ({count} szavazat)\n"
            )

        embed = create_embed(
            title="📊 Szavazás (Poll)",
            description="\n".join(description_lines),
            author=self.author,
            footer=f"Összes szavazat: {total_votes} • Egy felhasználó csak egy szavazatot adhat le.",
        )
        return embed

    async def update_poll_message(self, interaction: discord.Interaction) -> None:
        """Refresh the embed upon receiving a vote."""
        await interaction.response.defer()
        embed = self.render_embed()
        if interaction.message:
            await interaction.message.edit(embed=embed, view=self)

    async def on_timeout(self) -> None:
        """Disable buttons and mark poll as closed when duration passes."""
        for item in self.children:
            item.disabled = True
        if self.message:
            embed = self.render_embed()
            embed.title = "📊 Szavazás (Lezárult)"
            try:
                await self.message.edit(embed=embed, view=self)
            except Exception:
                pass
