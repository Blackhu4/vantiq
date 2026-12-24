"""The state of a server's Minecraft server in one message that the bot keeps up to date."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import discord

from bot.core.reply_language import literal
from bot.core.texts import speaker
from bot.services.webdata import WebError

logger = logging.getLogger("bot.minecraft")
ADDRESS = re.compile(r"(?=.{4,100}$)[a-z0-9](?:[a-z0-9.\-]*[a-z0-9])?\.[a-z0-9\-]+(?::\d{1,5})?")
PROBLEMS = {"address": "Ez nem szervercím. Például: play.example.com", "channel": "Válassz egy csatornát, ahova a bot üzenetet és beágyazást küldhet."}
TEXT = speaker({"live": ("Updates every 5 minutes", "5 percenként frissül", "Aktualisiert sich alle 5 Minuten", "5分ごとに更新")})


class StatusError(ValueError):
    """``str(exc)`` is a ready Hungarian text from ``PROBLEMS``."""


async def row(db: Any, guild_id: int) -> dict[str, Any] | None:
    return await db.fetch_one("SELECT * FROM mc_status WHERE guild_id = ?", (guild_id,))


async def view(bot: Any, guild: discord.Guild) -> dict[str, Any]:
    have = await row(bot.db, guild.id)
    return {"address": have["address"], "channel_id": str(have["channel_id"]), "online": have["online"], "fails": have["fails"],
            "url": f"https://discord.com/channels/{guild.id}/{have['channel_id']}/{have['message_id']}"} if have else {"address": "", "channel_id": "", "online": -1, "fails": 0, "url": ""}


async def save(bot: Any, guild: discord.Guild, address: str, channel_id: str) -> None:
    """An empty address stops it and deletes the message."""
    have, address = await row(bot.db, guild.id), address.strip().lower()
    if address:
        if not ADDRESS.fullmatch(address):
            raise StatusError(PROBLEMS["address"])
        channel = guild.get_channel(int(channel_id)) if channel_id.isdigit() else None
        may = channel.permissions_for(guild.me) if isinstance(channel, discord.TextChannel) else None
        if may is None or not (may.view_channel and may.send_messages and may.embed_links):
            raise StatusError(PROBLEMS["channel"])
    if have and (not address or str(have["channel_id"]) != channel_id):
        old = guild.get_channel(have["channel_id"])
        if isinstance(old, discord.TextChannel) and have["message_id"]:
            try:
                await old.get_partial_message(have["message_id"]).delete()
            except discord.HTTPException:
                pass
        await bot.db.execute("DELETE FROM mc_status WHERE guild_id = ?", (guild.id,))
    if address:
        await bot.db.execute("INSERT INTO mc_status (guild_id, address, channel_id) VALUES (?, ?, ?) ON CONFLICT(guild_id) DO UPDATE SET address = excluded.address, fails = 0", (guild.id, address, int(channel_id)))
        await update(bot, await row(bot.db, guild.id))


async def update(bot: Any, have: dict[str, Any] | None) -> None:
    guild = bot.get_guild(have["guild_id"]) if have else None
    channel = guild.get_channel(have["channel_id"]) if guild else None
    cog = bot.get_cog("Minecraft")
    if not isinstance(channel, discord.TextChannel) or cog is None:
        return
    lang = await bot.db.get_language(guild.id, channel.id)
    try:
        embed, icon, online = await cog.status(have["address"], lang)
    except WebError:
        return   # the status service is down, which says nothing about the server
    embed.set_footer(text=TEXT(lang, "live"))
    embed.timestamp = discord.utils.utcnow()
    message_id, fails = have["message_id"], 0
    try:
        with literal():
            if message_id:
                try:
                    await channel.get_partial_message(message_id).edit(embed=embed, attachments=[icon] if icon else [])
                except discord.NotFound:
                    message_id = 0
            if not message_id:
                message_id = (await channel.send(embed=embed, **({"file": icon} if icon else {}))).id
    except discord.HTTPException as exc:
        fails = have["fails"] + 1
        logger.info("Minecraft állapot nem frissíthető (guild=%d): %s", guild.id, exc)
    await bot.db.execute("UPDATE mc_status SET message_id = ?, online = ?, fails = ? WHERE guild_id = ?", (message_id, int(online), fails, guild.id))


async def update_all(bot: Any) -> None:
    for have in await bot.db.fetch_all("SELECT * FROM mc_status WHERE fails < 20"):
        try:
            await update(bot, have)
        except Exception:   # noqa: BLE001 - one server must not stop the others
            logger.exception("Minecraft állapot hiba (guild=%d)", have["guild_id"])
        await asyncio.sleep(1)
