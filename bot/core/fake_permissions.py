"""Fake permissions: a role may use Vantiq's moderation commands without having the real Discord permission.

A moderator with a fake "Ban Members" can only ban through the bot, where every ban is logged and the role order is
checked; a stolen account can do nothing in Discord itself. Discord hides commands from members without the real
permission, so a server that uses this gets its command list without Discord's own restriction, and
``GuildCommandTree`` checks every command here instead.
"""
from __future__ import annotations

import contextvars
import logging
from typing import Any

import discord

logger = logging.getLogger("bot.permissions")

# Never Administrator: it would skip every other check, and commands that need it change the whole server.
ALLOWED: dict[str, tuple[str, str]] = {   # flag -> English, Hungarian
    "ban_members": ("Ban Members", "Tagok kitiltása"), "kick_members": ("Kick Members", "Tagok kirúgása"),
    "moderate_members": ("Timeout Members", "Tagok némítása"), "manage_messages": ("Manage Messages", "Üzenetek kezelése"),
    "manage_roles": ("Manage Roles", "Rangok kezelése"), "manage_nicknames": ("Manage Nicknames", "Becenevek kezelése"),
    "manage_channels": ("Manage Channels", "Csatornák kezelése"), "manage_guild": ("Manage Server", "Szerver kezelése"),
}
MASK = discord.Permissions(**dict.fromkeys(ALLOWED, True)).value

# (guild, member, extra permission bits) of the slash command that runs in this task
_granted: contextvars.ContextVar[tuple[int, int, int] | None] = contextvars.ContextVar("fake_permissions", default=None)


def bits(names: Any) -> int:
    return discord.Permissions(**{n: True for n in names if n in ALLOWED}).value


def names(value: int) -> list[str]:
    have = discord.Permissions(value & MASK)
    return [n for n in ALLOWED if getattr(have, n)]


def may_edit(member: Any, guild: Any) -> bool:
    """Only the owner and real administrators; a fake Manage Server must not be able to hand out more."""
    return bool(member and guild and (guild.owner_id == member.id or _real(member).administrator))


def _real(member: Any) -> discord.Permissions:
    getter = getattr(discord.Member.guild_permissions, "fget", None)
    getter = getattr(getter, "__wrapped__", getter)
    return getter(member) if getter and isinstance(member, discord.Member) else member.guild_permissions


def install() -> None:
    """``member.guild_permissions`` includes the fake ones, but only for whoever runs the current slash command."""
    original = discord.Member.guild_permissions
    if hasattr(original.fget, "__wrapped__"):
        return

    def guild_permissions(self: discord.Member) -> discord.Permissions:
        value, extra = original.fget(self), _granted.get()   # type: ignore[misc]
        if extra and extra[1] == self.id and extra[0] == self.guild.id:
            return discord.Permissions(value.value | extra[2])
        return value

    guild_permissions.__wrapped__ = original.fget   # type: ignore[attr-defined]
    discord.Member.guild_permissions = property(guild_permissions, doc=original.__doc__)   # type: ignore[assignment,method-assign]


class FakePermissions:
    def __init__(self, bot: Any) -> None:
        self.bot = bot
        self.guilds: dict[int, dict[int, int]] = {}
        self.open: set[int] = set()   # servers whose registered command list has no restriction of its own

    async def load(self) -> None:
        self.guilds.clear()
        for row in await self.bot.db.list_fake_permissions():
            self.guilds.setdefault(row["guild_id"], {})[row["role_id"]] = row["permissions"] & MASK
        self.open = {r["guild_id"] for r in await self.bot.db.fetch_all("SELECT guild_id FROM command_stamps WHERE stamp LIKE 'o%'")}

    def active(self, guild_id: int) -> bool:
        return bool(self.guilds.get(guild_id))

    def of(self, member: Any) -> int:
        states = getattr(self.bot, "features", None)
        if isinstance(member, discord.Member) and states is not None and not states.on("permissions"):
            return 0   # switched off: nobody has fake permissions, the check itself stays
        roles = self.guilds.get(member.guild.id) if isinstance(member, discord.Member) else None
        value = 0
        for role in member.roles if roles else ():
            value |= roles.get(role.id, 0)   # type: ignore[union-attr]
        return value

    async def save(self, guild_id: int, role_id: int, value: int) -> None:
        was = self.active(guild_id)
        await self.bot.db.set_fake_permissions(guild_id, role_id, value & MASK)
        roles = self.guilds.setdefault(guild_id, {})
        roles.pop(role_id, None)
        if value & MASK:
            roles[role_id] = value & MASK
        if was != self.active(guild_id):   # the command list changes only with the first and the last entry
            self.bot.command_languages.changed(guild_id)

    def check(self, interaction: discord.Interaction) -> int:
        """Adds the member's fake permissions to this interaction. Returns the permission bits still missing."""
        guild_id, member = interaction.guild_id, interaction.user
        if not guild_id or not (self.active(guild_id) or guild_id in self.open) or not isinstance(member, discord.Member):
            return 0
        extra = self.of(member)
        have = interaction.permissions.value | extra
        if extra:
            interaction._permissions = have   # what app_commands.checks.has_permissions reads
            _granted.set((guild_id, member.id, extra))
        command = interaction.command
        root = getattr(command, "root_parent", None) or command
        need = getattr(root, "default_permissions", None)
        if need is None or discord.Permissions(have).administrator or member.id == getattr(interaction.guild, "owner_id", None):
            return 0
        return need.value & ~have
