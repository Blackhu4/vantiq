"""Lightweight discord.py stand-ins for the role panel tests (real ordering semantics for roles)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

GID = 900000000000000001
BOT_ID = 900000000000000010
OWNER_ID = 900000000000000011
ADMIN_ID = 900000000000000012
USER_ID = 900000000000000013
MOD_ID = 900000000000000014
ROLES_CH, NOSEND_CH, NOEMBED_CH = 910000000000000001, 910000000000000002, 910000000000000003
MSG_ID = 920000000000000001

FULL = discord.Permissions(view_channel=True, send_messages=True, embed_links=True,
                           read_message_history=True, attach_files=True)


class FakeRole:
    def __init__(self, rid: int, name: str, position: int, *, default: bool = False, managed: bool = False,
                 bot_managed: bool = False, perms: discord.Permissions | None = None) -> None:
        self.id, self.name, self.position = rid, name, position
        self._default, self.managed, self._bot = default, managed, bot_managed
        self.permissions = perms or discord.Permissions.none()
        self.colour = self.color = discord.Colour.default()
        self.mention = f"<@&{rid}>"

    def is_default(self) -> bool:
        return self._default

    def is_bot_managed(self) -> bool:
        return self._bot

    def is_integration(self) -> bool:
        return False

    def is_premium_subscriber(self) -> bool:
        return False

    # same ordering rules as discord.Role
    def __lt__(self, other: "FakeRole") -> bool:
        if self.position < other.position:
            return True
        if self.position == other.position:
            return self.id > other.id
        return False

    def __gt__(self, other: "FakeRole") -> bool:
        return other < self

    def __le__(self, other: "FakeRole") -> bool:
        return not other < self

    def __ge__(self, other: "FakeRole") -> bool:
        return not self < other

    def __repr__(self) -> str:
        return f"<FakeRole {self.name}>"


class FakeMember:
    def __init__(self, uid: int, name: str, roles: list[FakeRole], perms: discord.Permissions | None = None,
                 guild: "FakeGuild | None" = None) -> None:
        self.id, self.name, self.display_name = uid, name, name
        self.roles = list(roles)
        self.guild_permissions = perms or discord.Permissions.none()
        self.guild = guild
        self.mention = f"<@{uid}>"
        self.calls: list[tuple[str, tuple[int, ...]]] = []
        self.gate: asyncio.Event | None = None  # set -> add/remove waits (race tests)
        self.fail_with: Exception | None = None
        self.display_avatar = None

    @property
    def top_role(self) -> FakeRole:
        return max(self.roles)

    async def _wait(self) -> None:
        if self.gate is not None:
            await self.gate.wait()
        if self.fail_with is not None:
            raise self.fail_with

    async def add_roles(self, *roles: FakeRole, reason: str | None = None) -> None:
        await self._wait()
        self.calls.append(("add", tuple(r.id for r in roles)))
        for r in roles:
            if r not in self.roles:
                self.roles.append(r)

    async def remove_roles(self, *roles: FakeRole, reason: str | None = None) -> None:
        await self._wait()
        self.calls.append(("remove", tuple(r.id for r in roles)))
        self.roles = [r for r in self.roles if r not in roles]

    def __str__(self) -> str:
        return self.name


def make_channel(cid: int, name: str, perms: discord.Permissions) -> MagicMock:
    ch = MagicMock(spec=discord.TextChannel)
    ch.id, ch.name, ch.mention = cid, name, f"<#{cid}>"
    ch.permissions_for = lambda _member: perms
    sent = SimpleNamespace(id=MSG_ID, jump_url=f"https://discord.com/channels/{GID}/{cid}/{MSG_ID}")
    ch.send = AsyncMock(return_value=sent)
    partial = MagicMock()
    partial.edit = AsyncMock(return_value=sent)
    partial.delete = AsyncMock()
    ch.get_partial_message = MagicMock(return_value=partial)
    ch.fetch_message = AsyncMock(return_value=sent)
    return ch


class FakeGuild:
    def __init__(self, bot_perms: discord.Permissions | None = None) -> None:
        self.id, self.name, self.owner_id = GID, "Teszt", OWNER_ID
        self.everyone = FakeRole(GID, "@everyone", 0, default=True)
        self.member_role = FakeRole(101, "Member", 1)
        self.gamer = FakeRole(102, "Gamer", 2)
        self.red = FakeRole(103, "Red", 3)
        self.blue = FakeRole(104, "Blue", 4)
        self.green = FakeRole(105, "Green", 5)
        self.managed = FakeRole(106, "Booster bot", 6, managed=True, bot_managed=True)
        self.vantiq = FakeRole(107, "Vantiq", 10, managed=True, bot_managed=True)
        self.above = FakeRole(108, "Above Vantiq", 12)
        self.adminrole = FakeRole(109, "Adminok", 9, perms=discord.Permissions(administrator=True))
        self.mod = FakeRole(110, "Mod", 8)
        self.boss = FakeRole(111, "Boss", 20)
        self.roles = sorted([self.everyone, self.member_role, self.gamer, self.red, self.blue, self.green,
                             self.managed, self.vantiq, self.above, self.adminrole, self.mod, self.boss])
        bot_perms = bot_perms if bot_perms is not None else discord.Permissions(manage_roles=True)
        self.me = FakeMember(BOT_ID, "Vantiq", [self.everyone, self.vantiq], bot_perms, self)
        admin_perms = discord.Permissions.all()
        self.admin = FakeMember(ADMIN_ID, "Admin", [self.everyone, self.boss], admin_perms, self)
        self.moderator = FakeMember(MOD_ID, "Moderator", [self.everyone, self.mod],
                                    discord.Permissions(manage_roles=True, manage_guild=True), self)
        self.user = FakeMember(USER_ID, "User", [self.everyone, self.member_role], discord.Permissions.none(), self)
        self.members = {m.id: m for m in (self.me, self.admin, self.moderator, self.user)}
        self.channels_by_id = {
            ROLES_CH: make_channel(ROLES_CH, "roles", FULL),
            NOSEND_CH: make_channel(NOSEND_CH, "nosend", discord.Permissions(
                view_channel=True, embed_links=True, read_message_history=True)),
            NOEMBED_CH: make_channel(NOEMBED_CH, "noembed", discord.Permissions(
                view_channel=True, send_messages=True, read_message_history=True)),
        }
        # dashboard compatibility
        self.icon, self.member_count, self.premium_subscription_count = None, 4, 0
        self.description, self.afk_timeout, self.afk_channel, self.system_channel = None, 300, None, None
        self.verification_level = discord.VerificationLevel.none
        self.emojis: list = []

    @property
    def text_channels(self) -> list:
        return list(self.channels_by_id.values())

    @property
    def channels(self) -> list:
        return list(self.channels_by_id.values())

    def get_role(self, rid: int | None) -> FakeRole | None:
        return next((r for r in self.roles if r.id == rid), None)

    def get_member(self, uid: int) -> FakeMember | None:
        return self.members.get(uid)

    def get_channel(self, cid: int | None):  # noqa: ANN201
        return self.channels_by_id.get(cid)

    def delete_role(self, role: FakeRole) -> None:
        self.roles.remove(role)


def make_bot(db, guild: FakeGuild | None = None) -> SimpleNamespace:  # noqa: ANN001
    return SimpleNamespace(db=db, get_cog=lambda _n: None, get_emoji=lambda _i: None,
                           get_guild=lambda i: guild if guild and i == guild.id else None)


class FakeResponse:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict]] = []
        self._done = False

    def is_done(self) -> bool:
        return self._done

    async def send_message(self, content: str | None = None, **kwargs) -> None:  # noqa: ANN003
        self._done = True
        self.sent.append((content or "", kwargs))

    async def defer(self, **kwargs) -> None:  # noqa: ANN003
        self._done = True


def make_interaction(bot, guild: FakeGuild, member: FakeMember, message_id: int | None = MSG_ID):  # noqa: ANN001,ANN201
    response = FakeResponse()
    followup = SimpleNamespace(sent=[], send=None)

    async def followup_send(content: str | None = None, **kwargs) -> None:  # noqa: ANN003
        followup.sent.append((content or "", kwargs))

    followup.send = followup_send
    return SimpleNamespace(guild=guild, user=member, client=bot, response=response, followup=followup,
                           message=SimpleNamespace(id=message_id, components=[]) if message_id else None,
                           guild_id=guild.id, channel=guild.get_channel(ROLES_CH))
