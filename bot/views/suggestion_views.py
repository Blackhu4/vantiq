"""
Persistent views and Modals for Community Suggestions with up/down voting and staff decision flows.
"""

from __future__ import annotations

import json
import discord
from discord.ui import Modal, TextInput

from config import Config
from bot.core.utils import error_embed, success_embed, create_embed


class SuggestionSubmitModal(Modal, title="Új Javaslat Beküldése"):
    """Modal for creating a suggestion."""

    suggestion_title = TextInput(
        label="Javaslat Címe",
        placeholder="pl. Új zenei csatorna / Heti játék esték",
        min_length=3,
        max_length=100,
        required=True,
    )
    details = TextInput(
        label="Részletes leírás",
        placeholder="Fejtsd ki bővebben az ötletedet...",
        style=discord.TextStyle.paragraph,
        min_length=10,
        max_length=1500,
        required=True,
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        from bot.core.bot import CommunityBot

        bot: CommunityBot = interaction.client  # type: ignore
        guild = interaction.guild

        if not guild:
            await interaction.response.send_message("Szerver hiba!", ephemeral=True)
            return

        settings = await bot.db.get_guild_settings(guild.id)
        sug_chan_id = settings.get("suggestions_channel_id")
        if not sug_chan_id:
            await interaction.response.send_message(
                embed=error_embed(
                    "Nincs Beállítva",
                    "A szerveren még nincs beállítva javaslat csatorna! Egy adminisztrátor a `/setup` paranccsal állíthatja be.",
                ),
                ephemeral=True,
            )
            return

        target_channel = guild.get_channel(sug_chan_id)
        if not isinstance(target_channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=error_embed("Hiba", "A beállított javaslat csatorna nem található vagy nem szöveges csatorna!"),
                ephemeral=True,
            )
            return

        # Fetch next suggestion ID for guild
        row = await bot.db.fetch_one(
            "SELECT MAX(suggestion_id) as last_id FROM suggestions WHERE guild_id = ?",
            (guild.id,),
        )
        sug_id = (row["last_id"] or 0) + 1 if row else 1

        embed = create_embed(
            title=f"💡 Javaslat #{sug_id}: {self.suggestion_title.value}",
            description=self.details.value,
            color=Config.COLOR_WARNING,
            author=interaction.user,
        )
        embed.add_field(name="Státusz", value="⏳ **Bírálásra vár (Függőben)**", inline=True)
        embed.add_field(name="Szavazatok", value="👍 0 | 👎 0", inline=True)
        embed.set_footer(text=f"Javaslat ID: #{sug_id} • Beküldő ID: {interaction.user.id}")

        msg = await target_channel.send(embed=embed, view=SuggestionVoteView())

        # Save to DB
        import time

        await bot.db.execute(
            """
            INSERT INTO suggestions (guild_id, suggestion_id, channel_id, message_id, user_id, content, status, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?)
            """,
            (
                guild.id,
                sug_id,
                target_channel.id,
                msg.id,
                interaction.user.id,
                f"{self.suggestion_title.value}\n\n{self.details.value}",
                int(time.time()),
            ),
        )

        await interaction.response.send_message(
            embed=success_embed(
                "Javaslat Beküldve",
                f"Köszönjük! A javaslatod sikeresen közzétételre került itt: {target_channel.mention}",
            ),
            ephemeral=True,
        )


class SuggestionDecisionModal(Modal):
    """Modal for Staff to approve or deny a suggestion with reason."""

    decision_reason = TextInput(
        label="Döntés indoklása",
        placeholder="pl. Nagyszerű ötlet, hamarosan megvalósítjuk! / Jelenleg nem megvalósítható.",
        style=discord.TextStyle.paragraph,
        min_length=3,
        max_length=500,
        required=True,
    )

    def __init__(self, action: str) -> None:
        title = "Javaslat Elfogadása" if action == "approve" else "Javaslat Elutasítása"
        super().__init__(title=title)
        self.action = action

    async def on_submit(self, interaction: discord.Interaction) -> None:
        from bot.core.bot import CommunityBot

        bot: CommunityBot = interaction.client  # type: ignore
        msg = interaction.message
        if not msg:
            await interaction.response.send_message("Üzenet nem található!", ephemeral=True)
            return

        db_sug = await bot.db.fetch_one(
            "SELECT * FROM suggestions WHERE message_id = ?", (msg.id,)
        )
        if not db_sug:
            await interaction.response.send_message("Javaslat adat nem található!", ephemeral=True)
            return

        status_text = "Elfogadva" if self.action == "approve" else "Elutasítva"
        status_color = Config.COLOR_SUCCESS if self.action == "approve" else Config.COLOR_ERROR

        embed = msg.embeds[0]
        embed.color = status_color

        # Update or add decision field
        # Keep original fields but update status
        for idx, field in enumerate(embed.fields):
            if field.name == "Státusz":
                icon = "✅" if self.action == "approve" else "❌"
                embed.set_field_at(
                    idx,
                    name="Státusz",
                    value=f"{icon} **{status_text}** (Bírálta: {interaction.user.mention})",
                    inline=True,
                )

        embed.add_field(name="Bírálói Indoklás", value=self.decision_reason.value, inline=False)

        await bot.db.execute(
            "UPDATE suggestions SET status = ?, reason = ? WHERE message_id = ?",
            (status_text, self.decision_reason.value, msg.id),
        )

        await msg.edit(embed=embed)
        await interaction.response.send_message(
            embed=success_embed("Kész", f"A javaslat státusza frissítve: **{status_text}**"),
            ephemeral=True,
        )


class SuggestionManageView(discord.ui.View):
    """Temporary ephemeral view allowing staff to choose Approve or Deny."""

    @discord.ui.button(label="Elfogadás", style=discord.ButtonStyle.success, emoji="✅")
    async def approve_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(SuggestionDecisionModal(action="approve"))

    @discord.ui.button(label="Elutasítás", style=discord.ButtonStyle.danger, emoji="❌")
    async def deny_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(SuggestionDecisionModal(action="deny"))


class SuggestionVoteView(discord.ui.View):
    """Persistent View handling Upvotes, Downvotes, and Staff Management."""

    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Támogatom",
        style=discord.ButtonStyle.secondary,
        emoji="👍",
        custom_id="suggestion:upvote",
    )
    async def upvote_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.process_vote(interaction, vote_type="up")

    @discord.ui.button(
        label="Nem támogatom",
        style=discord.ButtonStyle.secondary,
        emoji="👎",
        custom_id="suggestion:downvote",
    )
    async def downvote_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.process_vote(interaction, vote_type="down")

    @discord.ui.button(
        label="Kezelés",
        style=discord.ButtonStyle.primary,
        emoji="⚙️",
        custom_id="suggestion:manage",
    )
    async def manage_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        # Check permissions: Manage Guild or Staff role
        from bot.core.bot import CommunityBot

        bot: CommunityBot = interaction.client  # type: ignore

        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return

        settings = await bot.db.get_guild_settings(interaction.guild.id)
        staff_role_id = settings.get("staff_role_id")

        is_staff = interaction.user.guild_permissions.manage_guild
        if staff_role_id and not is_staff:
            is_staff = any(r.id == staff_role_id for r in interaction.user.roles)

        if not is_staff:
            await interaction.response.send_message(
                embed=error_embed(
                    "Nincs Jogosultságod",
                    "Csak a vezetőség (Staff / Admin) bírálhatja el a javaslatokat!",
                ),
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            "Válaszd ki a javaslat bírálatának eredményét:",
            view=SuggestionManageView(),
            ephemeral=True,
        )

    async def process_vote(self, interaction: discord.Interaction, vote_type: str) -> None:
        from bot.core.bot import CommunityBot

        bot: CommunityBot = interaction.client  # type: ignore
        msg = interaction.message
        if not msg:
            await interaction.response.send_message("Hiba!", ephemeral=True)
            return

        sug = await bot.db.fetch_one(
            "SELECT * FROM suggestions WHERE message_id = ?", (msg.id,)
        )
        if not sug:
            await interaction.response.send_message("Javaslat nem található az adatbázisban!", ephemeral=True)
            return

        user_id = interaction.user.id
        upvotes: list[int] = json.loads(sug.get("upvotes") or "[]")
        downvotes: list[int] = json.loads(sug.get("downvotes") or "[]")

        if vote_type == "up":
            if user_id in upvotes:
                upvotes.remove(user_id)  # Toggle off
                vote_msg = "Visszavontad a támogató szavazatodat."
            else:
                upvotes.append(user_id)
                if user_id in downvotes:
                    downvotes.remove(user_id)
                vote_msg = "Támogattad a javaslatot! 👍"
        else:
            if user_id in downvotes:
                downvotes.remove(user_id)  # Toggle off
                vote_msg = "Visszavontad a nem támogató szavazatodat."
            else:
                downvotes.append(user_id)
                if user_id in upvotes:
                    upvotes.remove(user_id)
                vote_msg = "Ellenszavazatot adtál le! 👎"

        await bot.db.execute(
            "UPDATE suggestions SET upvotes = ?, downvotes = ? WHERE message_id = ?",
            (json.dumps(upvotes), json.dumps(downvotes), msg.id),
        )

        # Update embed votes field
        embed = msg.embeds[0]
        for idx, field in enumerate(embed.fields):
            if field.name == "Szavazatok":
                embed.set_field_at(
                    idx,
                    name="Szavazatok",
                    value=f"👍 {len(upvotes)} | 👎 {len(downvotes)}",
                    inline=True,
                )

        await msg.edit(embed=embed)
        await interaction.response.send_message(vote_msg, ephemeral=True)
