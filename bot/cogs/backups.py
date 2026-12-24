"""Server backups: /backup create | list | load | delete. Logic lives in bot/services/backups.py."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.core.utils import create_embed, success_embed, error_embed
from bot.services import backups
from bot.views.confirmation_views import ConfirmationView
from config import Config


class BackupsCog(commands.Cog, name="Backups"):
    """Szerver struktúra mentése és visszaállítása."""

    backup = app_commands.Group(name="backup", description="Szerver mentések (rangok, csatornák, jogok, kitiltások).",
                                default_permissions=discord.Permissions(administrator=True), guild_only=True)

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    @backup.command(name="create", description="Mentés készítése a szerver jelenlegi felépítéséről.")
    @app_commands.describe(name="A mentés neve (opcionális)")
    async def create(self, interaction: discord.Interaction, name: str | None = None) -> None:
        guild = interaction.guild
        assert guild is not None
        limit = Config.MAX_BACKUPS
        if len(await backups.list_for(self.bot, guild.id)) >= limit:
            await interaction.response.send_message(embed=error_embed(
                "Elérted a limitet", f"Legfeljebb **{limit}** mentés tárolható. Törölj egyet (`/backup delete`)."), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        bid = await backups.create(self.bot, guild, name or "", interaction.user.id)
        await interaction.followup.send(embed=success_embed("Mentés kész", f"Azonosító: **#{bid}**"), ephemeral=True)

    @backup.command(name="list", description="A szerver mentései.")
    async def list_cmd(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        rows = await backups.list_for(self.bot, interaction.guild.id)
        lines = [f"**#{r['id']}** · {discord.utils.escape_markdown(r['name'])} · <t:{r['created_at']}:R>\n"
                 f"> {r['roles']} rang · {r['categories']} kategória · {r['channels']} csatorna · {r['bans']} ban"
                 for r in rows[:15]]
        await interaction.response.send_message(embed=create_embed(
            title=f"🗄️ Mentések ({len(rows)})", description="\n".join(lines) or "*Még nincs mentés.* → `/backup create`",
            color=Config.COLOR_PRIMARY), ephemeral=True)

    @backup.command(name="load", description="Mentés visszaállítása - MINDEN jelenlegi csatornát és rangot töröl!")
    @app_commands.describe(backup_id="A mentés azonosítója (/backup list)")
    async def load(self, interaction: discord.Interaction, backup_id: int) -> None:
        guild = interaction.guild
        assert guild is not None
        if interaction.user.id != guild.owner_id:
            await interaction.response.send_message(
                embed=error_embed("Csak a tulajdonos", "Visszaállítást csak a szerver tulajdonosa indíthat."), ephemeral=True)
            return
        data = await backups.load(self.bot, guild.id, backup_id)
        if data is None:
            await interaction.response.send_message(embed=error_embed("Nincs ilyen mentés", f"#{backup_id}"), ephemeral=True)
            return
        view = ConfirmationView(interaction.user.id, confirm_label="Igen, mindent felülír", cancel_label="Mégse")
        await interaction.response.send_message(embed=error_embed(
            "⚠️ Visszafordíthatatlan",
            f"A **#{backup_id}** mentés visszaállítása **törli az összes csatornát és rangot**, majd újraépíti őket. "
            "Az üzenetek elvesznek."), view=view, ephemeral=True)
        await view.wait()
        if not view.value:
            return
        if not backups.start_restore(guild, data):
            await interaction.followup.send(embed=error_embed("Már fut", "Egy visszaállítás már folyamatban van."), ephemeral=True)

    @backup.command(name="delete", description="Mentés törlése.")
    @app_commands.describe(backup_id="A mentés azonosítója (/backup list)")
    async def delete(self, interaction: discord.Interaction, backup_id: int) -> None:
        assert interaction.guild is not None
        ok = await backups.delete(self.bot, interaction.guild.id, backup_id)
        await interaction.response.send_message(
            embed=success_embed("Törölve", f"#{backup_id}") if ok else error_embed("Nincs ilyen mentés", f"#{backup_id}"),
            ephemeral=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(BackupsCog(bot))
