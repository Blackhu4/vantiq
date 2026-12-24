"""Where every command lives. The cogs only define what a command does; this table decides its final name.

Discord allows 100 commands per server, and a server's own commands (/command) count too, so rarely used ones share a group.
``MOVES`` runs once after all cogs are loaded. A command that needed a permission on its own keeps that check inside a group.
"""
from __future__ import annotations

import logging
from typing import Any

import discord
from discord import app_commands


logger = logging.getLogger("bot.commands")

# new group -> description, permission that Discord asks for (None = everybody sees it)
GROUPS: dict[str, tuple[str, discord.Permissions | None]] = {
    "eco": ("Coins, bank, shop and jobs.", None),
    "music": ("Volume, loop, 24/7 and more for the player.", None),
    "channel": ("Lock, unlock and slow down channels.", discord.Permissions(manage_channels=True)),
    "alerts": ("Live streams, new videos, free games and news in your channels.", None),
    "mod": ("More tools for moderators.", discord.Permissions(moderate_members=True)),
}
# old name -> new name. A group (economy) moves with everything in it.
MOVES: dict[str, str] = {
    "balance": "eco balance", "daily": "eco daily", "work": "eco work", "pay": "eco pay", "shop": "eco shop", "buy": "eco buy", "inventory": "eco inventory",
    "bank": "eco bank", "business": "eco business", "weekly": "eco weekly", "monthly": "eco monthly", "busk": "eco busk", "prank": "eco prank", "cooldowns": "eco cooldowns", "quests": "eco quests",
    "explore": "eco explore", "zoo": "eco zoo", "sell": "eco sell", "economy": "eco admin",
    "previous": "music previous", "seek": "music seek", "volume": "music volume", "loop": "music loop", "autoplay": "music autoplay", "247": "music 247", "leave": "music leave",
    "lock": "channel lock", "unlock": "channel unlock", "slowmode": "channel slowmode",
    "hide": "channel hide", "show": "channel show", "lockall": "channel lockall",
    "nick": "mod nick", "tempban": "mod tempban", "softban": "mod softban", "massban": "mod massban", "voicekick": "mod voicekick", "voicemove": "mod voicemove",
    "nativesetup": "automod setup", "nativestatus": "automod status",
    "hypixel": "minecraft hypixel",
    "social": "alerts social", "gamenews": "alerts games", "news": "alerts news",
}
# Commands that got another name in the code itself; only for old settings and links.
RENAMED_1_4: dict[str, str] = {
    **MOVES, "beg": "eco busk", "eco beg": "eco busk", "rob": "eco prank", "eco rob": "eco prank", "hunt": "eco explore", "eco hunt": "eco explore", "game blackjack": "game twentyone",
    "eco games": "arcade",   # its own command since 1.10.0, so /eco holds nothing with a stake
    **{f"{g} {old}": f"arcade {new}" for g in ("eco games", "casino") for old, new in (("blackjack", "twentyone"), ("mines", "treasure"), ("crash", "rocket"), ("slots", "reels"), ("roulette", "wheel"))}, "casino": "arcade",
    "audio earrape": "audio distorted", "botinfo": "about", "config": "setup", "lookup github": "github", "lookup steam": "steam", "lookup fortnite": "fortnite", "lookup lastfm": "lastfm", "lookup hypixel user": "minecraft hypixel",
    "lookup hypixel": "minecraft hypixel", "lookup convert": "currency convert", "lookup crypto": "currency crypto",
    **{f"fun {n}": f"roleplay {n}" for n in ("kiss", "hug", "pat", "cuddle", "slap", "bite", "poke", "highfive", "wave", "dance", "tickle", "punch", "marry", "divorce", "marriage")},
}


def renamed(name: str) -> str:
    """Today's name of a command from before 1.4.0; subcommands follow their group."""
    if name in RENAMED_1_4:
        return RENAMED_1_4[name]
    head = max((k for k in RENAMED_1_4 if name.startswith(k + " ")), key=len, default=None)
    return RENAMED_1_4[head] + name[len(head):] if head else name


def needs(permissions: discord.Permissions) -> Any:
    """The check of a command that lost its own permission field by moving into a group. Fake permissions count."""
    async def predicate(interaction: discord.Interaction) -> bool:
        have = interaction.permissions
        missing = [n for n, on in permissions if on and not getattr(have, n)]
        if missing and not have.administrator:
            raise app_commands.MissingPermissions(missing)
        return True
    predicate.__vantiq_permissions__ = permissions.value  # type: ignore[attr-defined]
    return predicate


def restricted(command: Any) -> bool:
    """Needs a moderator or admin permission: from Discord's own field of the root, or from our check."""
    while command is not None:
        if getattr(command, "default_permissions", None) and command.default_permissions.value:
            return True
        if any(getattr(c, "__vantiq_permissions__", 0) for c in getattr(command, "checks", ()) or ()):
            return True
        command = getattr(command, "parent", None)
    return False


# Commands that ask for a permission in their own code, so Discord shows them to everybody.
OWN_CHECKS: dict[str, str] = {
    **dict.fromkeys(("alerts games channel", "alerts games settings", "alerts games disable", "alerts games check", "alerts news add", "alerts news remove", "alerts news list", "birthday setup", "nameday setup",
                     "invites setup", "invites reset", "question setup", "question post", "question review", "ticket panel", "minecraft status"), "manage_guild"),
    **dict.fromkeys(("stats counter add", "stats counter remove"), "manage_guild"),
    **dict.fromkeys(("ticket block", "ticket unblock"), "manage_channels"),
}


def permissions_of(command: Any) -> list[str]:
    """Names of the Discord permissions a member needs for this command. Empty = everybody."""
    found = {OWN_CHECKS[command.qualified_name]} if command.qualified_name in OWN_CHECKS else set()
    while command is not None:
        if getattr(command, "default_permissions", None):
            found |= {n for n, on in command.default_permissions if on}
        for check in getattr(command, "checks", ()) or ():
            found |= {n for n, on in discord.Permissions(getattr(check, "__vantiq_permissions__", 0)) if on}
        command = getattr(command, "parent", None)
    return sorted(found)


def _protect(command: Any, permissions: discord.Permissions) -> None:
    for leaf in command.walk_commands() if isinstance(command, app_commands.Group) else (command,):
        if isinstance(leaf, app_commands.Command):
            leaf.add_check(needs(permissions))


def arrange(tree: app_commands.CommandTree) -> int:
    """Move everything in ``MOVES`` that is still at its old place. Safe to call again after a cog was reloaded."""
    moved = 0
    for old, new in MOVES.items():
        command = tree.get_command(old)
        if command is None:
            continue
        root, name = new.split(" ", 1)
        group = tree.get_command(root)
        if group is None and root not in GROUPS:
            continue   # the module with this group is loaded later
        if group is None:
            text, permissions = GROUPS[root]
            group = app_commands.Group(name=root, description=text, default_permissions=permissions, guild_only=True)
            tree.add_command(group)
        if not isinstance(group, app_commands.Group):
            logger.error("A(z) /%s nem mozgatható ide: /%s", old, new)
            continue
        tree.remove_command(old)
        own = command.default_permissions
        if own is not None and own.value and own != group.default_permissions:
            _protect(command, own)
        command.default_permissions, command.name = None, name
        if isinstance(command, app_commands.Command):
            command._guild_ids = None
        group.add_command(command, override=True)
        moved += 1
    return moved
