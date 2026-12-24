"""The bot added to a person's own account: these commands work in every server, group chat and direct message.

There the bot sees no server: no members, roles or settings. ``enter()`` gives such a command the *personal world*, a server
with the ID 0, no guild object and the language of the person's Discord. So coins, games and marriages work there too, apart
from every real server. Nothing that manages, moderates or needs a server is in the list, and the command tree refuses the rest.
"""
from __future__ import annotations

import contextvars
from typing import Any

import discord

from config import Config

PERSONAL = 0
LANGUAGES = {"hu": "hu", "de": "de", "ja": "ja"}
viewer: contextvars.ContextVar[str | None] = contextvars.ContextVar("vantiq_viewer_language", default=None)

# A group means everything in it, except what is in SERVER_ONLY.
COMMANDS = {
    "help", "about", "ping", "invite", "mydata", "deletedata", "userinfo", "avatar",
    "fun", "roleplay", "game", "Quote", "poll", "remind",
    "currency", "define", "text", "tts", "download", "website", "github", "search", "gif", "media", "audio",
    "minecraft", "steam", "fortnite", "lastfm", "nameday today", "nameday find",
    "eco balance", "eco daily", "eco work", "eco weekly", "eco busk", "eco pay", "eco cooldowns", "eco quests", "eco bank", "eco business", "eco explore", "eco zoo", "eco sell", "eco games",
}
SERVER_ONLY = {"fun rateserver", "game leaderboard", "game counting", "game wordchain", "audio off", "minecraft status"}
# Stored data is everybody's right, so these also answer people who only share a server with the bot.
DM_FOR_ALL = {"mydata", "deletedata"}


def works(name: str) -> bool:
    """Can this command (full name) be used without a server?"""
    return name not in SERVER_ONLY and (name in COMMANDS or any(name.startswith(c + " ") for c in COMMANDS))


def personal(interaction: Any) -> bool:
    return interaction.guild_id in (None, PERSONAL)


def enter(interaction: discord.Interaction) -> None:
    """Called for every new interaction, before anything reads it."""
    owners = interaction._integration_owners
    guest = bool(interaction.guild_id and owners and 0 not in owners and interaction._state._get_guild(interaction.guild_id) is None)
    if interaction.guild_id and not guest:
        viewer.set(None)
        return
    if isinstance(interaction.user, discord.Member):
        interaction.user = interaction.user._user
    if isinstance(interaction.data, dict):   # members of a server that the bot can't see are plain users for it
        (interaction.data.get("resolved") or {}).pop("members", None)  # type: ignore[union-attr]
    interaction.guild_id = PERSONAL
    viewer.set(LANGUAGES.get(str(interaction.locale).split("-")[0], "en"))


def shrink(payload: dict[str, Any], path: str = "") -> dict[str, Any] | None:
    """The payload of a command without the subcommands that need a server. None = nothing is left."""
    name = f"{path} {payload['name']}".strip()
    subs = [o for o in payload.get("options") or () if o.get("type") in (1, 2)]
    if not subs:
        return payload if works(name) else None
    kept = [s for s in (shrink(o, name) for o in subs) if s]
    return {**payload, "options": kept} if kept else None


def account_url(client_id: int) -> str:
    """The link that adds the bot to a person's own account."""
    return f"{Config.DISCORD_WEB_BASE}/oauth2/authorize?client_id={client_id}&integration_type=1&scope=applications.commands"
