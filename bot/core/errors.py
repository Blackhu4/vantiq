"""
Global error handling for slash commands and traditional commands.
Catches Discord API errors, permission faults, and logs exceptions without leaking stacktraces.
"""

from __future__ import annotations

import logging
import traceback
import discord
from discord import app_commands

from bot.core.utils import error_embed
from bot.core.i18n import t
from bot.core.reply_language import literal
from bot.core.texts import web_problem
from bot.services.webdata import WebError

logger = logging.getLogger("bot.errors")


async def handle_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
) -> None:
    """Central handler for all slash command errors."""
    # discord.py calls the tree handler even after a cog handled the error.
    if getattr(interaction, "extras", {}).get("error_handled"):
        return
    # Slash error text is determined by the guild, not by the browser's locale.
    try:
        lang = await interaction.client.db.get_language(interaction.guild_id)
    except (AttributeError, KeyError):
        lang = "en"
    def msg(en: str, hu: str) -> str:
        return hu if lang == "hu" else en

    # Unwrap original exception if wrapped
    original = getattr(error, "original", error)

    if isinstance(error, app_commands.CommandOnCooldown):
        message = msg(f"This command is on cooldown. Try again in **{error.retry_after:.1f}** seconds.",
                      f"Ez a parancs még töltődik! Próbáld újra **{error.retry_after:.1f}** másodperc múlva.")
        embed = error_embed(msg("Command cooldown", "Parancs töltődik"), message)
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    if isinstance(error, app_commands.MissingPermissions):
        perms = ", ".join(f"`{p}`" for p in error.missing_permissions)
        message = msg(f"You don't have permission to run this command.\nRequired: {perms}",
                      f"Nincs jogosultságod a parancshoz!\nSzükséges: {perms}")
        embed = error_embed(msg("Missing permissions", "Hiányzó jogosultság"), message)
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    if isinstance(error, app_commands.BotMissingPermissions):
        perms = ", ".join(f"`{p}`" for p in error.missing_permissions)
        message = msg(f"The bot is missing required permissions: {perms}",
                      f"A botnak nincsenek meg a szükséges jogai: {perms}")
        embed = error_embed(msg("Bot permissions error", "Bot jogosultsági hiba"), message)
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    if isinstance(error, app_commands.CheckFailure):
        embed = error_embed(msg("Access denied", "Hozzáférés megtagadva"),
                            msg("You don't have permission to use this command.",
                                "Nincs jogosultságod a parancs használatához."))
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    if isinstance(original, discord.Forbidden):
        embed = error_embed(msg("Forbidden", "Tiltott művelet"),
                            msg("The server denied the operation. Check the bot's role and permissions.",
                                "A szerver megtagadta a műveletet. Ellenőrizd a bot rangját és jogait."))
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    if isinstance(original, discord.NotFound):
        embed = error_embed(msg("Not found", "Nem található"),
                            msg("The requested user, channel, message or role could not be found.",
                                "A kért felhasználó, csatorna, üzenet vagy rang nem található."))
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    if isinstance(original, WebError):   # an outside service: nothing is wrong with the bot
        text = web_problem(lang, original.kind)
        with literal():
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        return

    # Log unexpected errors to logger with stack trace
    cmd_name = interaction.command.name if interaction.command else "Unknown"
    user_str = f"{interaction.user} (ID: {interaction.user.id})"
    guild_str = f"{interaction.guild.name} (ID: {interaction.guild.id})" if interaction.guild else "DM"
    logger.error(
        "Kezeletlen hiba a /%s parancs futtatásakor! Felhasználó: %s, Szerver: %s\n%s",
        cmd_name,
        user_str,
        guild_str,
        "".join(traceback.format_exception(type(original), original, original.__traceback__)),
    )

    embed = error_embed(
        msg("Internal error", "Belső hiba történt"),
        msg("An unexpected error occurred. Details were recorded in the server logs.",
            "Váratlan hiba történt. A részletek bekerültek a naplófájlba."),
    )
    try:
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            try:
                await interaction.response.send_message(embed=embed, ephemeral=True)
            except discord.HTTPException as http_err:
                if http_err.code in (40060, 10062):
                    await interaction.followup.send(embed=embed, ephemeral=True)
                else:
                    raise
    except Exception as e:
        logger.error("Nem sikerült elküldeni a hibaüzenetet: %s", e)
