"""
Server structure backups: roles, categories, channels, permission overwrites, bans and a few
server settings. Messages and members are never stored. Used by the /backup cog.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import discord

from config import Config

logger = logging.getLogger("bot.backups")

VERSION = 1
MAX_BANS = 1000
# guild_id -> {"done": int, "total": int, "label": str, "finished": bool, "error": str | None}
RESTORES: dict[int, dict[str, Any]] = {}


def limit() -> int:
    return Config.MAX_BACKUPS


def _overwrites(channel: discord.abc.GuildChannel) -> list[dict[str, Any]]:
    out = []
    for target, ow in channel.overwrites.items():
        if not isinstance(target, discord.Role) or target.managed:
            continue  # member overwrites point at people, not structure
        allow, deny = ow.pair()
        out.append({"role": "@everyone" if target.is_default() else target.name,
                    "allow": allow.value, "deny": deny.value})
    return out


async def snapshot(guild: discord.Guild) -> dict[str, Any]:
    roles = [{
        "name": r.name, "color": r.colour.value, "hoist": r.hoist, "mentionable": r.mentionable,
        "permissions": r.permissions.value, "position": r.position,
    } for r in sorted(guild.roles, key=lambda r: r.position) if not r.managed and not r.is_default()]

    channels = []
    for ch in sorted(guild.channels, key=lambda c: (c.position, c.id)):
        kind = ("category" if isinstance(ch, discord.CategoryChannel)
                else "voice" if isinstance(ch, discord.VoiceChannel)
                else "text" if isinstance(ch, discord.TextChannel) else None)
        if kind is None:
            continue  # forums/stages/threads: not restorable everywhere (Spacebar)
        item: dict[str, Any] = {"type": kind, "name": ch.name, "position": ch.position,
                                "category": ch.category.name if getattr(ch, "category", None) else None,
                                "overwrites": _overwrites(ch)}
        if kind == "text":
            item.update(topic=ch.topic, nsfw=ch.nsfw, slowmode=ch.slowmode_delay)
        elif kind == "voice":
            item.update(bitrate=ch.bitrate, user_limit=ch.user_limit)
        channels.append(item)

    bans: list[dict[str, Any]] = []
    if guild.me.guild_permissions.ban_members:
        try:
            async for entry in guild.bans(limit=MAX_BANS):
                bans.append({"id": entry.user.id, "reason": entry.reason})
        except discord.HTTPException as exc:
            logger.warning("Banlista nem olvasható (guild=%d): %s", guild.id, exc)

    return {
        "version": VERSION,
        "guild": {"name": guild.name, "afk_timeout": guild.afk_timeout,
                  "afk_channel": guild.afk_channel.name if guild.afk_channel else None,
                  "system_channel": guild.system_channel.name if guild.system_channel else None,
                  "verification_level": guild.verification_level.value,
                  "everyone_permissions": guild.default_role.permissions.value},
        "roles": roles, "channels": channels, "bans": bans,
    }


def summary(data: dict[str, Any]) -> dict[str, int]:
    chans = data.get("channels", [])
    return {"roles": len(data.get("roles", [])), "categories": sum(c["type"] == "category" for c in chans),
            "channels": sum(c["type"] != "category" for c in chans), "bans": len(data.get("bans", []))}


def preview(data: dict[str, Any], guild: discord.Guild | None = None) -> dict[str, Any]:
    """Roles from the top down and the channel tree. ``now``: is one with this name on the server today?"""
    roles_now = {r.name for r in guild.roles} if guild else set()
    channels_now = {(type(c).__name__ == "CategoryChannel", c.name) for c in guild.channels} if guild else set()

    def channel(item: dict[str, Any]) -> dict[str, Any]:
        everyone = next((o for o in item.get("overwrites") or [] if o["role"] == "@everyone"), None)
        return {"type": item["type"], "name": item["name"], "topic": (item.get("topic") or "")[:200], "nsfw": bool(item.get("nsfw")), "slowmode": item.get("slowmode") or 0,
                "limit": item.get("user_limit") or 0, "private": bool(everyone and discord.Permissions(everyone["deny"]).view_channel),
                "rules": len(item.get("overwrites") or []), "now": (item["type"] == "category", item["name"]) in channels_now}

    rows = sorted(data.get("channels", []), key=lambda c: (c["type"] == "voice", c.get("position", 0)))   # Discord lists voice channels last
    names = [c["name"] for c in sorted(rows, key=lambda c: c.get("position", 0)) if c["type"] == "category"]
    groups = [{"category": None, "channels": [channel(c) for c in rows if c["type"] != "category" and c.get("category") not in names]}]
    groups += [{"category": channel(next(c for c in rows if c["type"] == "category" and c["name"] == name)),
                "channels": [channel(c) for c in rows if c["type"] != "category" and c.get("category") == name]} for name in dict.fromkeys(names)]
    out_roles = []
    for role in sorted(data.get("roles", []), key=lambda r: -r.get("position", 0)):
        allowed = discord.Permissions(role["permissions"])
        out_roles.append({"name": role["name"], "color": f"#{role['color']:06x}" if role["color"] else "", "hoist": bool(role["hoist"]), "mentionable": bool(role["mentionable"]),
                          "admin": allowed.administrator, "permissions": sum(on for _, on in allowed), "now": role["name"] in roles_now})
    return {"roles": out_roles, "groups": [g for g in groups if g["category"] or g["channels"]], "bans": len(data.get("bans", [])), "server": (data.get("guild") or {}).get("name", "")}


async def create(bot: Any, guild: discord.Guild, name: str, author_id: int) -> int:
    data = await snapshot(guild)
    name = (name or "").strip()[:60] or time.strftime("Mentés %Y-%m-%d %H:%M")
    return await bot.db.execute(
        "INSERT INTO guild_backups (guild_id, name, created_by, created_at, data) VALUES (?, ?, ?, ?, ?)",
        (guild.id, name, author_id, int(time.time()), json.dumps(data, ensure_ascii=False)),
    )


async def list_for(bot: Any, guild_id: int) -> list[dict[str, Any]]:
    rows = await bot.db.fetch_all(
        "SELECT id, name, created_by, created_at, data FROM guild_backups WHERE guild_id = ? ORDER BY created_at DESC",
        (guild_id,))
    return [{"id": r["id"], "name": r["name"], "created_by": r["created_by"], "created_at": r["created_at"],
             **summary(json.loads(r["data"]))} for r in rows]


async def load(bot: Any, guild_id: int, backup_id: int) -> dict[str, Any] | None:
    row = await bot.db.fetch_one("SELECT data FROM guild_backups WHERE guild_id = ? AND id = ?", (guild_id, backup_id))
    return json.loads(row["data"]) if row else None


async def delete(bot: Any, guild_id: int, backup_id: int) -> bool:
    found = await bot.db.fetch_one("SELECT 1 FROM guild_backups WHERE guild_id = ? AND id = ?", (guild_id, backup_id))
    await bot.db.execute("DELETE FROM guild_backups WHERE guild_id = ? AND id = ?", (guild_id, backup_id))
    return found is not None


def start_restore(guild: discord.Guild, data: dict[str, Any]) -> bool:
    """Runs the restore in the background; False if one is already running for this guild."""
    st = RESTORES.get(guild.id)
    if st and not st["finished"]:
        return False
    RESTORES[guild.id] = {"done": 0, "total": 1, "label": "Előkészítés…", "finished": False, "error": None}
    asyncio.create_task(_restore(guild, data))
    return True


async def _restore(guild: discord.Guild, data: dict[str, Any]) -> None:
    st = RESTORES[guild.id]
    reason = "Vantiq backup visszaállítás"
    me = guild.me
    old_roles = [r for r in guild.roles if not r.managed and not r.is_default() and r < me.top_role]
    old_channels = list(guild.channels)
    st["total"] = len(old_roles) + len(old_channels) + len(data["roles"]) + len(data["channels"]) + len(data["bans"]) + 1

    def step(label: str) -> None:
        st["done"] += 1
        st["label"] = label

    try:
        for ch in old_channels:
            try:
                await ch.delete(reason=reason)
            except discord.HTTPException:
                pass
            step(f"Csatorna törlése: {ch.name}")
        for r in old_roles:
            try:
                await r.delete(reason=reason)
            except discord.HTTPException:
                pass
            step(f"Rang törlése: {r.name}")

        roles: dict[str, discord.Role] = {"@everyone": guild.default_role}
        for r in sorted(data["roles"], key=lambda r: r["position"], reverse=True):
            # Discord refuses permissions the bot itself lacks; strip them instead of failing.
            perms = discord.Permissions(r["permissions"] & me.guild_permissions.value)
            try:
                roles[r["name"]] = await guild.create_role(
                    name=r["name"], colour=discord.Colour(r["color"]), hoist=r["hoist"],
                    mentionable=r["mentionable"], permissions=perms, reason=reason)
            except discord.HTTPException as exc:
                logger.warning("Rang nem hozható létre (%s): %s", r["name"], exc)
            step(f"Rang: {r['name']}")
        try:
            await guild.default_role.edit(
                permissions=discord.Permissions(data["guild"]["everyone_permissions"] & me.guild_permissions.value),
                reason=reason)
        except discord.HTTPException:
            pass

        def overwrites(item: dict[str, Any]) -> dict[Any, discord.PermissionOverwrite]:
            return {roles[o["role"]]: discord.PermissionOverwrite.from_pair(
                        discord.Permissions(o["allow"]), discord.Permissions(o["deny"]))
                    for o in item.get("overwrites", []) if o["role"] in roles}

        cats: dict[str, discord.CategoryChannel] = {}
        made: dict[str, discord.abc.GuildChannel] = {}
        ordered = sorted(data["channels"], key=lambda c: (c["type"] != "category", c["position"]))
        for c in ordered:
            try:
                ow = overwrites(c)
                if c["type"] == "category":
                    made[c["name"]] = cats[c["name"]] = await guild.create_category(c["name"], overwrites=ow, reason=reason)
                else:
                    parent = cats.get(c["category"] or "")
                    if c["type"] == "text":
                        ch = await guild.create_text_channel(
                            c["name"], category=parent, overwrites=ow, topic=c.get("topic") or None,
                            nsfw=c.get("nsfw", False), slowmode_delay=c.get("slowmode", 0), reason=reason)
                    else:
                        ch = await guild.create_voice_channel(
                            c["name"], category=parent, overwrites=ow, user_limit=c.get("user_limit", 0),
                            bitrate=min(c.get("bitrate") or 64000, int(guild.bitrate_limit)), reason=reason)
                    made.setdefault(c["name"], ch)
            except discord.HTTPException as exc:
                logger.warning("Csatorna nem hozható létre (%s): %s", c["name"], exc)
            step(f"Csatorna: {c['name']}")

        g = data["guild"]
        edits: dict[str, Any] = {"name": g["name"], "afk_timeout": g["afk_timeout"]}
        if isinstance(made.get(g.get("afk_channel") or ""), discord.VoiceChannel):
            edits["afk_channel"] = made[g["afk_channel"]]
        if isinstance(made.get(g.get("system_channel") or ""), discord.TextChannel):
            edits["system_channel"] = made[g["system_channel"]]
        try:
            await guild.edit(**edits, reason=reason)
        except discord.HTTPException as exc:
            logger.warning("Szerver beállítások nem állíthatók (guild=%d): %s", guild.id, exc)
        step("Szerver beállítások")

        if me.guild_permissions.ban_members:
            for b in data["bans"]:
                try:
                    await guild.ban(discord.Object(id=b["id"]), reason=b.get("reason") or reason)
                except discord.HTTPException:
                    pass
                step("Kitiltások")
        st["done"], st["label"] = st["total"], "Kész ✓"
    except Exception as exc:  # store it instead of dying silently
        logger.exception("Backup visszaállítás megszakadt (guild=%d)", guild.id)
        st["error"] = str(exc)
    finally:
        st["finished"] = True
