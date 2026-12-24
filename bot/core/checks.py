"""
Security, permission, and hierarchy checks for moderation and administrative actions.
"""

from __future__ import annotations

import discord
from discord import app_commands
from config import Config


def can_moderate(
    interaction: discord.Interaction,
    target: discord.Member,
) -> tuple[bool, str]:
    """
    Perform rigorous hierarchy and permission checks before executing any moderation action.
    Returns (True, "") if the action is permitted, or (False, "Reason") if blocked.
    """
    if not interaction.guild:
        return False, "Ez a parancs csak szerveren használható!"

    executor = interaction.user
    if not isinstance(executor, discord.Member):
        return False, "Érvénytelen végrehajtó!"

    bot_member = interaction.guild.me

    # 1. Target is self
    if target.id == executor.id:
        return False, "Nem hajthatsz végre moderációs műveletet saját magad ellen!"

    # 2. Target is Bot itself
    if target.id == bot_member.id:
        return False, "A bot nem hajthat végre moderációs műveletet saját maga ellen!"

    # 3. Target is Bot Owner
    if Config.is_owner(target.id):
        return False, "A bot tulajdonosát nem lehet moderálni!"

    # 4. Target is Guild Owner
    if target.id == interaction.guild.owner_id:
        return False, "A szerver tulajdonosát nem lehet moderálni!"

    # 5. Role hierarchy: Executor vs Target
    if executor.id != interaction.guild.owner_id and target.top_role >= executor.top_role:
        return (
            False,
            f"A célszemély rangja ({target.top_role.mention}) magasabb vagy egyenlő a te legmagasabb rangoddal ({executor.top_role.mention})!",
        )

    # 6. Role hierarchy: Bot vs Target
    if target.top_role >= bot_member.top_role:
        return (
            False,
            f"A bot legmagasabb rangja ({bot_member.top_role.mention}) alacsonyabb vagy egyenlő a célszemély rangjánál ({target.top_role.mention}), így nem tudja végrehajtani a műveletet!",
        )

    return True, ""


def is_owner():
    """App command check that validates whether the user is the configured Bot Owner."""
    async def predicate(interaction: discord.Interaction) -> bool:
        if Config.is_owner(interaction.user.id):
            return True
        return False

    # Mark owner-only commands for public catalogue auto-discovery; the check
    # remains authoritative and never grants permission through the website.
    predicate.__vantiq_developer_only__ = True
    return app_commands.check(predicate)
