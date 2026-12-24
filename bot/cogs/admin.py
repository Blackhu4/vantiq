"""
Administrative configurations (/setup, /setup) and Bot Owner diagnostics (/sync, /reload, /botstatus, /guilds).
"""

from __future__ import annotations


import discord
from discord import app_commands
from discord.ext import commands

from bot.core.bot import CommunityBot
from bot.services import presence
from bot.core.checks import is_owner
from bot.core.i18n import LANGUAGES, t
from bot.core.utils import create_embed, success_embed, error_embed
from bot.core.reply_language import literal
from bot.views.setup_views import SetupView, home, load
from config import Config


class AdminCog(commands.Cog, name="Adminisztráció"):
    """Szerver adminisztráció, interaktív beállítási varázsló és bot tulajdonosi parancsok."""

    def __init__(self, bot: CommunityBot) -> None:
        self.bot = bot

    @app_commands.command(name="setup", description="Interaktív adminisztrációs beállító felület megnyitása.")
    @app_commands.default_permissions(administrator=True)
    async def setup_view(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return

        lang = await self.bot.db.get_language(interaction.guild.id)
        view = SetupView(interaction.user.id, lang, await load(self.bot, interaction.guild.id))
        with literal():
            await interaction.response.send_message(embed=await home(self.bot, interaction.guild, lang), view=view, ephemeral=True)

    @app_commands.command(name="language", description="A bot nyelve ezen a szerveren / Bot language for this server.")
    @app_commands.choices(language=[app_commands.Choice(name=v, value=k) for k, v in LANGUAGES.items()])
    @app_commands.describe(language="Language")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def set_language(self, interaction: discord.Interaction, language: app_commands.Choice[str]) -> None:
        assert interaction.guild is not None
        await self.bot.db.update_guild_settings(interaction.guild.id, language=language.value)
        await interaction.response.send_message(t(language.value, "lang_set", language_name=language.name))

    # =========================================================================
    # BOT OWNER DIAGNOSTIC COMMANDS
    # =========================================================================

    owner_group = app_commands.Group(
        name="owner",
        description="Bot fejlesztői diagnosztikai parancsok (csak bot tulajdonosok)",
    )


    async def _resolve_gid(self, interaction: discord.Interaction, raw: str | None) -> int | None:
        raw = (raw or "").strip()
        if not raw and interaction.guild:
            return interaction.guild.id
        if raw.isdigit():
            return int(raw)
        await interaction.response.send_message(
            embed=error_embed("Érvénytelen ID", "Adj meg egy érvényes szerver ID-t (csak számok)."), ephemeral=True
        )
        return None

    @owner_group.command(name="sync", description="Slash commandok szinkronizálása és stale guild parancsok tisztítása.")
    @is_owner()
    async def owner_sync(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        if Config.GUILD_COMMANDS:
            count = await self.bot.command_languages.sync_all(force=True)
            msg = f"Sikeresen frissítve **{count}** szerveren."
        else:
            synced = await self.bot.command_languages.sync_global()
            msg = f"Sikeresen szinkronizálva **{synced}** globális slash parancs!"
        await interaction.followup.send(
            embed=success_embed("Szinkronizáció Kész", msg)
        )

    @owner_group.command(name="reload", description="Egy modul (Cog) menet közbeni újratöltése.")
    @app_commands.describe(cog_name="A modul neve (pl. moderation, tickets, automod)")
    @is_owner()
    async def owner_reload(self, interaction: discord.Interaction, cog_name: str) -> None:
        await interaction.response.defer(ephemeral=True)
        full_name = f"bot.cogs.{cog_name.lower()}"
        try:
            await self.bot.reload_extension(full_name)
            await interaction.followup.send(
                embed=success_embed("Újratöltve", f"A(z) `{full_name}` modul sikeresen újra lett töltve!")
            )
        except Exception as e:
            await interaction.followup.send(
                embed=error_embed("Hiba", f"Nem sikerült újratölteni: `{e}`")
            )

    @owner_group.command(name="botstatus", description="A bot állapotának (Presence) beállítása.")
    @app_commands.describe(
        activity_type="Tevékenység típusa",
        text="Megjelenítendő szöveg",
    )
    @app_commands.choices(
        activity_type=[
            app_commands.Choice(name="Watching (Nézi)", value="watching"),
            app_commands.Choice(name="Playing (Játszik)", value="playing"),
            app_commands.Choice(name="Listening (Hallgatja)", value="listening"),
        ]
    )
    @is_owner()
    async def owner_botstatus(
        self,
        interaction: discord.Interaction,
        activity_type: app_commands.Choice[str],
        text: str,
    ) -> None:
        text = text[:presence.LIMIT]
        await self.bot.db.set_state("presence", {"type": activity_type.value, "text": text})   # kept after a restart
        await presence.apply(self.bot, force=True)
        await interaction.response.send_message(
            embed=success_embed("Állapot Frissítve", f"Új státusz: `{activity_type.name} {text}`"),
            ephemeral=True,
        )

    @owner_group.command(name="guilds", description="A bot által kiszolgált szerverek listája.")
    @is_owner()
    async def owner_guilds(self, interaction: discord.Interaction) -> None:
        guilds = self.bot.guilds
        lines = [f"• **{g.name}** (`{g.id}`) - 👥 {g.member_count} tag" for g in guilds[:25]]

        embed = create_embed(
            title=f"🌐 Csatlakoztatott Szerverek ({len(guilds)} db)",
            description="\n".join(lines),
            color=Config.COLOR_PRIMARY,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: CommunityBot) -> None:
    await bot.add_cog(AdminCog(bot))
